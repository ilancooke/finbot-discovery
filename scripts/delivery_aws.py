"""AWS metadata, immutable evidence and bounded CloudFormation I/O for filings."""
import base64
from copy import deepcopy
import json
import re
import time
import uuid

from scripts.release_history import History

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from scripts.delivery_core import Blocked, canonical, require, sha256, release_id, image_digest, single, verify_image_manifest
from scripts.release import Release, comparable, registration

PROOF_CHECKS = ("independent_workflow_protection", "pointer_scope_verified", 'application_success', 'deny_cloudformation', 'deny_iam', 'deny_other_service',
                'deny_other_task_roles', 'deny_bootstrap', 'deny_access_stack', 'exact_provider_path_verified',
                'baseline_seed_verified', 'github_gates_verified', 'singleton_restoration_verified')
STABLE = {'CREATE_COMPLETE', 'UPDATE_COMPLETE', 'UPDATE_ROLLBACK_COMPLETE'}
APPLICATION_METADATA_POLICY = 'ExistingApplicationPolicyAA1E6463'


def bindings(value):
    required = {'account', 'region', 'state_stack', 'runtime_stack', 'archive_bucket', 'repository_uri', 'cluster', 'service',
                'application_role_arn', 'task_role_arn', 'execution_role_arn', 'infrastructure_executor_arn',
                'task_policy_ids', 'seed_release', 'automatic_application_enabled', 'permissions_proof', 'activation_approved'}
    require(set(value) == required, 'invalid_bindings')
    require(re.fullmatch(r'\d{12}', value['account']) and re.fullmatch(r'[a-z]{2}-[a-z]+-\d', value['region']), 'invalid_target')
    require(value['state_stack'] == 'finbot-prod-state' and value['runtime_stack'] == 'finbot-prod-runtime'
            and value['cluster'] == value['service'] == 'finbot-prod', 'wrong_target')
    require(value['repository_uri'] == f"{value['account']}.dkr.ecr.{value['region']}.amazonaws.com/finbot-prod-ingestion", 'wrong_repository')
    require(re.fullmatch(r'finbot-filings-releases-[a-z0-9-]+', value['archive_bucket']), 'wrong_archive')
    for name, prefix in [('application_role_arn', 'ReleaseRole'), ('task_role_arn', 'TaskRole'), ('execution_role_arn', 'ExecutionRole')]:
        require(value[name].startswith(f"arn:aws:iam::{value['account']}:role/finbot-prod-runtime-{prefix}"), 'wrong_role')
    require(value['infrastructure_executor_arn'] == f"arn:aws:iam::{value['account']}:role/finbot-filings-infrastructure-executor", 'wrong_executor')
    require(isinstance(value['task_policy_ids'], list) and len(value['task_policy_ids']) == 2
            and all(re.fullmatch(r'(TaskRole|ExecutionRole)DefaultPolicy[0-9A-F]{8}', p) for p in value['task_policy_ids']), 'wrong_task_policies')
    for key in ('automatic_application_enabled', 'activation_approved'):
        require(type(value[key]) is bool, 'invalid_bindings')
    release_id(value['seed_release'])
    return value


def resolve(value, *, physical, exports, account, region):
    """Resolve only the intrinsics used in the existing no-lookup stacks; unknowns block."""
    if isinstance(value, list):
        return [resolve(x, physical=physical, exports=exports, account=account, region=region) for x in value]
    if not isinstance(value, dict):
        return value
    def rec(x):
        return resolve(x, physical=physical, exports=exports, account=account, region=region)
    if set(value) == {'Ref'}:
        ref = value['Ref']
        known = {'AWS::AccountId': account, 'AWS::Region': region, 'AWS::Partition': 'aws', 'AWS::URLSuffix': 'amazonaws.com'}
        require(ref in physical or ref in known, 'unknown_template_reference')
        return physical[ref] if ref in physical else known[ref]
    if set(value) == {'Fn::ImportValue'}:
        key = rec(value['Fn::ImportValue'])
        require(key in exports, 'unknown_stack_export')
        return exports[key]
    if set(value) == {'Fn::GetAtt'}:
        logical, attr = value['Fn::GetAtt']
        key = logical + '.' + attr
        require(key in physical, 'unknown_resource_attribute')
        return physical[key]
    if set(value) == {'Fn::Split'}:
        separator, text = value['Fn::Split']
        return rec(text).split(separator)
    if set(value) == {'Fn::Select'}:
        index, items = value['Fn::Select']
        return rec(items)[int(index)]
    if set(value) == {'Fn::Join'}:
        separator, items = value['Fn::Join']
        return separator.join(str(x) for x in rec(items))
    require(not any(k.startswith('Fn::') for k in value), 'unsupported_intrinsic')
    return {k: rec(v) for k, v in value.items()}


