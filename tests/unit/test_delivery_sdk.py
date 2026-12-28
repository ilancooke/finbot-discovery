"""Real SDK request shapes and trusted GitHub/Docker boundaries, entirely offline."""
from copy import deepcopy
from datetime import datetime, timezone
import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from botocore.stub import Stubber

from scripts.delivery_aws import AWS, service_contract
from scripts.delivery_core import Blocked, canonical, sha256, COMPATIBILITY, REPOSITORY
from scripts import deliver

ROOT=Path(__file__).resolve().parents[2]
COMMIT='a'*40
RELEASE=COMMIT+'-123-1'
DIGEST='sha256:'+'2'*64
IMAGE='sha256:'+'3'*64
STACK='arn:aws:cloudformation:us-east-1:123456789012:stack/finbot-prod-runtime/example'


@pytest.fixture
def aws():
    example=json.loads((ROOT/'infra/delivery/setup.example.json').read_text())
    extra={'raw_bucket','metadata_role_arns','provider_function_arn','topic_arns','subscription_arns','task_boundary','execution_boundary'}
    client=AWS({k:v for k,v in example.items() if k not in extra})
    yield client
    for name in ('cf','ecs','ecr','s3','iam','sts','sns','sqs'):getattr(client,name).close()


def test_update_uses_only_explicit_own_executor_and_reviewed_template(aws,monkeypatch):
    template={'Resources':{'Task':{'Type':'AWS::ECS::TaskDefinition'}}}
    reads=[]
    def stack(name):
        reads.append(name)
        return {'template':{} if len(reads)==1 else template,'parameters':[{'ParameterKey':'BootstrapVersion','ParameterValue':'/cdk-bootstrap/hnb659fds/version'}]}
    monkeypatch.setattr(aws,'stack',stack)
    with Stubber(aws.cf) as stub:
        stub.add_response('update_stack',{'StackId':STACK},{'StackName':'finbot-prod-runtime','TemplateBody':canonical(template).decode(),
            'RoleARN':aws.settings['infrastructure_executor_arn'],'Capabilities':['CAPABILITY_NAMED_IAM'],
            'ClientRequestToken':'filings-'+RELEASE+'-runtime','Parameters':[]})
        stub.add_response('describe_stacks',{'Stacks':[{'StackName':'finbot-prod-runtime','StackId':STACK,
            'CreationTime':datetime(2026,12,27,tzinfo=timezone.utc),'StackStatus':'UPDATE_COMPLETE'}]},{'StackName':'finbot-prod-runtime'})
        aws.update('runtime',template,RELEASE,sleep=lambda _:None)
        stub.assert_no_pending_responses()


def test_conditional_encrypted_versioned_archive_write(aws):
    data=b'private evidence'
    with Stubber(aws.s3) as stub:
        stub.add_response('put_object',{'VersionId':'verified-version'},{'Bucket':aws.settings['archive_bucket'],'Key':'candidates/example/bundle.json',
            'Body':data,'IfNoneMatch':'*','ServerSideEncryption':'AES256','ChecksumSHA256':base64.b64encode(bytes.fromhex(sha256(data))).decode()})
        assert aws.put('candidates/example/bundle.json',data)=='verified-version'


def test_image_config_id_must_match_exact_tested_image(aws):
    with Stubber(aws.ecr) as stub:
        stub.add_response('describe_images',{'imageDetails':[{'imageDigest':DIGEST,'imageManifestMediaType':'application/vnd.oci.image.manifest.v1+json'}]},
            {'repositoryName':'finbot-prod-ingestion','imageIds':[{'imageDigest':DIGEST}]})
        stub.add_response('batch_get_image',{'images':[{'imageId':{'imageDigest':DIGEST},'imageManifest':json.dumps({'config':{'digest':'sha256:'+'9'*64}})}]},
            {'repositoryName':'finbot-prod-ingestion','imageIds':[{'imageDigest':DIGEST}],
             'acceptedMediaTypes':['application/vnd.docker.distribution.manifest.v2+json','application/vnd.oci.image.manifest.v1+json']})
        with pytest.raises(Blocked,match='image_config_id_mismatch'):aws.image(DIGEST,{'image_id':IMAGE})


