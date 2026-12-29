"""Offline release decisions, immutable plans, singleton failures and privacy."""
from copy import deepcopy
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from scripts.delivery_core import (Blocked, COMPATIBILITY, REPOSITORY, canonical, sha256, classify,
    verify_image_manifest, safe_summary, file_sha256, preserve_cdk_analytics)
from scripts.delivery_aws import resolve, bindings, service_contract, AWS
from scripts import deliver
from scripts.release import Release, comparable, registration, ReleaseError
from scripts.select_image import select
from scripts.prepare_delivery_setup import validate_setup
from tests.support.delivery import OLD, NEW, REPO, Clock, ECS, ECR, definition

ROOT = Path(__file__).resolve().parents[2]
COMMIT = 'a'*40
IDENTIFIER = COMMIT+'-123-1'


def image_manifest():
    return dict(schema_version=1, artifact_origin='ci-build', repository=REPOSITORY, source_commit=COMMIT,
        run_id='123', run_attempt='1', image_id='sha256:'+'3'*64, tar_sha256=sha256(b'tested tar'),
        platform='linux/arm64',compatibility=COMPATIBILITY,runtime_checks='passed')


def test_publish_entry_writes_safe_summary_without_failing_after_push(tmp_path, monkeypatch, capsys):
    # Exercise the CLI boundary with GitHub's real summary/output context. A
    # successful ECR push must not turn into a failure while rendering its result.
    monkeypatch.setenv('FILINGS_BINDINGS_JSON', '{}')
    monkeypatch.setenv('GITHUB_SHA', COMMIT)
    monkeypatch.setenv('GITHUB_RUN_ID', '123')
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '1')
    monkeypatch.setenv('CI_RUN_ID', '123')
    monkeypatch.setenv('CI_RUN_ATTEMPT', '1')
    monkeypatch.setenv('GITHUB_OUTPUT', str(tmp_path/'outputs'))
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path/'summary'))
    monkeypatch.setattr(deliver, 'AWS', lambda settings: object())
    monkeypatch.setattr(deliver.subprocess, 'check_output', lambda args, **kwargs: COMMIT if args[1]=='rev-parse' else '')
    monkeypatch.setattr(deliver, 'publish', lambda *args: NEW)
    assert deliver.entry(['publish', '--artifact', str(tmp_path)]) == 0
    assert 'digest='+NEW in (tmp_path/'outputs').read_text()
    assert 'Image or baseline evidence verified.' in (tmp_path/'summary').read_text()
    assert json.loads(capsys.readouterr().out)['result'] == 'image_published'


def templates(digest=OLD):
    task = {'Type':'AWS::ECS::TaskDefinition','DeletionPolicy':'Retain','UpdateReplacePolicy':'Retain',
        'Properties':{'Family':'finbot-ingestion','TaskRoleArn':'task-role','ExecutionRoleArn':'execution-role',
         'Cpu':'512','Memory':'1024','ContainerDefinitions':[{'Name':'ingestion','Image':REPO+'@'+digest,
         'Environment':[{'Name':'LIVE_INGESTION_START_AT','Value':'2026-10-06T04:00:00Z'},
                        {'Name':'INGESTION_SOURCE_RETRY_ENABLED','Value':'true'}, {'Name':'CALENDAR_LOOKAHEAD_DAYS','Value':'30'}]}]}}
    return {'state':{'Resources':{'Queue':{'Type':'AWS::SQS::Queue','DeletionPolicy':'Retain','UpdateReplacePolicy':'Retain',
        'Properties':{'MessageRetentionPeriod':1209600}}}},'runtime':{'Resources':{
        'Task':task,'Service':{'Type':'AWS::ECS::Service','Properties':{'DesiredCount':0,'TaskDefinition':{'Ref':'Task'}}},
        'Alarm':{'Type':'AWS::CloudWatch::Alarm','Properties':{'Threshold':10}},
        'TaskPolicy':{'Type':'AWS::IAM::Policy','Properties':{'Roles':[{'Ref':'TaskRole'}],'PolicyDocument':{'Version':'2012-10-17','Statement':[]}}}}}}


def snapshot(ecs, template):
    task = ecs.definitions[ecs.revision]
    return dict(templates=deepcopy(template),stacks={k:dict(id=k,role='executor',physical={'Task':'baseline'} if k=='runtime' else {'Queue':'queue'},outputs={}) for k in ('state','runtime')},
        service={'taskDefinition':ecs.revision,'desiredCount':ecs.count},task=registration(task),
        baseline_task=registration(ecs.definitions['baseline']),digest=task['containerDefinitions'][0]['image'].split('@')[1])


from scripts.release_history import History
from types import SimpleNamespace