def service_contract(actual, template, physical, exports, settings):
    _, service = single(template, 'AWS::ECS::Service')
    props = resolve(service['Properties'], physical=physical, exports=exports, account=settings['account'], region=settings['region'])
    require(actual.get('clusterArn') == f"arn:aws:ecs:{settings['region']}:{settings['account']}:cluster/{settings['cluster']}"
            and actual.get('serviceArn') == f"arn:aws:ecs:{settings['region']}:{settings['account']}:service/{settings['cluster']}/{settings['service']}", 'wrong_service_identity')
    fields = {'ServiceName': 'serviceName', 'LaunchType': 'launchType', 'PlatformVersion': 'platformVersion',
              'EnableExecuteCommand': 'enableExecuteCommand', 'SchedulingStrategy': 'schedulingStrategy',
              'DeploymentController': 'deploymentController', 'PropagateTags': 'propagateTags',
              'EnableECSManagedTags': 'enableECSManagedTags', 'HealthCheckGracePeriodSeconds': 'healthCheckGracePeriodSeconds'}
    for source, target in fields.items():
        if source in props:
            expected = props[source]
            if isinstance(expected, dict):
                expected = {k[0].lower()+k[1:]: v for k,v in expected.items()}
            require(actual.get(target) == expected, 'unexpected_service_configuration')
    require(not actual.get('placementConstraints') and not actual.get('placementStrategy') and not actual.get('volumeConfigurations')
            and not actual.get('vpcLatticeConfigurations') and not actual.get('serviceConnectResources'), 'unexpected_service_extension')
    actual_tags = [t for t in actual.get('tags',[]) if not t['key'].startswith('aws:cloudformation:')]
    expected_tags = [{'key':t['Key'],'value':t['Value']} for t in props.get('Tags',[])]
    require(sorted(actual_tags,key=lambda t:t['key']) == sorted(expected_tags,key=lambda t:t['key']), 'service_tag_drift')
    require(not actual.get('loadBalancers') and not actual.get('serviceRegistries') and not actual.get('capacityProviderStrategy')
            and not actual.get('serviceConnectConfiguration', {}).get('enabled')
            and actual.get('availabilityZoneRebalancing', 'DISABLED') == 'DISABLED', 'unexpected_service_attachment')
    network = props['NetworkConfiguration']['AwsvpcConfiguration']
    observed = actual['networkConfiguration']['awsvpcConfiguration']
    require(observed.get('assignPublicIp') == network['AssignPublicIp'] and
            sorted(observed.get('subnets', [])) == sorted(network['Subnets']) and
            sorted(observed.get('securityGroups', [])) == sorted(network['SecurityGroups']), 'unexpected_service_network')
    deployment = props['DeploymentConfiguration']
    observed = actual['deploymentConfiguration']
    for source, target in [('MinimumHealthyPercent','minimumHealthyPercent'), ('MaximumPercent','maximumPercent'),
                           ('DeploymentCircuitBreaker','deploymentCircuitBreaker')]:
        expected = deployment[source]
        if isinstance(expected, dict):
            expected = {k[0].lower()+k[1:]: v for k,v in expected.items()}
        actual_value = observed.get(target)
        if source == 'DeploymentCircuitBreaker':
            # ECS now returns these documented defaults even when CF omits them.
            # Normalize only those defaults; changed/unknown controls still block.
            expected = deepcopy(expected)
            actual_value = deepcopy(actual_value or {})
            defaults = {'resetOnHealthyTask':True, 'thresholdConfiguration':{'type':'BOUNDED_PERCENT','value':50}}
            for key, default in defaults.items():
                expected.setdefault(key, default)
                actual_value.setdefault(key, default)
        require(actual_value == expected, 'unexpected_service_deployment')
    require(not observed.get('lifecycleHooks') and not observed.get('alarms', {}).get('enable') and observed.get('strategy','ROLLING') == 'ROLLING'
            and observed.get('bakeTimeInMinutes',0) == 0, 'unexpected_service_alarm_rollback')
    require(actual.get('schedulingStrategy','REPLICA') == 'REPLICA' and actual.get('propagateTags','NONE') == 'NONE', 'unexpected_service_strategy')
    # Revision and intended count are the only accepted differences from CF's stopped template.
    return {k: actual.get(k) for k in ['serviceArn','serviceName','clusterArn','taskDefinition','desiredCount',
        'deploymentConfiguration','networkConfiguration','launchType','platformVersion','enableExecuteCommand',
        'schedulingStrategy','deploymentController','propagateTags','enableECSManagedTags','availabilityZoneRebalancing','tags']}