def test_drift_excludes_only_intentional_service_inputs(aws,monkeypatch):
    template={'Resources':{'Task':{'Type':'AWS::ECS::TaskDefinition'},'Service':{'Type':'AWS::ECS::Service'},'Policy':{'Type':'AWS::IAM::Policy'}}}
    monkeypatch.setattr(aws,'stack',lambda name:{'template':template})
    with Stubber(aws.cf) as stub:
        for name in ('finbot-prod-state','finbot-prod-runtime'):
            stub.add_response('detect_stack_drift',{'StackDriftDetectionId':'token'},{'StackName':name,'LogicalResourceIds':['Task','Policy']})
            stub.add_response('describe_stack_drift_detection_status',{'StackId':STACK,'StackDriftDetectionId':'token',
                'DetectionStatus':'DETECTION_COMPLETE','StackDriftStatus':'IN_SYNC','Timestamp':datetime(2026,12,27,tzinfo=timezone.utc)},
                {'StackDriftDetectionId':'token'})
        aws.drift(sleep=lambda _:None)
        stub.assert_no_pending_responses()


@pytest.mark.parametrize('fault',[None,'other_policy','document','trust','removed','other_role'])
def test_only_exact_externally_owned_access_policy_addition_is_accepted(aws,monkeypatch,fault):
    from scripts.delivery_aws import APPLICATION_METADATA_POLICY
    role=aws.settings['application_role_arn'].rsplit('/',1)[1]
    document={'Version':'2012-10-17','Statement':[{'Effect':'Deny','Action':'sts:AssumeRole','Resource':'*'}]}
    added={'PolicyName':APPLICATION_METADATA_POLICY,'PolicyDocument':json.dumps(document)}
    item=dict(LogicalResourceId='ReleaseRole',ResourceType='AWS::IAM::Role',StackResourceDriftStatus='MODIFIED',
        PropertyDifferences=[dict(PropertyPath='/Policies/0',DifferenceType='ADD',ActualValue=json.dumps(added))])
    stack=dict(template={'Resources':{'ReleaseRole':{'Type':'AWS::IAM::Role','Properties':{}}}},physical={'ReleaseRole':role})
    if fault=='other_policy':added['PolicyName']='Unreviewed';item['PropertyDifferences'][0]['ActualValue']=json.dumps(added)
    if fault=='trust':item['PropertyDifferences'][0]['PropertyPath']='/AssumeRolePolicyDocument'
    if fault=='removed':item['PropertyDifferences'][0]['DifferenceType']='REMOVE'
    if fault=='other_role':stack['physical']['ReleaseRole']='OtherRole'
    aws._access_documents={role:{'inline':{APPLICATION_METADATA_POLICY:deepcopy(document)}}}
    monkeypatch.setattr(aws,'access_fingerprint',lambda:'pinned-access')
    if fault=='document':document={'Statement':[]}
    monkeypatch.setattr(aws.iam,'get_role_policy',lambda **kwargs:{'PolicyDocument':document})
    if fault:
        with pytest.raises(Blocked):aws._known_access_drift(stack,item)
    else:aws._known_access_drift(stack,item)


def test_wrong_assumed_delivery_role_is_rejected(aws):
    with Stubber(aws.sts) as stub:
        stub.add_response('get_caller_identity',{'Account':'123456789012','UserId':'example','Arn':'arn:aws:sts::123456789012:assumed-role/administrator/session'},{})
        with pytest.raises(Blocked,match='wrong_delivery_identity'):aws.verify_account('plan')