class FakeAWS(History):
    pointer_etag = "original"
    validate_id = staticmethod(str)
    s3 = SimpleNamespace(put_object=lambda **kwargs: {"VersionId": "pointer-version"})

    @staticmethod
    def require(condition, reason):
        if not condition:
            raise Blocked(reason)

    def current(self):
        return dict(release="previous", tooling_commit=COMMIT, after_signature=sha256(canonical(self.before)))

    def recovery_candidate(self, identifier):
        if f"releases/{identifier}/intent.json" not in self.writes:
            raise Blocked("changed_baseline")
        return super().recovery_candidate(identifier)

    def __init__(self, tmp_path, *, count=1, app_failure=None):
        self.ecs, self.clock = ECS(count=count,failure=app_failure), Clock()
        self.templates = templates()
        self.before = snapshot(self.ecs,self.templates)
        self.settings = dict(infrastructure_executor_arn='executor', archive_bucket="test", activation_approved=True, task_policy_ids=['TaskPolicy'],state_stack='state',runtime_stack='runtime',repository_uri=REPO)
        self.runner_ = Release(ecs=self.ecs,ecr=ECR(),cluster='cluster',service='service',repository_uri=REPO,
            baseline='baseline',manifest_path=tmp_path/'checkpoint.json',timeout=10,poll_seconds=1,clock=self.clock,sleep=self.clock.sleep)
        self.data, self.writes, self.updates = {}, [], []
        self.failure = None
        self.receipt = dict(tooling_commit=COMMIT,manifest=image_manifest(),digest=OLD)
        self.proven = True
    def runner(self,path): return self.runner_
    def verify_account(self,kind=None): pass
    def access_fingerprint(self): return 'access'
    def drift(self):
        if self.failure=='drift': raise Blocked('unexplained_drift')
    def proof(self): return self.proven
    def snapshot(self,runner): return snapshot(self.ecs,self.templates)
    def baseline_receipt(self,state): return self.receipt
    def image(self,digest,manifest=None):
        if self.failure=='image': raise Blocked('missing_image')
    def baseline(self): return 'new' if 'runtime' in self.updates and self.failure!='runtime' else 'baseline'
    def retained(self,identifier): return self.receipt
    def stack(self,name):
        kind = 'state' if name=='state' else 'runtime'
        return {'template':deepcopy(self.templates[kind]),'physical':self.before['stacks'][kind]['physical']}
    def get(self,key,version=None): return self.data[key]
    def put(self,key,data):
        assert key not in self.data, 'overwrite'
        self.data[key]=data
        self.writes.append(key)
        return 'version-'+str(len(self.writes))
    def update(self,kind,template,identifier):
        assert self.ecs.count==0 and all(t['lastStatus']=='STOPPED' for t in self.ecs.records.values())
        self.updates.append(kind)
        if self.failure==kind: raise RuntimeError('private configuration canary')
        self.templates[kind] = deepcopy(template)
        if kind=='runtime':
            task = self.ecs.definitions['baseline']
            new = template['Resources']['Task']['Properties']
            task['cpu'] = new['Cpu']
            task['containerDefinitions'][0]['image'] = new['ContainerDefinitions'][0]['Image']
            self.ecs.definitions['new']=deepcopy(task)
            self.ecs.revision = 'new'


def archive(target):
    data = io.BytesIO()
    with zipfile.ZipFile(data,'w') as zip_:
        for k,v in target.items(): zip_.writestr(f'finbot-prod-{k}.template.json',canonical(v))
    return data.getvalue()


def candidate(aws, *, route='application', target=None):
    if target is None:
        target = templates(NEW)
        if route == "infrastructure":
            target["runtime"]["Resources"]["Alarm"]["Properties"]["Threshold"] = 20
    assembly = archive(target)
    route_,reason=classify(aws.before['templates'],target,digest_changed=True,access_verified=True,
        task_policy_ids=['TaskPolicy'])
    assert route_ == route
    value = dict(parent="original",schema_version=1,release=IDENTIFIER,tooling_commit=COMMIT,rollback_release=None,manifest=image_manifest(),digest=NEW,
        baseline=deepcopy(aws.before),target=target,route=route,reason=reason,bindings_sha256=sha256(canonical(aws.settings)),
        access_sha256='access',assembly_version='v1',assembly_sha256=sha256(assembly))
    aws.data[f'candidates/{IDENTIFIER}/assembly.zip']=assembly
    aws.data[f'candidates/{IDENTIFIER}/bundle.json']=canonical(value)
    return value


@pytest.fixture
def trusted(monkeypatch):
    monkeypatch.setattr(deliver,'verify_github',lambda commit:None)
    monkeypatch.setattr(deliver,'verify_target',lambda *args:None)
    monkeypatch.setattr(deliver,'source_changes',lambda *args:True)
    monkeypatch.setenv('CI_RUN_ID','123');monkeypatch.setenv('CI_RUN_ATTEMPT','1')
    monkeypatch.setenv('DELIVERY_ENVIRONMENT','production')
    deliver.PRIVATE_CONTEXT.clear()


