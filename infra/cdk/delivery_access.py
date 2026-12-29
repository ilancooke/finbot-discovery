"""Separately administered access/archive. CI cannot deploy or change this stack."""
import json
from pathlib import Path
from aws_cdk import Stack, CfnOutput, RemovalPolicy
from aws_cdk import aws_iam as iam, aws_s3 as s3

PREFIX = 'finbot-filings'
# Share the runtime role's reviewed immutable identity. Resource names stay fixed.
_production = json.loads(Path(__file__).with_name("config.prod.json").read_text())["github_subject"]
SUBJECT = _production.removesuffix(":environment:production")
if SUBJECT == _production or SUBJECT not in {
    "repo:ilancooke@8453151/finbot-filings@1341430877",
    "repo:ilancooke@8453151/finbot-discovery@1341430877",
}:
    raise ValueError("Unexpected production repository identity")


class DeliveryAccessStack(Stack):
    def __init__(self, scope, construct_id, *, setup, **kwargs):
        super().__init__(scope, construct_id, termination_protection=True, **kwargs)
        account, region = setup['account'], setup['region']
        def arn(service, resource):
            return f'arn:aws:{service}:{region}:{account}:{resource}'
        stack_arns = [arn('cloudformation', f'stack/finbot-prod-{kind}/*') for kind in ('state','runtime')]
        task_arn = arn('ecs','task-definition/finbot-prod-ingestion:*')
        service_arn = arn('ecs','service/finbot-prod/finbot-prod')
        cluster_arn = arn('ecs','cluster/finbot-prod')
        repo_arn = arn('ecr','repository/finbot-prod-ingestion')
        task_roles = [setup['task_role_arn'], setup['execution_role_arn']]
        archive = s3.Bucket(self,'Archive',bucket_name=setup['archive_bucket'],versioned=True,
            encryption=s3.BucketEncryption.S3_MANAGED,block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,removal_policy=RemovalPolicy.RETAIN)
        for sid,conditions in [('RequireConditionalWrites',{'Null':{'s3:if-none-match':'true'}}),
                               ('RequireCreateOnlyValue',{'StringNotEquals':{'s3:if-none-match':'*'}}),
                               ('RequireEncryption',{'StringNotEquals':{'s3:x-amz-server-side-encryption':'AES256'}})]:
            archive.add_to_resource_policy(iam.PolicyStatement(sid=sid,effect=iam.Effect.DENY,
                principals=[iam.AnyPrincipal()],actions=['s3:PutObject'],resources=([archive.arn_for_objects('*')] if sid == 'RequireEncryption' else
                    [archive.arn_for_objects(prefix+'/*') for prefix in ('authorization','releases','candidates','diagnostics')]),
                conditions=conditions))
        pointer = archive.arn_for_objects("current.json")
        archive.add_to_resource_policy(iam.PolicyStatement(sid="RequireConditionalPointer", effect=iam.Effect.DENY,
            principals=[iam.AnyPrincipal()], actions=["s3:PutObject"], resources=[pointer],
            conditions={"Null": {"s3:if-match": "true", "s3:if-none-match": "true"}}))
        provider = iam.OpenIdConnectProvider.from_open_id_connect_provider_arn(self,'GitHub',
            f'arn:aws:iam::{account}:oidc-provider/token.actions.githubusercontent.com')
        roles = {kind:iam.Role(self,kind.title(),role_name=f'{PREFIX}-delivery-{kind}',assumed_by=iam.OpenIdConnectPrincipal(
            provider,conditions={'StringEquals':{'token.actions.githubusercontent.com:aud':'sts.amazonaws.com',
            'token.actions.githubusercontent.com:sub':SUBJECT+':environment:'+env}}))
            for kind,env in [('plan','production-plan'),('infrastructure','production-infrastructure')]}
        roles['application'] = iam.Role.from_role_arn(self,'ExistingApplication',setup['application_role_arn'],mutable=True)
        executor = iam.Role(self,'InfrastructureExecutor',role_name=PREFIX+'-infrastructure-executor',
            assumed_by=iam.ServicePrincipal('cloudformation.amazonaws.com'))
        boundaries = {}
        for kind in ('task','execution'):
            document = setup[kind+'_boundary']
            boundaries[kind] = iam.ManagedPolicy(self,kind.title()+'Boundary',managed_policy_name=f'{PREFIX}-{kind}-boundary',
                document=iam.PolicyDocument.from_json(document))
        catalogue = set(json.loads((Path(__file__).parents[1]/'delivery/sdk-actions.json').read_text())['actions'])
        def allow(role, actions, resources, **kwargs):
            role.add_to_principal_policy(iam.PolicyStatement(actions=actions,resources=resources,**kwargs))
        def sdk(role,actions,resources,**kwargs):
            if not set(actions) <= catalogue:
                raise ValueError('Regenerate and review Autopilot SDK action catalogue')
            allow(role,actions,resources,**kwargs)
        def deny(role,actions,**kwargs):
            allow(role,actions,['*'],effect=iam.Effect.DENY,**kwargs)
        # Provider reads are observed independently from DescribeType, not inferred
        # from application SDK calls. Resource families remain installer-bound.
        reads = json.loads((Path(__file__).parents[1]/'delivery/provider-reads.json').read_text())['resources']
        groups = {}
        for kind,actions in reads.items():
            if isinstance(actions,list):
                for action in actions:
                    service = action.split(':')[0]
                    if service != 'kms':  # Existing resources use no customer-managed KMS key.
                        groups.setdefault(service,set()).add(action)
        read_resources = {
            'cloudwatch':[arn('cloudwatch','alarm:finbot-prod-runtime-*')],
            'dynamodb':[arn('dynamodb','table/finbot-prod-'+name) for name in ('companies','calendar','filings','artifacts')],
            'ec2':['*'], 'ecr':[repo_arn], 'ecs':[cluster_arn,service_arn,task_arn],
            'iam':setup['metadata_role_arns']+task_roles+[setup['application_role_arn']],
            'lambda':[setup['provider_function_arn']],
            'logs':[arn('logs','log-group:/finbot/finbot-prod'),arn('logs','log-group:/finbot/finbot-prod:*')],
            's3':['arn:aws:s3:::'+setup['raw_bucket']],
            'sns':setup['topic_arns']+setup['subscription_arns'],
            'sqs':[arn('sqs','finbot-prod-failed-work')],
        }
        role_arns = [setup['application_role_arn'],executor.role_arn,roles['plan'].role_arn,roles['infrastructure'].role_arn]+task_roles
        for identity in [*roles.values(),executor]:
            for service,actions in groups.items():
                if service == 'ecs':
                    # DescribeTaskDefinition currently has no resource-level authorization.
                    allow(identity,['ecs:DescribeTaskDefinition'],['*'])
                    actions = actions-{'ecs:DescribeTaskDefinition'}
                if service == 'logs':
                    unscoped = actions & {'logs:DescribeLogGroups','logs:DescribeResourcePolicies'}
                    allow(identity,sorted(unscoped),['*'])
                    actions = actions-unscoped
                if actions:
                    allow(identity,sorted(actions),read_resources[service])
            allow(identity,['cloudformation:BatchDescribeTypeConfigurations'],['*'])
            sdk(identity,['iam:GetRole','iam:GetRolePolicy','iam:ListRolePolicies','iam:ListAttachedRolePolicies'],role_arns)
            sdk(identity,['iam:GetPolicy','iam:GetPolicyVersion'],[b.managed_policy_arn for b in boundaries.values()]+
                [f'arn:aws:iam::{account}:policy/finbot-filings-delivery-access-InfrastructureOverflowPolicy*'])
            sdk(identity,['iam:GetOpenIDConnectProvider'],[provider.open_id_connect_provider_arn])
        cf_read = ['cloudformation:DescribeStacks','cloudformation:GetTemplate','cloudformation:ListStackResources',
                   'cloudformation:DetectStackDrift','cloudformation:DetectStackResourceDrift','cloudformation:DescribeStackResourceDrifts']
        for kind,role in roles.items():
            sdk(role,cf_read,stack_arns)
            sdk(role,['cloudformation:DescribeStackDriftDetectionStatus'],['*'])
            sdk(role,['ecs:DescribeServices'],[service_arn])
            sdk(role,['ecs:ListTasks'],['*'],conditions={'ArnEquals':{'ecs:cluster':cluster_arn}})
            sdk(role,['ecs:DescribeTasks'],[arn('ecs','task/finbot-prod/*')])
            sdk(role,['ecr:DescribeImages','ecr:BatchGetImage'],[repo_arn])
            sdk(role,['s3:GetObject','s3:GetObjectVersion'],[archive.arn_for_objects(p+'/*') for p in ('candidates','releases','authorization')])
            sdk(role, ["s3:GetObject"], [pointer])
            if kind != "plan":
                sdk(role, ["s3:PutObject"], [pointer], conditions={
                    "StringEquals": {"s3:x-amz-server-side-encryption": "AES256"},
                    "Null": {"s3:if-match": "false"}})
            sdk(role,['s3:PutObject'],[archive.arn_for_objects(('candidates' if kind=='plan' else 'releases')+'/*'),archive.arn_for_objects('diagnostics/*')],
                conditions={'StringEquals':{'s3:x-amz-server-side-encryption':'AES256','s3:if-none-match':'*'}})
            deny(role,['sts:AssumeRole','cloudformation:ExecuteChangeSet','cloudformation:CreateChangeSet','cloudformation:CreateStack',
                'cloudformation:DeleteStack','cloudformation:SetStackPolicy','iam:CreateRole','iam:PutRolePolicy','iam:AttachRolePolicy',
                'iam:PutRolePermissionsBoundary','iam:CreatePolicyVersion','iam:SetDefaultPolicyVersion','iam:UpdateAssumeRolePolicy'])
            if kind != 'infrastructure':
                deny(role,['cloudformation:UpdateStack','iam:PassRole'] if kind=='plan' else ['cloudformation:UpdateStack'])
            if kind == 'plan':
                deny(role,['ecs:RegisterTaskDefinition','ecs:UpdateService','ecr:PutImage','ecr:InitiateLayerUpload','ecr:UploadLayerPart','ecr:CompleteLayerUpload'])
            if kind == 'infrastructure':
                sdk(role,['cloudformation:UpdateStack'],stack_arns,conditions={'ArnEquals':{'cloudformation:RoleArn':executor.role_arn},'Null':{'cloudformation:RoleArn':'false'}})
                sdk(role,['iam:PassRole'],[executor.role_arn],conditions={'StringEquals':{'iam:PassedToService':'cloudformation.amazonaws.com'}})
                deny(role,['cloudformation:UpdateStack'],conditions={'ArnNotEquals':{'cloudformation:RoleArn':executor.role_arn}})
                deny(role,['cloudformation:UpdateStack'],conditions={'Null':{'cloudformation:RoleArn':'true'}})
                sdk(role,['ecs:UpdateService'],[service_arn])
                sdk(role,['ecs:RegisterTaskDefinition'],[task_arn])
                sdk(role,['iam:PassRole'],task_roles,conditions={'StringEquals':{'iam:PassedToService':'ecs-tasks.amazonaws.com'}})
        # Application keeps its existing ECS/ECR/PassRole permissions. No new role
        # can edit that policy or the delivery identities/boundary maximums.
        allow(executor,cf_read,stack_arns)
        allow(executor,['ecs:RegisterTaskDefinition','ecs:DeregisterTaskDefinition','ecs:TagResource','ecs:UntagResource','ecs:ListTagsForResource'],[task_arn])
        allow(executor,['ecs:UpdateService','ecs:TagResource','ecs:UntagResource','ecs:ListTagsForResource',
                        'ecs:DescribeServiceDeployments','ecs:ListServiceDeployments','ecs:StopServiceDeployment'],
              [service_arn,arn('ecs','service-deployment/finbot-prod/finbot-prod/*')])
        allow(executor,['iam:PassRole'],task_roles,conditions={'StringEquals':{'iam:PassedToService':'ecs-tasks.amazonaws.com'}})
        allow(executor,['iam:PutRolePolicy','iam:DeleteRolePolicy'],task_roles)
        allow(executor,['cloudwatch:PutMetricAlarm','cloudwatch:DeleteAlarms','cloudwatch:TagResource','cloudwatch:UntagResource'],[arn('cloudwatch','alarm:finbot-prod-runtime-*')])
        allow(executor,['sns:SetTopicAttributes'],[a for a in setup['topic_arns'] if ':finbot-prod-runtime-' in a])
        allow(executor,['logs:PutRetentionPolicy'],[arn('logs','log-group:/finbot/finbot-prod'),arn('logs','log-group:/finbot/finbot-prod:*')])
        allow(executor,['dynamodb:UpdateContinuousBackups'],read_resources['dynamodb'])
        allow(executor,['sqs:SetQueueAttributes','sqs:TagQueue','sqs:UntagQueue'],read_resources['sqs'])
        # Explicit escape/destructive denies do not include bounded task-role inline updates.
        deny(executor,['iam:CreateRole','iam:UpdateAssumeRolePolicy','iam:AttachRolePolicy','iam:CreatePolicy','iam:CreatePolicyVersion',
                       'iam:SetDefaultPolicyVersion','iam:PutRolePermissionsBoundary','iam:DeleteRolePermissionsBoundary',
                       's3:DeleteObject','s3:DeleteObjectVersion','dynamodb:DeleteTable','sqs:DeleteQueue','sns:Subscribe','sns:Publish',
                       'ecs:RunTask','ecs:DeleteService','cloudformation:UpdateStack','sts:AssumeRole'])
        for kind,role in roles.items():
            CfnOutput(self,kind.title()+'RoleArn',value=role.role_arn)
        CfnOutput(self,'InfrastructureExecutorArn',value=executor.role_arn)
        CfnOutput(self,'ArchiveBucket',value=archive.bucket_name)
        for kind,boundary in boundaries.items():
            CfnOutput(self,kind.title()+'BoundaryArn',value=boundary.managed_policy_arn)