def test_only_own_infrastructure_overflow_policy_is_fingerprinted(aws):
    role='finbot-filings-delivery-infrastructure'
    arn='arn:aws:iam::123456789012:policy/finbot-filings-delivery-access-InfrastructureOverflowPolicy10C18BEF9-example'
    attached={'AttachedPolicies':[{'PolicyName':'own-overflow','PolicyArn':arn}]}
    document={'Version':'2012-10-17','Statement':[{'Effect':'Deny','Action':'sts:AssumeRole','Resource':'*'}]}
    with Stubber(aws.iam) as stub:
        stub.add_response('list_attached_role_policies',attached,{'RoleName':role})
        stub.add_response('get_policy',{'Policy':{'DefaultVersionId':'v2'}},{'PolicyArn':arn})
        stub.add_response('get_policy_version',{'PolicyVersion':{'Document':json.dumps(document)}},{'PolicyArn':arn,'VersionId':'v2'})
        assert aws._attached_documents(role)=={arn:document}
        for name,bad_arn in [(role,'arn:aws:iam::aws:policy/AdministratorAccess'),
                             ('finbot-filings-delivery-plan',arn)]:
            stub.add_response('list_attached_role_policies',{'AttachedPolicies':[{'PolicyName':'unapproved','PolicyArn':bad_arn}]},{'RoleName':name})
            with pytest.raises(Blocked,match='unexpected_managed_policy'):
                aws._attached_documents(name)
        stub.assert_no_pending_responses()


def github_rows():
    result={'git/ref/heads/main':{'object':{'sha':COMMIT}}}
    for name in ('production-plan','production','production-infrastructure'):
        rules=[] if name!='production-infrastructure' else [{'type':'required_reviewers','reviewers':[{'type':'User','reviewer':{'id':8453151}}]}]
        result['environments/'+name]={'can_admins_bypass':False,'deployment_branch_policy':{'protected_branches':False,'custom_branch_policies':True},'protection_rules':rules}
        result['environments/'+name+'/deployment-branch-policies?per_page=100']={'total_count':1,'branch_policies':[{'name':'main','type':'branch'}]}
    return result


@pytest.mark.parametrize('fault',['pull_request','branch','stale','admin_bypass','reviewer','tag'])
def test_github_fails_closed(fault,monkeypatch):
    rows=github_rows()
    monkeypatch.setenv('GITHUB_REPOSITORY',REPOSITORY);monkeypatch.setenv('GITHUB_REF','refs/heads/main');monkeypatch.setenv('GITHUB_EVENT_NAME','push')
    if fault=='pull_request':monkeypatch.setenv('GITHUB_EVENT_NAME','pull_request')
    elif fault=='branch':monkeypatch.setenv('GITHUB_REF','refs/heads/feature')
    elif fault=='stale':rows['git/ref/heads/main']['object']['sha']='b'*40
    elif fault=='admin_bypass':rows['environments/production-infrastructure']['can_admins_bypass']=True
    elif fault=='reviewer':rows['environments/production-infrastructure']['protection_rules']=[]
    else:rows['environments/production-plan/deployment-branch-policies?per_page=100']['branch_policies'][0]['type']='tag'
    monkeypatch.setattr(deliver,'github',rows.__getitem__)
    with pytest.raises(Blocked):deliver.verify_github(COMMIT)


def test_publish_loads_verified_tar_and_never_builds(tmp_path,monkeypatch):
    (tmp_path/'ingestion-image.tar').write_bytes(b'tested tar')
    manifest=dict(schema_version=1,artifact_origin='ci-build',repository=REPOSITORY,source_commit=COMMIT,run_id='123',run_attempt='1',
        image_id=IMAGE,tar_sha256=sha256(b'tested tar'),platform='linux/arm64',compatibility=COMPATIBILITY,runtime_checks='passed')
    (tmp_path/'image-manifest.json').write_text(json.dumps(manifest))
    monkeypatch.setattr(deliver,'verify_github',lambda _:None)
    commands=[];calls=[]
    def batch(**kwargs):
        calls.append(kwargs)
        if len(calls)==1:return {'images':[],'failures':[{'failureCode':'ImageNotFound'}]}
        return {'images':[{'imageManifest':json.dumps({'config':{'digest':IMAGE}}),'imageId':{'imageDigest':DIGEST}}]}
    ecr=SimpleNamespace(batch_get_image=batch,get_authorization_token=lambda:{'authorizationData':[{'authorizationToken':base64.b64encode(b'AWS:PRIVATE_PASSWORD').decode()}]})
    aws=SimpleNamespace(ecr=ecr,settings={'repository_uri':'123456789012.dkr.ecr.us-east-1.amazonaws.com/finbot-prod-ingestion'},
        verify_account=lambda kind:None,image=lambda d:None)
    monkeypatch.setattr(deliver.subprocess,'run',lambda args,**kwargs:commands.append(args))
    monkeypatch.setattr(deliver.subprocess,'check_output',lambda args,**kwargs:'arm64\n')
    assert deliver.publish(aws,tmp_path,COMMIT,'123','1')==DIGEST
    assert sum(c[:2]==['docker','push'] for c in commands)==1 and not any('build' in c for c in commands)
    assert commands[0][:2]==['docker','load'] and commands[-1][:2]==['docker','logout']
    assert all('PRIVATE_PASSWORD' not in ' '.join(c) for c in commands)
    manifest['run_attempt']='2';(tmp_path/'image-manifest.json').write_text(json.dumps(manifest))
    commands.clear()
    with pytest.raises(Blocked,match='wrong_image_provenance'):deliver.publish(aws,tmp_path,COMMIT,'123','1')
    assert not commands