def test_image_checksum_and_exact_source(tmp_path):
    path=tmp_path/'image.tar';path.write_bytes(b'tested tar')
    verify_image_manifest(image_manifest(),commit=COMMIT,run='123',attempt='1',tar=path)
    path.write_bytes(b'tampered')
    with pytest.raises(Blocked,match='checksum'):verify_image_manifest(image_manifest(),tar=path)


@pytest.mark.parametrize('field,value',[('platform','linux/amd64'),('compatibility','old-checkpoints'),('runtime_checks','skipped'),
    ('repository','other/repo'),('image_id','latest')])
def test_wrong_image_evidence(field,value):
    manifest=image_manifest();manifest[field]=value
    with pytest.raises(Blocked):verify_image_manifest(manifest)


def test_noop_image_auto_and_initial_permission_review():
    old=templates()
    assert classify(old,deepcopy(old),access_verified=True)==('noop','no_runtime_change')
    assert classify(old,templates(NEW),digest_changed=True,access_verified=True)[0]=='application'
    assert classify(old,templates(NEW),digest_changed=True,access_verified=False)[0]=='infrastructure'
    assert classify(old,old,access_verified=True)[0]=='noop'


def test_cdk_telemetry_runtime_does_not_change_release_classification():
    before=templates();after=templates(NEW)
    for kind in ('state','runtime'):
        before[kind]['Resources']['CDKMetadata']={'Type':'AWS::CDK::Metadata','Properties':{'Analytics':'local-python-3.14'}}
        after[kind]['Resources']['CDKMetadata']={'Type':'AWS::CDK::Metadata','Properties':{'Analytics':'hosted-python-3.12'}}
    target=preserve_cdk_analytics(before,after)
    assert classify(before,target,access_verified=True,digest_changed=True)==('application','tested_image_only')
    assert after['runtime']['Resources']['CDKMetadata']['Properties']['Analytics']=='hosted-python-3.12'
    target['runtime']['Resources']['Task']['Properties']['TaskRoleArn']='unexpected-role'
    with pytest.raises(Blocked):classify(before,target,access_verified=True,digest_changed=True)
    after['runtime']['Resources']['CDKMetadata']['Properties']['Unknown']='unreviewed'
    with pytest.raises(Blocked,match='unknown_cdk_metadata'):preserve_cdk_analytics(before,after)
    after=deepcopy(before);after['state']['Resources'].pop('CDKMetadata')
    with pytest.raises(Blocked,match='cdk_metadata_inventory_change'):preserve_cdk_analytics(before,after)


def test_operational_and_mixed_changes_require_review():
    for image in (OLD,NEW):
        new=templates(image)
        new['runtime']['Resources']['Task']['Properties']['Cpu']='1024'
        assert classify(templates(),new,digest_changed=image!=OLD,access_verified=True)[0]=='infrastructure'


@pytest.mark.parametrize('mutate',[
    lambda t:t['state']['Resources'].pop('Queue'),
    lambda t:t['state']['Resources']['Queue']['Properties'].update(MessageRetentionPeriod=60),
    lambda t:t['runtime']['Resources']['Service']['Properties'].update(DesiredCount=1),
    lambda t:t['runtime']['Resources']['Task']['Properties'].update(TaskRoleArn='administrator'),
    lambda t:t['runtime']['Resources']['Task']['Properties']['ContainerDefinitions'][0]['Environment'][0].update(Value='2020-01-01T00:00:00Z'),
    lambda t:t['runtime']['Resources']['Task']['Properties']['ContainerDefinitions'][0]['Environment'][1].update(Value='false'),
    lambda t:t['runtime']['Resources']['Task']['Properties']['ContainerDefinitions'][0].update(Privileged=True),
    lambda t:t['runtime']['Resources']['TaskPolicy']['Properties'].update(Roles=['ReleaseRole']),
])
def test_unsafe_migrations_are_blocked(mutate):
    new=templates();mutate(new)
    with pytest.raises(Blocked):classify(templates(),new,access_verified=True,task_policy_ids=['TaskPolicy'])


def test_unknown_metadata_and_delivery_policy_not_ignored():
    new=templates();new['runtime']['Resources']['Task']['Metadata']={'private':'changed'}
    with pytest.raises(Blocked):classify(templates(),new)
    new=templates();new['runtime']['Resources']['TaskPolicy']['Properties']['PolicyDocument']['Statement']=[{'Effect':'Allow','Action':'*','Resource':'*'}]
    with pytest.raises(Blocked,match='delivery_policy'):classify(templates(),new)
    assert classify(templates(),new,task_policy_ids=['TaskPolicy'])[0]=='infrastructure'