class AWS(History):
    require = staticmethod(require)
    validate_id = staticmethod(release_id)

    def __init__(self, settings):
        self.settings = bindings(settings)
        options = dict(region_name=settings['region'], config=Config(connect_timeout=5, read_timeout=15,
                       retries={'mode':'standard', 'total_max_attempts':3}))
        self.cf = boto3.client('cloudformation', **options)
        self.ecs = boto3.client('ecs', **options)
        self.ecr = boto3.client('ecr', **options)
        self.s3 = boto3.client('s3', **options)
        self.iam = boto3.client('iam', **options)
        self.sns = boto3.client('sns', **options)
        self.sqs = boto3.client('sqs', **options)
        self.sts = boto3.client('sts', **options)

    def verify_account(self, kind=None):
        identity = self.sts.get_caller_identity()
        require(identity['Account'] == self.settings['account'], 'wrong_account')
        if kind is not None:
            roles = {'application':self.settings['application_role_arn'].rsplit('/',1)[1],
                     'plan':'finbot-filings-delivery-plan','infrastructure':'finbot-filings-delivery-infrastructure'}
            require(kind in roles and identity['Arn'].startswith(f"arn:aws:sts::{self.settings['account']}:assumed-role/{roles[kind]}/"), 'wrong_delivery_identity')

    def runner(self, path):
        def checkpoint(value):
            self.last_checkpoint = value
            self.put('diagnostics/checkpoints/'+str(uuid.uuid4())+'.json', canonical(value))
        return Release(ecs=self.ecs, ecr=self.ecr, cluster=self.settings['cluster'], service=self.settings['service'],
                       repository_uri=self.settings['repository_uri'], baseline=self.baseline(), manifest_path=path, checkpoint_sink=checkpoint)

    def baseline(self):
        response = self.cf.describe_stacks(StackName=self.settings['runtime_stack'])
        require(len(response['Stacks']) == 1 and response['Stacks'][0]['StackStatus'] in STABLE, 'unstable_runtime_stack')
        outputs = {o['OutputKey']: o['OutputValue'] for o in response['Stacks'][0].get('Outputs', [])}
        arn = outputs.get('BaselineTaskDefinitionArn', '')
        require(re.fullmatch(f"arn:aws:ecs:{self.settings['region']}:{self.settings['account']}:task-definition/finbot-prod-ingestion:[0-9]+", arn), 'missing_baseline_output')
        return arn

    def get(self, key, *, version=None):
        args = dict(Bucket=self.settings['archive_bucket'], Key=key)
        if version is not None:
            args['VersionId'] = version
        response = self.s3.get_object(**args)
        require(response.get('ServerSideEncryption') == 'AES256' and response.get('VersionId') not in (None,'null',''), 'unprotected_archive')
        data = response['Body'].read(20*1024*1024+1)
        require(len(data) <= 20*1024*1024, 'archive_too_large')
        return data

    def put(self, key, data):
        response = self.s3.put_object(Bucket=self.settings['archive_bucket'], Key=key, Body=data,
            IfNoneMatch='*', ServerSideEncryption='AES256', ChecksumSHA256=base64.b64encode(bytes.fromhex(sha256(data))).decode())
        require(response.get('VersionId') not in (None,'null',''), 'unversioned_archive')
        return response['VersionId']

    def stack(self, name):
        response = self.cf.describe_stacks(StackName=name)
        require(len(response['Stacks']) == 1, 'wrong_stack_inventory')
        state = response['Stacks'][0]
        require(state['StackStatus'] in STABLE, 'unstable_stack')
        template = self.cf.get_template(StackName=name, TemplateStage='Original')['TemplateBody']
        if isinstance(template, str):
            template = json.loads(template)
        for parameter in state.get('Parameters', []):
            require(parameter['ParameterKey'] == 'BootstrapVersion' and parameter['ParameterValue'] == '/cdk-bootstrap/hnb659fds/version'
                    and int(parameter.get('ResolvedValue', '0')) >= 6, 'unsupported_parameters')
        physical = {}
        for page in self.cf.get_paginator('list_stack_resources').paginate(StackName=name):
            for resource in page['StackResourceSummaries']:
                require(resource.get('PhysicalResourceId'), 'missing_physical_resource')
                physical[resource['LogicalResourceId']] = resource['PhysicalResourceId']
        outputs = {o['OutputKey']: o['OutputValue'] for o in state.get('Outputs', [])}
        return dict(id=state['StackId'], status=state['StackStatus'], updated=str(state.get('LastUpdatedTime', state['CreationTime'])),
            role=state.get('RoleARN'), parameters=state.get('Parameters', []), physical=physical, outputs=outputs, template=template)

    def drift(self, *, sleep=time.sleep):
        for key in ('state_stack', 'runtime_stack'):
            name = self.settings[key]
            stack = self.stack(name)
            # Service task revision/count are explicitly verified separately; do not hide other drift.
            ids = [k for k,r in stack['template']['Resources'].items() if r['Type'] != 'AWS::ECS::Service']
            require(0 < len(ids) <= 100, 'unsupported_drift_scope')
            token = self.cf.detect_stack_drift(StackName=name, LogicalResourceIds=ids)['StackDriftDetectionId']
            for _ in range(90):
                response = self.cf.describe_stack_drift_detection_status(StackDriftDetectionId=token)
                if response['DetectionStatus'] == 'DETECTION_COMPLETE':
                    if response['StackDriftStatus'] != 'IN_SYNC':
                        changed = []
                        args = dict(StackName=name, StackResourceDriftStatusFilters=['MODIFIED','DELETED'])
                        while True:
                            page = self.cf.describe_stack_resource_drifts(**args)
                            changed.extend(page['StackResourceDrifts'])
                            if not page.get('NextToken'):
                                break
                            args['NextToken'] = page['NextToken']
                        require(response['StackDriftStatus'] == 'DRIFTED' and changed, 'unexplained_drift')
                        for item in changed:
                            self._known_access_drift(stack, item)
                    break
                require(response['DetectionStatus'] != 'DETECTION_FAILED', 'drift_check_failed')
                sleep(2)
            else:
                raise Blocked('drift_timeout')

    def _known_access_drift(self, stack, item):
        # The separately administered access stack owns this one extra inline
        # policy on the existing release role. CF reports it as an aggregate ADD.
        # All trust/boundary/removal/other-policy differences remain blocking.
        logical = item['LogicalResourceId']
        role = self.settings['application_role_arn'].rsplit('/',1)[1]
        resource = stack['template']['Resources'].get(logical, {})
        differences = item.get('PropertyDifferences', [])
        require(resource.get('Type') == item['ResourceType'] == 'AWS::IAM::Role'
            and stack['physical'].get(logical) == role and item['StackResourceDriftStatus'] == 'MODIFIED'
            and not resource.get('Properties',{}).get('Policies') and differences, 'unexplained_drift')
        for difference in differences:
            require(difference['DifferenceType'] == 'ADD' and re.fullmatch(r'/Policies/[0-9]+',difference['PropertyPath']), 'unexplained_drift')
            added = json.loads(difference['ActualValue'])
            require(set(added) == {'PolicyName','PolicyDocument'} and added['PolicyName'] == APPLICATION_METADATA_POLICY, 'unexplained_drift')
            actual = self.iam.get_role_policy(RoleName=role, PolicyName=APPLICATION_METADATA_POLICY)['PolicyDocument']
            self.access_fingerprint()
            # The CF aggregate renderer omits some S3 conditions. IAM is the
            # authority: compare the complete document to this job's pinned read,
            # whose hash must match the separately approved proof before auto apply.
            require(canonical(actual) == canonical(self._access_documents[role]['inline'][APPLICATION_METADATA_POLICY]), 'access_policy_drift')

    def snapshot(self, runner):
        state, runtime = self.stack(self.settings['state_stack']), self.stack(self.settings['runtime_stack'])
        baseline = runtime['outputs'].get('BaselineTaskDefinitionArn')
        require(baseline == self.baseline(), 'baseline_output_changed')
        runner.baseline = baseline
        actual = runner.service_state()
        require(len(actual.get('deployments', [])) == 1 and actual['deployments'][0].get('rolloutState') == 'COMPLETED', 'unsettled_service')
        task, base = runner.task_definition(actual['taskDefinition']), runner.task_definition(baseline)
        runner.validate_task(task)
        runner.validate_task(base)
        require(base['taskRoleArn'] == self.settings['task_role_arn'] and base['executionRoleArn'] == self.settings['execution_role_arn'], 'wrong_runtime_roles')
        require(comparable(task) == comparable(base), 'unexpected_task_configuration')
        digest = task['containerDefinitions'][0]['image'].split('@')[1]
        self.image(digest)
        runner.await_revision(actual['taskDefinition'], digest, actual['desiredCount'])
        exports = {v['Export']['Name']: state['outputs'][k] for k,v in state['template'].get('Outputs',{}).items() if 'Export' in v}
        physical = deepcopy(runtime['physical'])
        # GetAtt ARN values used by the stopped service (task definition is a Ref).
        for logical,r in runtime['template']['Resources'].items():
            if r['Type'] == 'AWS::EC2::SecurityGroup':
                physical[logical+'.GroupId'] = physical[logical]
            elif r['Type'] == 'AWS::CloudWatch::Alarm':
                physical[logical+'.Arn'] = f"arn:aws:cloudwatch:{self.settings['region']}:{self.settings['account']}:alarm:{physical[logical]}"
            elif r['Type'] == 'AWS::IAM::Role':
                physical[logical+'.Arn'] = f"arn:aws:iam::{self.settings['account']}:role/{physical[logical]}"
            elif r['Type'] == 'AWS::ECS::Cluster':
                physical[logical+'.Arn'] = f"arn:aws:ecs:{self.settings['region']}:{self.settings['account']}:cluster/{self.settings['cluster']}"
            elif r['Type'] == 'AWS::Logs::LogGroup':
                # CloudFormation's Arn attribute includes the trailing :*.
                physical[logical+'.Arn'] = f"arn:aws:logs:{self.settings['region']}:{self.settings['account']}:log-group:{physical[logical]}:*"
        stable_service = service_contract(actual, runtime['template'], physical, exports, self.settings)
        state_physical = deepcopy(state['physical'])
        for logical, resource in state['template']['Resources'].items():
            kind = resource['Type']
            if kind == 'AWS::S3::Bucket':
                state_physical[logical+'.Arn'] = 'arn:aws:s3:::'+state_physical[logical]
            if kind == 'AWS::SQS::Queue':
                state_physical[logical+'.Arn'] = f"arn:aws:sqs:{self.settings['region']}:{self.settings['account']}:{resource['Properties']['QueueName']}"
        policy_state = {}
        for group, resource_map in ((state,state_physical),(runtime,physical)):
            for logical, resource in group['template']['Resources'].items():
                if resource['Type'] not in {'AWS::SNS::TopicPolicy','AWS::SQS::QueuePolicy'}:
                    continue
                props = resolve(resource['Properties'],physical=resource_map,exports=exports,account=self.settings['account'],region=self.settings['region'])
                if resource['Type'] == 'AWS::SNS::TopicPolicy':
                    policies = [self.sns.get_topic_attributes(TopicArn=arn)['Attributes']['Policy'] for arn in props['Topics']]
                else:
                    policies = [self.sqs.get_queue_attributes(QueueUrl=url,AttributeNames=['Policy'])['Attributes']['Policy'] for url in props['Queues']]
                require(all(canonical(json.loads(p)) == canonical(props['PolicyDocument']) for p in policies), 'resource_policy_drift')
                policy_state[logical] = props['PolicyDocument']
        oidc = self.iam.get_open_id_connect_provider(OpenIDConnectProviderArn=f"arn:aws:iam::{self.settings['account']}:oidc-provider/token.actions.githubusercontent.com")
        require(oidc['Url'] == 'token.actions.githubusercontent.com' and oidc['ClientIDList'] == ['sts.amazonaws.com'], 'oidc_provider_drift')
        policy_state['oidc'] = {k:oidc[k] for k in ('Url','ClientIDList','ThumbprintList')}
        for logical, resource in runtime['template']['Resources'].items():
            if resource['Type'] != 'AWS::IAM::Policy':
                continue
            policy = resource['Properties']
            decoded = resolve(policy, physical=physical, exports=exports, account=self.settings['account'], region=self.settings['region'])
            require(len(decoded['Roles']) == 1, 'unexpected_policy_binding')
            actual_policy = self.iam.get_role_policy(RoleName=decoded['Roles'][0], PolicyName=decoded['PolicyName'])['PolicyDocument']
            require(canonical(actual_policy) == canonical(decoded['PolicyDocument']), 'runtime_policy_drift')
            policy_state[logical] = actual_policy
        return dict(runtime_policies=policy_state, stacks={'state': {k:v for k,v in state.items() if k != 'template'},
                            'runtime': {k:v for k,v in runtime.items() if k != 'template'}},
                    templates={'state': state['template'], 'runtime': runtime['template']}, service=stable_service,
                    task=registration(task), baseline_task=registration(base), digest=digest)

    def image(self, digest, manifest=None):
        image_digest(digest)
        response = self.ecr.describe_images(repositoryName='finbot-prod-ingestion', imageIds=[{'imageDigest':digest}])
        rows = response.get('imageDetails', [])
        require(len(rows) == 1 and rows[0]['imageDigest'] == digest and rows[0].get('imageManifestMediaType') in
                {'application/vnd.docker.distribution.manifest.v2+json','application/vnd.oci.image.manifest.v1+json'}, 'missing_single_platform_image')
        if manifest is not None:
            response = self.ecr.batch_get_image(repositoryName='finbot-prod-ingestion',imageIds=[{'imageDigest':digest}],
                acceptedMediaTypes=['application/vnd.docker.distribution.manifest.v2+json','application/vnd.oci.image.manifest.v1+json'])
            require(not response.get('failures') and len(response.get('images',[])) == 1, 'missing_image_manifest')
            actual = json.loads(response['images'][0]['imageManifest'])
            require(actual['config']['digest'] == manifest['image_id'], 'image_config_id_mismatch')

    def access_fingerprint(self):
        # One client per job. Apply checks again with fresh clients.
        if not hasattr(self, "_access"):
            self._access = self._read_access()
        return self._access

    def _attached_documents(self, name):
        attached = self.iam.list_attached_role_policies(RoleName=name)
        require(not attached.get('IsTruncated') and len(attached['AttachedPolicies']) <= 1, 'unexpected_managed_policy')
        result = {}
        for policy in attached['AttachedPolicies']:
            arn = policy['PolicyArn']
            # CDK moves excess inline statements into its own managed overflow
            # policy at IAM's aggregate inline-size limit. Pin that exact policy's
            # default-version content; do not allow arbitrary managed grants.
            require(name == 'finbot-filings-delivery-infrastructure' and re.fullmatch(
                f"arn:aws:iam::{self.settings['account']}:policy/finbot-filings-delivery-access-InfrastructureOverflowPolicy[0-9A-F]+-[A-Za-z0-9]+", arn),
                'unexpected_managed_policy')
            version = self.iam.get_policy(PolicyArn=arn)['Policy']['DefaultVersionId']
            result[arn] = self.iam.get_policy_version(PolicyArn=arn, VersionId=version)['PolicyVersion']['Document']
        return result

    def _read_access(self):
        result = {}
        names = [self.settings['application_role_arn'].rsplit('/',1)[1], 'finbot-filings-delivery-plan',
                 'finbot-filings-delivery-infrastructure','finbot-filings-infrastructure-executor']
        for name in names:
            role = self.iam.get_role(RoleName=name)['Role']
            attached = self._attached_documents(name)
            policies = self.iam.list_role_policies(RoleName=name)
            require(not policies.get('IsTruncated'), 'unexpected_policy_pagination')
            result[name] = {'trust':role['AssumeRolePolicyDocument'], 'boundary':role.get('PermissionsBoundary'), 'managed':attached,
                'inline':{p:self.iam.get_role_policy(RoleName=name, PolicyName=p)['PolicyDocument'] for p in sorted(policies['PolicyNames'])}}
        for kind, key in [('task','task_role_arn'), ('execution','execution_role_arn')]:
            role = self.iam.get_role(RoleName=self.settings[key].rsplit('/',1)[1])['Role']
            arn = f"arn:aws:iam::{self.settings['account']}:policy/finbot-filings-{kind}-boundary"
            require(role.get('PermissionsBoundary',{}).get('PermissionsBoundaryArn') == arn, 'missing_runtime_boundary')
            attached = self.iam.list_attached_role_policies(RoleName=role['RoleName'])
            require(not attached.get('IsTruncated') and not attached['AttachedPolicies'], 'unexpected_runtime_managed_policy')
            policy = self.iam.get_policy(PolicyArn=arn)['Policy']
            result[kind] = {'trust':role['AssumeRolePolicyDocument'], 'boundary':self.iam.get_policy_version(
                PolicyArn=arn, VersionId=policy['DefaultVersionId'])['PolicyVersion']['Document']}
        self._access_documents = result
        return sha256(canonical(result))

    def proof(self):
        if not self.settings['automatic_application_enabled']:
            return False
        reference = self.settings['permissions_proof']
        require(isinstance(reference, dict) and set(reference) == {'key','version_id','sha256'} and
                reference['key'].startswith('authorization/'), 'missing_permissions_proof')
        raw = self.get(reference['key'], version=reference['version_id'])
        require(sha256(raw) == reference['sha256'], 'wrong_permissions_proof')
        proof = json.loads(raw)
        require(proof.get('account') == self.settings['account'] and proof.get('runtime_stack') == self.settings['runtime_stack']
                and all(proof.get('checks',{}).get(k) is True for k in PROOF_CHECKS)
                and proof.get('access_sha256') == self.access_fingerprint(), 'unverified_permissions')
        return True

    def baseline_receipt(self, state):
        receipt = super().baseline_receipt(state)
        if receipt["release"] == self.settings["seed_release"]:
            self.retained(receipt["release"])
        return receipt

    def retained(self, identifier):
        release_id(identifier)
        receipt = json.loads(self.get(f'releases/{identifier}/receipt.json'))
        require(receipt.get('release') == identifier and receipt.get('result') == 'verified', 'unverified_retained_release')
        verify_image_manifest(receipt['manifest'])
        self.image(receipt['digest'],receipt['manifest'])
        return receipt

    def update(self, kind, template, identifier, *, sleep=time.sleep):
        require(kind in {'state','runtime'}, 'wrong_stack')
        data = canonical(template)
        require(len(data) <= 51200, 'template_requires_new_transfer_design')
        name = self.settings[kind+'_stack']
        before = self.stack(name)
        if canonical(before['template']) == data:
            return
        try:
            self.cf.update_stack(StackName=name, TemplateBody=data.decode(), RoleARN=self.settings['infrastructure_executor_arn'],
                Capabilities=['CAPABILITY_NAMED_IAM'], ClientRequestToken='filings-'+identifier+'-'+kind,
                Parameters=[{'ParameterKey': p['ParameterKey'], 'UsePreviousValue':True} for p in before['parameters']
                            if p['ParameterKey'] in template.get('Parameters',{})])
        except ClientError as error:
            if error.response['Error']['Code'] == 'ValidationError' and error.response['Error']['Message'] == 'No updates are to be performed.':
                return
            raise
        for _ in range(60):
            response = self.cf.describe_stacks(StackName=name)['Stacks'][0]
            status = response['StackStatus']
            if status == 'UPDATE_COMPLETE':
                require(canonical(self.stack(name)['template']) == data, 'wrong_deployed_template')
                return
            require(status not in {'UPDATE_ROLLBACK_COMPLETE','UPDATE_ROLLBACK_FAILED','UPDATE_FAILED'}, 'infrastructure_update_failed')
            sleep(5)
        raise Blocked('infrastructure_update_timeout')