def test_service_contract_catches_non_task_drift():
    settings={'account':'123456789012','region':'us-east-1','cluster':'finbot-prod','service':'finbot-prod'}
    template={'Resources':{'Service':{'Type':'AWS::ECS::Service','Properties':{'ServiceName':'finbot-prod','DesiredCount':0,
        'DeploymentConfiguration':{'MinimumHealthyPercent':0,'MaximumPercent':100,'DeploymentCircuitBreaker':{'Enable':True,'Rollback':False}},
        'NetworkConfiguration':{'AwsvpcConfiguration':{'AssignPublicIp':'ENABLED','Subnets':['subnet-1'],'SecurityGroups':['sg-1']}}}}}}
    actual={'serviceArn':'arn:aws:ecs:us-east-1:123456789012:service/finbot-prod/finbot-prod',
        'clusterArn':'arn:aws:ecs:us-east-1:123456789012:cluster/finbot-prod','serviceName':'finbot-prod','desiredCount':1,'taskDefinition':'runtime:42',
        'deploymentConfiguration':{'minimumHealthyPercent':0,'maximumPercent':100,'deploymentCircuitBreaker':{'enable':True,'rollback':False}},
        'networkConfiguration':{'awsvpcConfiguration':{'assignPublicIp':'ENABLED','subnets':['subnet-1'],'securityGroups':['sg-1']}}}
    assert service_contract(actual,template,{}, {},settings)['desiredCount']==1
    expanded=deepcopy(actual)
    expanded['deploymentConfiguration']['deploymentCircuitBreaker'].update(resetOnHealthyTask=True,
        thresholdConfiguration={'type':'BOUNDED_PERCENT','value':50})
    assert service_contract(expanded,template,{}, {},settings)['deploymentConfiguration']==expanded['deploymentConfiguration']
    for key,value in [('resetOnHealthyTask',False),('thresholdConfiguration',{'type':'COUNT','value':50}),
                      ('thresholdConfiguration',{'type':'BOUNDED_PERCENT','value':60}),('unknownControl',True)]:
        bad=deepcopy(expanded);bad['deploymentConfiguration']['deploymentCircuitBreaker'][key]=value
        with pytest.raises(Blocked,match='unexpected_service_deployment'):
            service_contract(bad,template,{}, {},settings)
    bad=deepcopy(actual);bad['networkConfiguration']['awsvpcConfiguration']['securityGroups']=['foreign']
    with pytest.raises(Blocked,match='network'):service_contract(bad,template,{}, {},settings)
    bad=deepcopy(actual);bad['tags']=[{'key':'unexpected','value':'value'}]
    with pytest.raises(Blocked,match='tag_drift'):service_contract(bad,template,{}, {},settings)
    bad=deepcopy(actual);bad['deploymentConfiguration']['lifecycleHooks']=[{'hookTargetArn':'foreign'}]
    with pytest.raises(Blocked):service_contract(bad,template,{}, {},settings)