@pytest.mark.parametrize('count',[0,1])
def test_mixed_release_stops_then_state_runtime_then_restores_intent(tmp_path,count):
    aws=FakeAWS(tmp_path,count=count)
    target=templates(NEW);target['runtime']['Resources']['Task']['Properties']['Cpu']='1024'
    bundle=candidate(aws,route='infrastructure',target=target)
    result=deliver.handoff(aws,aws.runner_,bundle,is_current=lambda:True)
    assert aws.updates==['state','runtime']
    assert aws.ecs.count==count and result['outcome']==('running' if count else 'staged')
    assert aws.ecs.definitions['new']['cpu']=='1024'
    if count:
        assert aws.ecs.trace.index(('stopped','old-task')) < aws.ecs.trace.index(('update',1,None))


def test_stale_infrastructure_approval_has_no_mutation(tmp_path):
    aws=FakeAWS(tmp_path);bundle=candidate(aws,route='infrastructure')
    with pytest.raises(Blocked,match='superseded'):deliver.handoff(aws,aws.runner_,bundle,is_current=lambda:False)
    assert not aws.ecs.trace and not aws.updates


def test_state_failure_restores_only_verified_compatible_application(tmp_path):
    aws=FakeAWS(tmp_path);aws.failure='state';bundle=candidate(aws,route='infrastructure')
    with pytest.raises(RuntimeError):deliver.handoff(aws,aws.runner_,bundle,is_current=lambda:True)
    assert aws.ecs.count==1 and aws.ecs.revision=='old'
    assert aws.runner_.manifest['outcome']=='failed_restored'


def test_partial_state_success_never_reverts_storage_or_starts_old_app(tmp_path):
    aws=FakeAWS(tmp_path);target=templates(NEW)
    target['state']['Resources']['Queue']['Properties']['MessageRetentionPeriod']=1209601
    bundle=candidate(aws,route='infrastructure',target=target);aws.failure='runtime'
    with pytest.raises(RuntimeError):deliver.handoff(aws,aws.runner_,bundle,is_current=lambda:True)
    assert aws.ecs.count==0 and aws.updates==['state','runtime']
    assert aws.runner_.manifest['outcome']=='failed_paused'
    assert aws.templates['state']==target['state']


def test_cannot_restore_after_configuration_change_and_unhealthy_new_app(tmp_path):
    aws=FakeAWS(tmp_path,app_failure='wrong_digest');target=templates(NEW)
    target['runtime']['Resources']['Task']['Properties']['Cpu']='1024'
    bundle=candidate(aws,route='infrastructure',target=target)
    with pytest.raises(ReleaseError):deliver.handoff(aws,aws.runner_,bundle,is_current=lambda:True)
    assert aws.ecs.count==0 and aws.runner_.manifest['outcome']=='failed_paused'


@pytest.mark.parametrize('count',[0,1])
def test_application_apply_archives_receipt_last_preserves_settings(tmp_path,trusted,count):
    aws=FakeAWS(tmp_path,count=count);candidate(aws)
    result=deliver.apply(aws,identifier=IDENTIFIER,commit=COMMIT,candidate='v2',route='application',directory=tmp_path)
    assert aws.writes[-1]==f'releases/{IDENTIFIER}/receipt.json'
    receipt=json.loads(aws.data[aws.writes[-1]])
    assert receipt['result']=='verified' and receipt['digest']==NEW
    assert aws.ecs.count==count and not aws.updates
    assert result['result']==('verified_running' if count else 'verified_paused')


@pytest.mark.parametrize('tamper',['baseline','assembly','route','proof','bindings','environment'])
def test_apply_refuses_changed_plan_before_ecs(tmp_path,trusted,monkeypatch,tamper):
    aws=FakeAWS(tmp_path);value=candidate(aws)
    if tamper=='baseline':aws.ecs.definitions['old']['cpu']='1024'
    elif tamper=='assembly':aws.data[f'candidates/{IDENTIFIER}/assembly.zip']=b'bad'
    elif tamper=='route':value['route']='infrastructure'
    elif tamper=='proof':aws.proven=False
    elif tamper=='bindings':aws.settings['activation_approved']=False
    else:monkeypatch.setenv('DELIVERY_ENVIRONMENT','production-infrastructure')
    aws.data[f'candidates/{IDENTIFIER}/bundle.json']=canonical(value)
    with pytest.raises(Blocked):deliver.apply(aws,identifier=IDENTIFIER,commit=COMMIT,candidate='v2',route='application',directory=tmp_path)
    assert not aws.ecs.trace and not aws.updates


