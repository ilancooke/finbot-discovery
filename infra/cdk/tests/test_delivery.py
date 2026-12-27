"""Synthetic access setup, immutable identity boundaries and protected synthesis."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path

from aws_cdk import App, Environment, DefaultStackSynthesizer
from aws_cdk.assertions import Template
from config import InfraConfig
from state_stack import StateStack
from ingestion_stack import IngestionStack
from delivery_access import DeliveryAccessStack, SUBJECT

ROOT = Path(__file__).resolve().parents[3]


def synth_delivery(tmp_path):
    setup=json.loads((ROOT/'infra/delivery/setup.example.json').read_text())
    app=App(outdir=str(tmp_path))
    stack=DeliveryAccessStack(app,'finbot-filings-delivery-access',setup=setup,env=Environment(account=setup['account'],region=setup['region']))
    app.synth()
    return Template.from_stack(stack).to_json(), setup


def resources(template,kind):
    return {k:r for k,r in template['Resources'].items() if r['Type']==kind}


def statements(template):
    for r in resources(template,'AWS::IAM::Policy').values():yield from r['Properties']['PolicyDocument']['Statement']


def actions(s):return [s['Action']] if isinstance(s['Action'],str) else s['Action']


def test_archive_and_oidc_exact_subjects(tmp_path):
    template,setup=synth_delivery(tmp_path)
    bucket=next(iter(resources(template,'AWS::S3::Bucket').values()))
    assert bucket['DeletionPolicy']==bucket['UpdateReplacePolicy']=='Retain'
    p=bucket['Properties']
    assert p['VersioningConfiguration']['Status']=='Enabled' and all(p['PublicAccessBlockConfiguration'].values())
    assert p['BucketEncryption']['ServerSideEncryptionConfiguration'][0]['ServerSideEncryptionByDefault']['SSEAlgorithm']=='AES256'
    assert 'LifecycleConfiguration' not in p
    policy=next(iter(resources(template,'AWS::S3::BucketPolicy').values()))
    text=json.dumps(policy)
    assert 's3:if-none-match' in text and 'aws:SecureTransport' in text and 'AES256' in text
    trusts=[r['Properties']['AssumeRolePolicyDocument']['Statement'] for r in resources(template,'AWS::IAM::Role').values()]
    oidc=[s for group in trusts for s in group if 'sts:AssumeRoleWithWebIdentity' in actions(s)]
    assert len(oidc)==2 # Existing application trust is preserved, not recreated.
    assert {s['Condition']['StringEquals']['token.actions.githubusercontent.com:sub'] for s in oidc}=={
        SUBJECT+':environment:production-plan',SUBJECT+':environment:production-infrastructure'}
    assert all(s['Condition']['StringEquals']['token.actions.githubusercontent.com:aud']=='sts.amazonaws.com' for s in oidc)


def test_only_infra_can_update_exact_stacks_with_explicit_executor(tmp_path):
    template,setup=synth_delivery(tmp_path)
    managed=resources(template,'AWS::IAM::ManagedPolicy')
    overflow={k:v for k,v in managed.items() if k.startswith('InfrastructureOverflowPolicy')}
    policies={**resources(template,'AWS::IAM::Policy'),**overflow}
    update_grants=0
    for name,resource in policies.items():
        ss=resource['Properties']['PolicyDocument']['Statement']
        updates=[s for s in ss if s['Effect']=='Allow' and 'cloudformation:UpdateStack' in actions(s)]
        if name.startswith(('InfrastructureDefaultPolicy','InfrastructureOverflowPolicy')):
            update_grants+=len(updates)
            for update in updates:
                assert 'finbot-prod-state' in json.dumps(update['Resource']) and 'finbot-prod-runtime' in json.dumps(update['Resource'])
                assert update['Condition']['Null']['cloudformation:RoleArn']=='false'
                assert 'cloudformation:RoleArn' in update['Condition']['ArnEquals']
        else:assert not updates
        for s in ss:
            if s['Effect']!='Allow':continue
            assert not set(actions(s)) & {'sts:AssumeRole','cloudformation:ExecuteChangeSet','cloudformation:CreateStack','iam:CreateRole',
                'iam:AttachRolePolicy','iam:CreatePolicyVersion','sns:Publish','sns:Subscribe','sqs:ReceiveMessage','dynamodb:GetItem','s3:DeleteObject','ecs:RunTask'}
            if 'iam:PutRolePolicy' in actions(s):
                assert name.startswith('InfrastructureExecutor')
                assert set(s['Resource'])=={setup['task_role_arn'],setup['execution_role_arn']}
    assert update_grants==1
    assert len(overflow)==1 and len(managed)==3
    assert next(iter(overflow.values()))['Properties']['Roles']==[{'Ref':'InfrastructureE3CED866'}]
    assert policies['ExistingApplicationPolicyAA1E6463']['Properties']['PolicyName']=='ExistingApplicationPolicyAA1E6463'
    # SDK catalogue has false-positive dependent actions. They must not become grants.
    assert not any(s['Effect']=='Allow' and set(actions(s)) & {'ecr:CreateRepository','ecr:BatchImportUpstreamImage','s3:GetObjectAcl','kms:Decrypt'} for s in statements(template))


def test_protected_runtime_keeps_old_logical_ids_and_retains_task(tmp_path):
    config=InfraConfig.read(ROOT/'infra/cdk/config.example.json',private_path=ROOT/'infra/cdk/config.private.example.json')
    env=Environment(account=config.account,region=config.region)
    def synth(delivery):
        app=App(outdir=str(tmp_path/str(delivery)))
        opts={'synthesizer':DefaultStackSynthesizer(generate_bootstrap_version_rule=False)} if delivery else {}
        state=StateStack(app,'state',config=config,env=env,**opts)
        opts={'synthesizer':DefaultStackSynthesizer(generate_bootstrap_version_rule=False)} if delivery else {}
        stack=IngestionStack(app,'runtime',config=config,state=state,env=env,delivery_boundaries=delivery,**opts)
        app.synth()
        return Template.from_stack(state).to_json(),Template.from_stack(stack).to_json()
    original,protected=synth(False),synth(True)
    for old,new in zip(original,protected):
        assert set(old['Resources'])==set(new['Resources'])
        assert new.get('Outputs')==old.get('Outputs')
        assert not new.get('Parameters') and not new.get('Rules')
        for logical,resource in old['Resources'].items():
            after=deepcopy(new['Resources'][logical])
            if resource['Type']=='AWS::ECS::TaskDefinition':
                assert after.pop('DeletionPolicy')==after.pop('UpdateReplacePolicy')=='Retain'
            if resource['Type']=='AWS::IAM::Role' and logical.startswith(('TaskRole','ExecutionRole')):
                assert after['Properties'].pop('PermissionsBoundary').endswith('-boundary')
            assert after==resource


def test_real_protected_templates_route_image_and_new_alarm_safely(tmp_path):
    import sys
    sys.path.insert(0,str(ROOT))
    from scripts.delivery_core import classify
    config=InfraConfig.read(ROOT/'infra/cdk/config.example.json',private_path=ROOT/'infra/cdk/config.private.example.json')
    env=Environment(account=config.account,region=config.region)
    def synth(c,label):
        app=App(outdir=str(tmp_path/label))
        state=StateStack(app,'state',config=c,env=env,synthesizer=DefaultStackSynthesizer(generate_bootstrap_version_rule=False))
        runtime=IngestionStack(app,'runtime',config=c,state=state,env=env,delivery_boundaries=True,
            synthesizer=DefaultStackSynthesizer(generate_bootstrap_version_rule=False))
        app.synth()
        return {'state':Template.from_stack(state).to_json(),'runtime':Template.from_stack(runtime).to_json()}
    before=synth(config,'before')
    image=synth(replace(config,image_digest='sha256:'+'2'*64),'image')
    assert classify(before,image,access_verified=True,digest_changed=True)[0]=='application'
    alarm=synth(replace(config,image_digest='sha256:'+'2'*64,discovery_latency_alarm_enabled=True),'alarm')
    assert classify(before,alarm,access_verified=True,digest_changed=True)[0]=='infrastructure'