def test_checkpoint_state_is_owned_by_runner_instance_even_under_module_execution(aws,tmp_path,monkeypatch):
    monkeypatch.setattr(aws,'baseline',lambda:'approved-baseline')
    writes=[]
    monkeypatch.setattr(aws,'put',lambda key,data:writes.append((key,json.loads(data))))
    runner=aws.runner(tmp_path/'checkpoint.json')
    runner.record(checkpoint='manual_compatibility_review_required',outcome='failed_paused')
    assert aws.last_checkpoint['outcome']=='failed_paused'
    assert writes[0][0].startswith('diagnostics/checkpoints/')
    assert writes[0][1]==aws.last_checkpoint
    assert (tmp_path/'checkpoint.json').stat().st_mode & 0o777==0o600


def test_snapshot_resolves_log_arn_before_comparing_execution_policy(aws, monkeypatch):
    from scripts import delivery_aws
    log_arn='arn:aws:logs:us-east-1:123456789012:log-group:/finbot/finbot-prod:*'
    role=aws.settings['execution_role_arn'].rsplit('/',1)[1]
    document={'Version':'2012-10-17','Statement':[{'Effect':'Allow','Action':'logs:PutLogEvents',
        'Resource':{'Fn::GetAtt':['Logs','Arn']}}]}
    runtime={'template':{'Resources':{'Logs':{'Type':'AWS::Logs::LogGroup'},
        'ExecutionRole':{'Type':'AWS::IAM::Role'},'Policy':{'Type':'AWS::IAM::Policy','Properties':{
            'Roles':[{'Ref':'ExecutionRole'}],'PolicyName':'execution','PolicyDocument':document}}}},
        'physical':{'Logs':'/finbot/finbot-prod','ExecutionRole':role},'outputs':{'BaselineTaskDefinitionArn':'baseline'}}
    state={'template':{'Resources':{}},'physical':{},'outputs':{}}
    task={'taskRoleArn':aws.settings['task_role_arn'],'executionRoleArn':aws.settings['execution_role_arn'],
          'containerDefinitions':[{'name':'ingestion','image':aws.settings['repository_uri']+'@'+DIGEST}]}
    actual={'taskDefinition':'baseline','desiredCount':1,'deployments':[{'rolloutState':'COMPLETED'}]}
    runner=SimpleNamespace(baseline=None,service_state=lambda:actual,task_definition=lambda _:deepcopy(task),
        validate_task=lambda _:None,await_revision=lambda *args:None)
    monkeypatch.setattr(aws,'stack',lambda name:deepcopy(runtime if name.endswith('runtime') else state))
    monkeypatch.setattr(aws,'baseline',lambda:'baseline')
    monkeypatch.setattr(aws,'image',lambda _:None)
    monkeypatch.setattr(delivery_aws,'service_contract',lambda *args:actual)
    observed=deepcopy(document);observed['Statement'][0]['Resource']=log_arn
    monkeypatch.setattr(aws,'iam',SimpleNamespace(
        close=lambda:None,
        get_open_id_connect_provider=lambda **kwargs:dict(Url='token.actions.githubusercontent.com',ClientIDList=['sts.amazonaws.com'],ThumbprintList=[]),
        get_role_policy=lambda **kwargs:dict(PolicyDocument=observed)))
    assert aws.snapshot(runner)['runtime_policies']['Policy']==observed
    observed['Statement'][0]['Resource']=log_arn+'/*'
    with pytest.raises(Blocked,match='runtime_policy_drift'):
        aws.snapshot(runner)


@pytest.mark.parametrize('environment', ['production-plan', 'production'])
def test_application_and_plan_must_not_acquire_second_manual_review(environment, monkeypatch):
    rows = github_rows()
    rows['environments/'+environment]['protection_rules'] = [
        dict(type='required_reviewers', reviewers=[dict(type='User', reviewer=dict(id=8453151))])]
    monkeypatch.setenv('GITHUB_REPOSITORY', REPOSITORY)
    monkeypatch.setenv('GITHUB_REF', 'refs/heads/main')
    monkeypatch.setenv('GITHUB_EVENT_NAME', 'push')
    monkeypatch.setattr(deliver, 'github', rows.__getitem__)
    with pytest.raises(Blocked, match='unexpected_application_reviewer'):
        deliver.verify_github(COMMIT)