def test_failed_handoff_never_creates_success_receipt(tmp_path,trusted):
    aws=FakeAWS(tmp_path,app_failure='lost_start_ack');candidate(aws)
    with pytest.raises(RuntimeError):deliver.apply(aws,identifier=IDENTIFIER,commit=COMMIT,candidate='v2',route='application',directory=tmp_path)
    assert aws.writes == [f'releases/{IDENTIFIER}/intent.json']
    assert aws.runner_.manifest['outcome']=='failed_restored'


def test_plan_infrastructure_only_preserves_current_image(tmp_path,trusted,monkeypatch):
    aws=FakeAWS(tmp_path)
    monkeypatch.setattr(deliver,'source_changes',lambda *args:False)
    monkeypatch.setenv('FILINGS_PRIVATE_CONFIG_JSON','{}')
    observed=[]
    def synth(directory,digest,private,settings,*,baseline=None):
        observed.append(digest);target=templates(digest)
        target['runtime']['Resources']['Alarm']['Properties']['Threshold']=20
        return target,archive(target)
    monkeypatch.setattr(deliver,'synthesize',synth)
    bundle,version=deliver.prepare(aws,identifier=IDENTIFIER,commit=COMMIT,directory=tmp_path,manifest=image_manifest(),published_digest=NEW)
    assert observed==[OLD] and bundle['digest']==OLD and bundle['route']=='infrastructure'
    assert not aws.ecs.trace
    assert aws.writes==[f'candidates/{IDENTIFIER}/assembly.zip',f'candidates/{IDENTIFIER}/changes.diff',f'candidates/{IDENTIFIER}/bundle.json']


def test_mixed_plan_uses_exact_tested_digest(tmp_path,trusted,monkeypatch):
    aws=FakeAWS(tmp_path);monkeypatch.setenv('FILINGS_PRIVATE_CONFIG_JSON','{}')
    observed=[]
    def synth(directory,digest,private,settings,*,baseline=None):
        observed.append(digest);target=templates(digest);target['runtime']['Resources']['Task']['Properties']['Memory']='2048'
        return target,archive(target)
    monkeypatch.setattr(deliver,'synthesize',synth)
    value,_=deliver.prepare(aws,identifier=IDENTIFIER,commit=COMMIT,directory=tmp_path,manifest=image_manifest(),published_digest=NEW)
    assert observed==[NEW] and value['route']=='infrastructure'


def test_rollback_uses_retained_digest_after_ci_artifact_expired(tmp_path,trusted):
    aws=FakeAWS(tmp_path);aws.receipt['digest']=NEW
    aws.receipt['configuration_sha256']=sha256(canonical(comparable(aws.before['baseline_task'])))
    value,_=deliver.prepare(aws,identifier=IDENTIFIER,commit=COMMIT,directory=tmp_path,rollback=COMMIT+'-99-1')
    assert value['digest']==NEW and value['route']=='application'
    assert value['target']['state']==aws.before['templates']['state']
    assert value['manifest']==aws.receipt['manifest']


def test_incompatible_retained_checkpoint_configuration_blocks_rollback(tmp_path,trusted):
    aws=FakeAWS(tmp_path);aws.receipt['configuration_sha256']='wrong'
    with pytest.raises(Blocked,match='incompatible'):deliver.prepare(aws,identifier=IDENTIFIER,commit=COMMIT,directory=tmp_path,rollback=COMMIT+'-99-1')
    assert not aws.writes and not aws.ecs.trace


def test_output_is_allowlisted():
    aws=SimpleNamespace(before={'templates':templates()})
    bundle={'release':IDENTIFIER,'tooling_commit':COMMIT,'route':'infrastructure','reason':'reviewed_configuration',
        'baseline':aws.before,'target':templates(NEW),'private':'SECRET_CONTACT_VALUE'}
    output=json.dumps(safe_summary(bundle))
    assert 'SECRET_CONTACT_VALUE' not in output and REPO not in output and 'ECS::TaskDefinition' in output


def test_entry_failure_redacts_details_and_saves_owner_only_diagnostics(tmp_path,monkeypatch,capsys):
    monkeypatch.setenv('FILINGS_BINDINGS_JSON','{}');monkeypatch.setenv('RUNNER_TEMP',str(tmp_path))
    def fail(settings): raise RuntimeError('PRIVATE-ACCOUNT-CONTACT-CANARY')
    monkeypatch.setattr(deliver,'AWS',fail)
    assert deliver.entry(['prepare','--artifact',str(tmp_path)])==1
    assert 'PRIVATE-ACCOUNT-CONTACT-CANARY' not in capsys.readouterr().out
    files=list(tmp_path.glob('filings-diagnostic-*.txt'));assert len(files)==1
    assert files[0].stat().st_mode & 0o777 == 0o600
    assert 'PRIVATE-ACCOUNT-CONTACT-CANARY' in files[0].read_text()


