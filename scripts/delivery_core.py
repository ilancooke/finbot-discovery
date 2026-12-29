"""Pure release rules. No AWS, Docker, provider calls or private public output."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

COMPATIBILITY = 'filings-filing-ready-source-retries-v1'
FILINGS = 'ilancooke/finbot-filings'
DISCOVERY = 'ilancooke/finbot-discovery'
# Reviewed cutover pin. Never select a trusted repository from workflow inputs.
REPOSITORY = DISCOVERY


def subject_for(repository):
    if repository not in (FILINGS, DISCOVERY):
        raise ValueError("unexpected_repository")
    return f"repo:ilancooke@8453151/{repository.split('/')[1]}@1341430877"


SUBJECT = subject_for(REPOSITORY)


class Blocked(RuntimeError):
    pass


def require(condition, reason):
    if not condition:
        raise Blocked(reason)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), default=str).encode()


def sha256(content):
    return hashlib.sha256(content).hexdigest()


def release_id(value):
    require(bool(re.fullmatch(r'[0-9a-f]{40}-[0-9]+-[0-9]+', value)), 'invalid_release_id')
    return value


def image_digest(value):
    require(bool(re.fullmatch(r'sha256:[0-9a-f]{64}', value)), 'invalid_image_digest')
    return value


def verify_image_manifest(manifest, *, commit=None, run=None, attempt=None, tar=None, retained=False):
    # Only archived evidence may carry the pre-rename name. CI inputs stay exact.
    historical = (retained and REPOSITORY == DISCOVERY and manifest.get('repository') == FILINGS
                  and all(v is None for v in (commit, run, attempt, tar)))
    require(manifest.get('schema_version') == 1 and (manifest.get('repository') == REPOSITORY or historical)
            and manifest.get('platform') == 'linux/arm64' and manifest.get('compatibility') == COMPATIBILITY, 'unverified_image')
    require(bool(re.fullmatch(r'[0-9a-f]{40}', manifest.get('source_commit', ''))), 'invalid_image_source')
    image_digest(manifest.get('image_id', ''))
    if manifest.get('artifact_origin') == 'verified-deployed-seed':
        # A seed records reviewed deployment/source evidence, not invented CI
        # run identity, original tar bytes or a newly executed hosted test.
        require(manifest.get('runtime_checks') == 'reviewed_deployment_evidence'
                and manifest.get('tar_sha256') is None and manifest.get('run_id') is None and manifest.get('run_attempt') is None
                and re.fullmatch(r'[0-9a-f]{64}', manifest.get('source_comparison_sha256', '')), 'invalid_seed_provenance')
        require(all(v is None for v in (commit,run,attempt,tar)), 'seed_is_not_a_ci_build')
        return
    require(manifest.get('artifact_origin') == 'ci-build' and manifest.get('runtime_checks') == 'passed', 'unverified_image')
    require(all(re.fullmatch(r'[0-9]+', str(manifest.get(k, ''))) for k in ('run_id', 'run_attempt')), 'invalid_image_run')
    require(bool(re.fullmatch(r'[0-9a-f]{64}', manifest.get('tar_sha256', ''))), 'invalid_image_checksum')
    for key, expected in (('source_commit', commit), ('run_id', run), ('run_attempt', attempt)):
        require(expected is None or str(manifest[key]) == str(expected), 'wrong_image_provenance')
    if tar is not None:
        require(file_sha256(tar) == manifest['tar_sha256'], 'image_tar_checksum_mismatch')


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def clean_template(template):
    value = deepcopy(template)
    # Ignore only CDK-generated annotations. Other metadata remains a reviewed change.
    for resource in value.get('Resources', {}).values():
        metadata = resource.get('Metadata', {})
        metadata.pop('aws:cdk:path', None)
        if not metadata:
            resource.pop('Metadata', None)
    return value


def single(template, kind):
    values = [(k, v) for k, v in template['Resources'].items() if v['Type'] == kind]
    require(len(values) == 1, 'unexpected_resource_inventory')
    return values[0]


def preserve_cdk_analytics(before, after):
    """Keep installed non-operational CDK telemetry across synth platforms."""
    result = deepcopy(after)
    for kind in ('state','runtime'):
        old={k:r for k,r in before[kind]['Resources'].items() if r['Type']=='AWS::CDK::Metadata'}
        new={k:r for k,r in result[kind]['Resources'].items() if r['Type']=='AWS::CDK::Metadata'}
        require(old.keys()==new.keys(), 'cdk_metadata_inventory_change')
        for logical,resource in new.items():
            require(set(resource.get('Properties',{}))==set(old[logical].get('Properties',{}))=={'Analytics'}, 'unknown_cdk_metadata')
            resource['Properties']['Analytics']=old[logical]['Properties']['Analytics']
    return result


def code_neutral(template):
    value = clean_template(template)
    _, task = single(value, 'AWS::ECS::TaskDefinition')
    containers = task['Properties']['ContainerDefinitions']
    require(len(containers) == 1 and containers[0]['Name'] == 'ingestion', 'unexpected_container')
    containers[0]['Image'] = '<verified-image>'
    return value


def changes(before, after):
    result = []
    for stack in ('state', 'runtime'):
        old, new = clean_template(before[stack]), clean_template(after[stack])
        for logical in sorted(old['Resources'].keys() | new['Resources'].keys()):
            a, b = old['Resources'].get(logical), new['Resources'].get(logical)
            if a != b:
                result.append((stack, logical, a, b))
    return result


def validate_infrastructure(before, after, *, task_policy_ids=()):
    """Supported in-place changes only; destructive/schema/access/network migrations stay separate."""
    for stack in ('state', 'runtime'):
        a, b = clean_template(before[stack]), clean_template(after[stack])
        for key in set(a) | set(b):
            if key not in {'Resources', 'Parameters', 'Rules'}:
                require(a.get(key) == b.get(key), 'template_contract_change_requires_migration')
        # The protected synth removes only CDK's bootstrap-version dependency.
        for key in ('Parameters', 'Rules'):
            old, new = deepcopy(a.get(key, {})), deepcopy(b.get(key, {}))
            legacy = 'BootstrapVersion' if key == 'Parameters' else 'CheckBootstrapVersion'
            old.pop(legacy, None)
            new.pop(legacy, None)
            require(old == new and legacy not in b.get(key, {}), 'unsupported_template_parameters')
    for stack, logical, old, new in changes(before, after):
        if old is None and new is not None and stack == 'runtime' and new['Type'] == 'AWS::CloudWatch::Alarm':
            require('AlarmName' not in new.get('Properties', {}), 'alarm_name_migration')
            continue
        require(old is not None and new is not None and old['Type'] == new['Type'], 'resource_migration_required')
        # Preserve resource policies outside Properties, including retain protections.
        require({k: v for k, v in old.items() if k != 'Properties'} ==
                {k: v for k, v in new.items() if k != 'Properties'}, 'resource_lifecycle_change')
        a, b = old.get('Properties', {}), new.get('Properties', {})
        changed = {k for k in a.keys() | b.keys() if a.get(k) != b.get(k)}
        kind = new['Type']
        allowed = {
            'AWS::ECS::TaskDefinition': {'ContainerDefinitions', 'Cpu', 'Memory'},
            'AWS::CloudWatch::Alarm': {'Threshold', 'EvaluationPeriods', 'DatapointsToAlarm', 'ActionsEnabled', 'AlarmDescription', 'TreatMissingData'},
            'AWS::Logs::LogGroup': {'RetentionInDays'},
            'AWS::DynamoDB::Table': {'PointInTimeRecoverySpecification'},
            'AWS::SQS::Queue': {'MessageRetentionPeriod'},
            'AWS::IAM::Policy': {'PolicyDocument'},
            'AWS::SNS::TopicPolicy': {'PolicyDocument'},
        }.get(kind, set())
        require(changed <= allowed, 'unsupported_infrastructure_migration')
        if kind == 'AWS::SNS::TopicPolicy':
            require(stack == 'runtime' and logical.startswith('AlarmNotificationsPolicy') and a['Topics'] == b['Topics'], 'topic_policy_migration')
            x, y = deepcopy(a['PolicyDocument']), deepcopy(b['PolicyDocument'])
            for doc in (x,y):
                allow = [s for s in doc['Statement'] if s['Effect'] == 'Allow']
                require(len(allow) == 1 and allow[0]['Principal'] == {'Service':'cloudwatch.amazonaws.com'}
                        and allow[0]['Action'] == 'sns:Publish', 'alarm_publisher_migration')
                sources = allow[0]['Condition']['ArnEquals'].pop('aws:SourceArn')
                require(isinstance(sources,list) and sources and all(isinstance(v,dict) and set(v)=={'Fn::GetAtt'}
                    and len(v['Fn::GetAtt']) == 2 and v['Fn::GetAtt'][1] == 'Arn'
                    and after['runtime']['Resources'].get(v['Fn::GetAtt'][0],{}).get('Type') == 'AWS::CloudWatch::Alarm' for v in sources), 'alarm_source_migration')
            require(x == y, 'alarm_policy_migration')
        if kind == 'AWS::IAM::Policy':
            require(stack == 'runtime' and logical in task_policy_ids and a.get('Roles') == b.get('Roles'), 'delivery_policy_is_immutable')
        if kind == 'AWS::Logs::LogGroup':
            require(b.get('RetentionInDays', 0) >= a.get('RetentionInDays', 0), 'retention_reduction_blocked')
        if kind == 'AWS::SQS::Queue':
            require(b.get('MessageRetentionPeriod', 0) >= a.get('MessageRetentionPeriod', 0), 'retention_reduction_blocked')
        if kind == 'AWS::DynamoDB::Table':
            require(b.get('PointInTimeRecoverySpecification', {}).get('PointInTimeRecoveryEnabled') is True, 'backup_disable_blocked')
        if kind == 'AWS::ECS::TaskDefinition':
            require(a.get('TaskRoleArn') == b.get('TaskRoleArn') and a.get('ExecutionRoleArn') == b.get('ExecutionRoleArn'), 'task_role_change')
            require(len(b['ContainerDefinitions']) == 1, 'unexpected_container')
            x, y = a['ContainerDefinitions'][0], b['ContainerDefinitions'][0]
            mutable = {'Image', 'Environment'}
            require({k: v for k, v in x.items() if k not in mutable} ==
                    {k: v for k, v in y.items() if k not in mutable}, 'runtime_contract_change')
            old_env = {e['Name']: e['Value'] for e in x.get('Environment', [])}
            new_env = {e['Name']: e['Value'] for e in y.get('Environment', [])}
            # These are data/credential identities, not routine configuration toggles.
            protected = {'LIVE_INGESTION_START_AT', 'SEC_USER_AGENT', 'ARTIFACT_BUCKET', 'FILING_READY_TOPIC_ARN',
                         'INGESTION_DEAD_LETTER_QUEUE_URL', 'AWS_REGION'} | {k for k in old_env if k.endswith('_TABLE')}
            require(all(old_env.get(k) == new_env.get(k) for k in protected), 'data_identity_or_cutoff_migration')
            require(new_env.get('INGESTION_SOURCE_RETRY_ENABLED') == old_env.get('INGESTION_SOURCE_RETRY_ENABLED'), 'retry_state_migration')
            allowed_environment = {'CALENDAR_PROVIDER','CALENDAR_LOOKAHEAD_DAYS','CALENDAR_FULL_REFRESH_SECONDS',
                'CALENDAR_NEAR_TERM_REFRESH_SECONDS','CALENDAR_PROVIDER_ATTEMPTS','YAHOO_CACHE_DIR'}
            require(old_env.keys() == new_env.keys() and all(old_env[k] == new_env[k] for k in old_env.keys()-allowed_environment), 'unknown_environment_migration')


def classify(before, after, *, access_verified=False, digest_changed=False, task_policy_ids=()):
    validate_infrastructure(before, after, task_policy_ids=task_policy_ids)
    if before['state'] == after['state'] and code_neutral(before['runtime']) == code_neutral(after['runtime']):
        if not digest_changed:
            return 'noop', 'no_runtime_change'
        if access_verified:
            return 'application', 'tested_image_only'
        return 'infrastructure', 'automatic_access_not_proven'
    return 'infrastructure', 'reviewed_configuration'


def safe_summary(bundle):
    return {'result':bundle.get('result','prepared'), 'release': bundle['release'], 'commit': bundle['tooling_commit'], 'route': bundle['route'],
            'reason': bundle['reason'], 'rollback': bool(bundle.get('rollback_release')),
            'changes': [{'stack': stack, 'type': (new or old)['Type'],
                         'action': 'add' if old is None else 'new task revision' if new['Type'] == 'AWS::ECS::TaskDefinition' else 'update'} for stack, _, old, new in
                        changes(bundle['baseline']['templates'], bundle['target'])]}