def test_resolve_baseline_without_variable_and_unknown_intrinsic_blocks():
    settings=json.loads((ROOT/'infra/delivery/setup.example.json').read_text())
    settings={k:v for k,v in settings.items() if k not in {'raw_bucket','metadata_role_arns','provider_function_arn','topic_arns','subscription_arns','task_boundary','execution_boundary'}}
    aws=object.__new__(AWS);aws.settings=settings
    arn='arn:aws:ecs:us-east-1:123456789012:task-definition/finbot-prod-ingestion:99'
    aws.cf=SimpleNamespace(describe_stacks=lambda **args:{'Stacks':[{'StackStatus':'UPDATE_COMPLETE','Outputs':[{'OutputKey':'BaselineTaskDefinitionArn','OutputValue':arn}]}]})
    assert aws.baseline()==arn
    aws.cf=SimpleNamespace(describe_stacks=lambda **args:{'Stacks':[{'StackStatus':'UPDATE_COMPLETE','Outputs':[]}]})
    with pytest.raises(Blocked,match='missing_baseline'):aws.baseline()
    with pytest.raises(Blocked,match='unsupported_intrinsic'):resolve({'Fn::Mystery':'x'},physical={},exports={},account='123456789012',region='us-east-1')


def test_retry_accepts_successful_validation_after_delivery_failed():
    rows={'git/ref/heads/main':{'object':{'sha':COMMIT}},'actions/runs/123':{'head_sha':COMMIT,'head_branch':'main','event':'push',
        'path':'.github/workflows/ci.yml','status':'completed','conclusion':'failure','run_attempt':2},
        'actions/runs/123/attempts/2/jobs?per_page=100':{'total_count':1,'jobs':[{'name':'validate','conclusion':'success'}]},
        'actions/runs/123/artifacts?per_page=100':{'total_count':1,'artifacts':[{'name':'tested-image-123-2','expired':False}]}}
    assert select(COMMIT,'124','1','123','workflow_dispatch',fetch=rows.__getitem__)==('123','2')
    rows['actions/runs/123/artifacts?per_page=100']['artifacts'][0]['expired']=True
    with pytest.raises(Blocked,match='expired_or_missing'):select(COMMIT,'124','1','123','workflow_dispatch',fetch=rows.__getitem__)


def test_setup_rejects_broader_runtime_boundary():
    value=json.loads((ROOT/'infra/delivery/setup.example.json').read_text())
    validate_setup(value)
    value['task_boundary']['Statement'].append({'Effect':'Allow','Action':'iam:PassRole','Resource':'*'})
    with pytest.raises(Blocked):validate_setup(value)


def test_infrastructure_never_claims_pause_when_task_state_is_unprovable(tmp_path):
    aws=FakeAWS(tmp_path);bundle=candidate(aws,route='infrastructure')
    def cannot_read(**kwargs):raise RuntimeError('task visibility unavailable')
    aws.ecs.describe_tasks=cannot_read
    with pytest.raises(RuntimeError):deliver.handoff(aws,aws.runner_,bundle,is_current=lambda:True)
    assert not aws.updates and aws.runner_.manifest['outcome']=='failed_pause_unverified'


def test_seed_preserves_honest_provenance_and_cannot_substitute_for_ci():
    manifest=image_manifest()
    manifest.update(artifact_origin='verified-deployed-seed',runtime_checks='reviewed_deployment_evidence',
        tar_sha256=None,run_id=None,run_attempt=None,source_comparison_sha256='a'*64)
    verify_image_manifest(manifest)
    with pytest.raises(Blocked,match='seed_is_not_a_ci_build'):verify_image_manifest(manifest,commit=COMMIT,run='123',attempt='1')
    manifest['run_id']='123'
    with pytest.raises(Blocked,match='invalid_seed_provenance'):verify_image_manifest(manifest)


def test_failed_durable_checkpoint_prevents_first_runtime_mutation(tmp_path):
    aws=FakeAWS(tmp_path)
    def unavailable(value):raise RuntimeError('archive unavailable')
    aws.runner_.checkpoint_sink=unavailable
    with pytest.raises(RuntimeError):aws.runner_.deploy(NEW,activation_approved=True)
    assert not aws.ecs.trace


def test_failed_delivery_only_rerun_reuses_original_validated_artifact():
    assert select(COMMIT,'123','2','','push',validated_artifact='tested-image-123-1')==('123','1')
    for value in ('tested-image-999-1','tested-image-123-3',''):
        with pytest.raises(Blocked):select(COMMIT,'123','2','','push',validated_artifact=value)


def test_manual_retry_skips_delivery_only_attempt_but_not_failed_validation():
    rows={'git/ref/heads/main':{'object':{'sha':COMMIT}},'actions/runs/123':{'head_sha':COMMIT,'head_branch':'main','event':'push',
        'path':'.github/workflows/ci.yml','status':'completed','run_attempt':2},
        'actions/runs/123/attempts/2/jobs?per_page=100':{'total_count':1,'jobs':[{'name':'delivery / apply','conclusion':'failure'}]},
        'actions/runs/123/attempts/1/jobs?per_page=100':{'total_count':1,'jobs':[{'name':'validate','conclusion':'success'}]},
        'actions/runs/123/artifacts?per_page=100':{'total_count':1,'artifacts':[{'name':'tested-image-123-1','expired':False}]}}
    assert select(COMMIT,'124','1','123','workflow_dispatch',fetch=rows.__getitem__)==('123','1')
    rows['actions/runs/123/attempts/2/jobs?per_page=100']['jobs']=[{'name':'validate','conclusion':'failure'}]
    with pytest.raises(Blocked,match='ci_check_not_successful'):select(COMMIT,'124','1','123','workflow_dispatch',fetch=rows.__getitem__)


def test_owner_and_additional_reviewer_is_rejected(monkeypatch):
    module = deliver
    monkeypatch.setenv("GITHUB_REPOSITORY", module.REPOSITORY)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    reviewers = [{"type": "User", "reviewer": {"id": 8453151}}]

    def github(path):
        if path.startswith("git/"):
            return {"object": {"sha": COMMIT}}
        if "deployment-branch-policies" in path:
            return dict(total_count=1, branch_policies=[dict(type="branch", name="main")])
        rules = [dict(type="required_reviewers", reviewers=reviewers)] if path.endswith("infrastructure") else []
        return dict(can_admins_bypass=False, protection_rules=rules,
                    deployment_branch_policy=dict(protected_branches=False, custom_branch_policies=True))

    monkeypatch.setattr(module, "github", github)
    module.verify_github(COMMIT)
    reviewers.append({"type": "Team", "reviewer": {"id": 1}})
    with pytest.raises(Blocked, match="missing_infrastructure_reviewer"):
        module.verify_github(COMMIT)

def test_repair_interrupted_archive_never_restarts_worker(tmp_path, trusted, monkeypatch):
    aws = FakeAWS(tmp_path)
    candidate(aws)
    original = aws.immutable

    def fail(key, data):
        if key.endswith("/assembly.zip"):
            raise RuntimeError("archive offline")
        return original(key, data)

    aws.immutable = fail
    args = dict(identifier=IDENTIFIER,commit=COMMIT,candidate="v2",route="application",directory=tmp_path)
    with pytest.raises(RuntimeError, match="archive offline"):
        deliver.apply(aws, **args)
    trace = list(aws.ecs.trace)
    aws.immutable = original
    monkeypatch.setenv("DELIVERY_ENVIRONMENT", "production-infrastructure")
    deliver.apply(aws, **args, recovery=True)
    assert aws.ecs.trace == trace and aws.writes[-1].endswith("/receipt.json")


def test_tooling_only_prepare_is_noop_and_uses_current_image(tmp_path, trusted, monkeypatch):
    aws = FakeAWS(tmp_path)
    monkeypatch.setattr(deliver, 'source_changes', lambda *args: False)
    monkeypatch.setenv('FILINGS_PRIVATE_CONFIG_JSON', '{}')
    monkeypatch.setattr(deliver, 'synthesize', lambda directory, digest, private, settings, **kwargs:
        (templates(digest), archive(templates(digest))))
    bundle, _ = deliver.prepare(aws, identifier=IDENTIFIER, commit=COMMIT, directory=tmp_path,
        manifest=image_manifest(), published_digest=NEW)
    assert (bundle['route'], bundle['reason'], bundle['digest']) == ('noop', 'no_runtime_change', OLD)
    assert not aws.ecs.trace and not aws.updates


@pytest.mark.parametrize('paths,expected', [(['scripts/deliver.py'], False),
    (['.github/workflows/infra.yml', 'tests/unit/test_delivery.py'], False),
    (['infra/cdk/ingestion_stack.py'], False), (['README.md'], False),
    (['src/finbot_ingestion/__init__.py', 'scripts/deliver.py'], True),
    (['pyproject.toml'], True), (['Dockerfile'], True), (['.dockerignore'], True)])
def test_paths_select_image_only_without_forcing_infrastructure_review(paths, expected, monkeypatch):
    monkeypatch.setattr(deliver.subprocess, 'run', lambda *args, **kwargs: None)
    monkeypatch.setattr(deliver.subprocess, 'check_output', lambda *args, **kwargs: '\n'.join(paths))
    assert deliver.source_changes(COMMIT, 'b'*40) is expected


def test_application_plus_tooling_uses_automatic_exact_target(tmp_path, trusted, monkeypatch):
    aws = FakeAWS(tmp_path)
    monkeypatch.setenv('FILINGS_PRIVATE_CONFIG_JSON', '{}')
    monkeypatch.setattr(deliver, 'synthesize', lambda directory, digest, private, settings, **kwargs:
        (templates(digest), archive(templates(digest))))
    bundle, _ = deliver.prepare(aws, identifier=IDENTIFIER, commit=COMMIT, directory=tmp_path,
        manifest=image_manifest(), published_digest=NEW)
    assert (bundle['route'], bundle['digest']) == ('application', NEW)
    assert not aws.ecs.trace


def test_approved_candidate_with_unknown_resource_blocks_before_stop(tmp_path, trusted, monkeypatch):
    aws = FakeAWS(tmp_path)
    value = candidate(aws, route='infrastructure')
    value['target']['runtime']['Resources']['Unknown'] = {'Type': 'AWS::SSM::Parameter', 'Properties': {}}
    assembly = archive(value['target'])
    value['assembly_sha256'] = sha256(assembly)
    aws.data[f'candidates/{IDENTIFIER}/assembly.zip'] = assembly
    aws.data[f'candidates/{IDENTIFIER}/bundle.json'] = canonical(value)
    monkeypatch.setenv('DELIVERY_ENVIRONMENT', 'production-infrastructure')
    with pytest.raises(Blocked, match='resource_migration_required'):
        deliver.apply(aws, identifier=IDENTIFIER, commit=COMMIT, candidate='v2', route='infrastructure', directory=tmp_path)
    assert not aws.ecs.trace and not aws.updates and not aws.writes


@pytest.mark.parametrize("rollback", [True, False])
def test_discovery_rechecks_historical_receipt_on_apply(tmp_path, trusted, monkeypatch, rollback):
    from scripts import delivery_core as core
    monkeypatch.setattr(core, "REPOSITORY", core.DISCOVERY)
    monkeypatch.setattr(deliver, "REPOSITORY", core.DISCOVERY)
    aws = FakeAWS(tmp_path)
    source = COMMIT + "-99-1"
    aws.receipt.update(release=source, digest=NEW if rollback else OLD,
                       configuration_sha256=sha256(canonical(comparable(aws.before["baseline_task"]))))
    aws.receipt["manifest"]["repository"] = core.FILINGS
    monkeypatch.setattr(deliver, "source_changes", lambda *args: False)
    monkeypatch.setenv("FILINGS_PRIVATE_CONFIG_JSON", "{}")
    target = templates(OLD)
    target["runtime"]["Resources"]["Alarm"]["Properties"]["Threshold"] = 20
    monkeypatch.setattr(deliver, "synthesize", lambda *a, **kw: (target, archive(target)))
    bundle, _ = deliver.prepare(aws, identifier=IDENTIFIER, commit=COMMIT, directory=tmp_path,
                                rollback=source if rollback else None)
    assert bundle["historical_release"] == source
    assert bundle["manifest"]["repository"] == core.FILINGS
    deliver.verify_candidate_manifest(aws, bundle)
    forged = deepcopy(bundle)
    forged["manifest"]["run_id"] = "999"
    with pytest.raises(Blocked, match="wrong_retained_image"):
        deliver.verify_candidate_manifest(aws, forged)
    del bundle["historical_release"]
    with pytest.raises(Blocked, match="invalid_release_id"):
        deliver.verify_candidate_manifest(aws, bundle)


def test_identity_switch_is_one_way_for_archive_only(monkeypatch):
    from scripts import delivery_core as core
    old = dict(image_manifest(), repository=core.FILINGS)
    new = dict(old, repository=core.DISCOVERY)
    monkeypatch.setattr(core, "REPOSITORY", core.FILINGS)
    with pytest.raises(Blocked):
        verify_image_manifest(new, retained=True)
    monkeypatch.setattr(core, "REPOSITORY", core.DISCOVERY)
    verify_image_manifest(new, commit=COMMIT)
    verify_image_manifest(old, retained=True)
    with pytest.raises(Blocked):
        verify_image_manifest(old)
    with pytest.raises(Blocked):
        verify_image_manifest(old, retained=True, commit=COMMIT)
    for repo in ("other/finbot-filings", "other/finbot-discovery", "ilancooke/other"):
        with pytest.raises(Blocked):
            verify_image_manifest(dict(old, repository=repo), retained=True)
    seed = dict(old, artifact_origin="verified-deployed-seed", runtime_checks="reviewed_deployment_evidence",
                tar_sha256=None, run_id=None, run_attempt=None, source_comparison_sha256="f"*64)
    verify_image_manifest(seed, retained=True)
    with pytest.raises(Blocked):
        verify_image_manifest(seed)
