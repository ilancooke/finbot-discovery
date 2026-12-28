"""Prepare an owner-only, separately reviewed installation bundle. Never applies it."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from scripts.delivery_aws import bindings
from scripts.delivery_core import require, canonical

ROOT = Path(__file__).resolve().parents[1]
EXTRA = {'raw_bucket','metadata_role_arns','provider_function_arn','topic_arns','subscription_arns','task_boundary','execution_boundary'}


def validate_setup(value):
    settings = bindings({k:v for k,v in value.items() if k not in EXTRA})
    require(set(value) == set(settings)|EXTRA, 'invalid_setup_fields')
    account, region = settings['account'],settings['region']
    require(re.fullmatch(r'finbot-prod-state-artifacts[a-z0-9-]+',value['raw_bucket']), 'wrong_raw_bucket')
    require(value['metadata_role_arns'] and all(re.fullmatch(f'arn:aws:iam::{account}:role/finbot-prod-runtime-[A-Za-z0-9-]+',a)
            for a in value['metadata_role_arns']), 'wrong_metadata_role')
    require(re.fullmatch(f'arn:aws:lambda:{region}:{account}:function:finbot-prod-runtime-[A-Za-z0-9-]+',value['provider_function_arn']), 'wrong_provider_function')
    require(value['topic_arns'] and all(re.fullmatch(f'arn:aws:sns:{region}:{account}:finbot-prod-(?:runtime-[A-Za-z0-9-]+|filing-ready|artifact-ready)',a)
            for a in value['topic_arns']), 'wrong_topic')
    require(value['subscription_arns'] and all(any(a.startswith(topic+':') for topic in value['topic_arns']) and
            re.fullmatch(r'[0-9a-f-]{36}',a.rsplit(':',1)[1]) for a in value['subscription_arns']), 'wrong_subscription')
    allowed = {
        'task':{'dynamodb:GetItem','dynamodb:Query','dynamodb:PutItem','dynamodb:UpdateItem','s3:GetObject','s3:ListBucket',
                's3:PutObject','sns:Publish','sqs:SendMessage'},
        'execution':{'ecr:GetAuthorizationToken','ecr:BatchGetImage','ecr:BatchCheckLayerAvailability','ecr:GetDownloadUrlForLayer',
                     'logs:CreateLogStream','logs:PutLogEvents'},
    }
    resources = {
        'dynamodb':{f'arn:aws:dynamodb:{region}:{account}:table/finbot-prod-{n}'+suffix for n in ('companies','calendar','filings','artifacts') for suffix in ('','/index/*')},
        's3':{'arn:aws:s3:::'+value['raw_bucket'],'arn:aws:s3:::'+value['raw_bucket']+'/*'},
        'sns':{f'arn:aws:sns:{region}:{account}:finbot-prod-filing-ready'},
        'sqs':{f'arn:aws:sqs:{region}:{account}:finbot-prod-failed-work'},
        'ecr':{f'arn:aws:ecr:{region}:{account}:repository/finbot-prod-ingestion'},
        'logs':{f'arn:aws:logs:{region}:{account}:log-group:/finbot/finbot-prod:*'},
    }
    for kind in ('task','execution'):
        document = value[kind+'_boundary']
        require(set(document) == {'Version','Statement'} and document['Version'] == '2012-10-17' and document['Statement'], 'invalid_boundary')
        for statement in document['Statement']:
            require(set(statement) <= {'Sid','Effect','Action','Resource','Condition'} and statement['Effect'] in {'Allow','Deny'}, 'invalid_boundary_statement')
            actions = statement['Action'] if isinstance(statement['Action'],list) else [statement['Action']]
            targets = statement['Resource'] if isinstance(statement['Resource'],list) else [statement['Resource']]
            for action in actions:
                ceiling = allowed[kind] if statement['Effect']=='Allow' else {'s3:DeleteObject','s3:DeleteObjectVersion'}
                require(action in ceiling, 'boundary_action_outside_runtime_ceiling')
                permitted = {'*'} if action=='ecr:GetAuthorizationToken' else resources[action.split(':')[0]]
                require(targets and set(targets) <= permitted, 'boundary_resource_outside_runtime_ceiling')
                if action=='s3:PutObject' and statement['Effect']=='Allow':
                    require(statement.get('Condition',{}).get('StringEquals',{}).get('s3:if-none-match') == '*', 'boundary_requires_immutable_writes')
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--config',type=Path)
    group.add_argument('--example',action='store_true')
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--private-config',type=Path,help='Private account/contact input for reviewed runtime reconciliation')
    parser.add_argument('--image-digest',help='Read-only verified currently deployed compatible digest; installer only')
    args = parser.parse_args(argv)
    try:
        os.umask(0o077)
        output = args.output.resolve()
        require(ROOT not in output.parents or ROOT/'build' in output.parents, 'keep_setup_outside_git')
        config = ROOT/'infra/delivery/setup.example.json' if args.example else args.config
        value = validate_setup(json.loads(config.read_text()))
        require(args.example or args.private_config is not None and args.image_digest is not None, 'production_setup_requires_verified_image_and_private_config')
        require(not output.exists(), 'setup_output_must_be_new')
        output.mkdir(parents=True,mode=0o700)
        (output/'setup.local.json').write_bytes(canonical(value))
        env = {k:v for k,v in os.environ.items() if not k.startswith('AWS_')}
        env.update(AWS_EC2_METADATA_DISABLED='true',AWS_CONFIG_FILE=os.devnull,AWS_SHARED_CREDENTIALS_FILE=os.devnull,
                   JSII_RUNTIME_PACKAGE_CACHE=str(output/'jsii'))
        result = subprocess.run([str(ROOT/'infra/cdk/.venv/bin/python'),str(ROOT/'infra/cdk/access_app.py'),
            '--config',str(output/'setup.local.json'),'--output',str(output/'cdk.out')],cwd=ROOT,env=env,capture_output=True,timeout=180)
        (output/'synthesis.log').write_bytes(result.stdout+result.stderr)
        require(result.returncode == 0,'setup_synthesis_failed_inspect_private_log')
        (output/'bindings.local.json').write_bytes(canonical({k:v for k,v in value.items() if k not in EXTRA}))
        specification = json.loads((ROOT/'infra/delivery/phase0-setup.json').read_text())
        from scripts.deliver import synthesize
        from scripts.delivery_core import image_digest
        private_path = ROOT/'infra/cdk/config.private.example.json' if args.example else args.private_config
        private = json.loads(private_path.read_text())
        digest = image_digest(args.image_digest or 'sha256:'+'0'*64)
        _, assembly = synthesize(output/'runtime-reconciliation',digest,private,value)
        (output/'runtime-reconciliation.zip').write_bytes(assembly)
        (output/'github-environments.json').write_bytes(canonical(specification['github']))
        from scripts.delivery_aws import PROOF_CHECKS
        from scripts.delivery_core import COMPATIBILITY, REPOSITORY
        (output/'permission-proof.example.json').write_bytes(canonical(dict(schema_version=2,deployment_policy='owner-reviewed-main-v1',
            account=value['account'],runtime_stack=value['runtime_stack'],
            qualification_release='REVIEW_ACTUAL_QUALIFICATION_RELEASE',source_commit='REVIEW_ACTUAL_QUALIFICATION_COMMIT',
            qualification_evidence=None,policy_evidence=None,
            access_sha256='REVIEW_INSTALLED_ACCESS_FINGERPRINT',checks={key:False for key in PROOF_CHECKS})))
        (output/'seed-attestation.example.json').write_bytes(canonical(dict(release=value['seed_release'],
            tooling_commit='REVIEW_CURRENT_CHECKOUT_COMMIT',snapshot_sha256='REVIEW_CURRENT_SNAPSHOT_SHA256',digest=digest,
            source_comparison_verified=False,checkpoint_compatibility_verified=False,private_comparison_sha256='REVIEW_PRIVATE_COMPARISON_SHA256',
            manifest=dict(schema_version=1,repository=REPOSITORY,artifact_origin='verified-deployed-seed',source_commit='REVIEW_COMPARED_SOURCE_COMMIT',
                run_id=None,run_attempt=None,tar_sha256=None,image_id='REVIEW_CURRENT_IMAGE_CONFIG_SHA256',platform='linux/arm64',
                compatibility=COMPATIBILITY,runtime_checks='reviewed_deployment_evidence',source_comparison_sha256='REVIEW_PRIVATE_COMPARISON_SHA256'))))
        (output/'repository-variables.json').write_bytes(canonical({'FINBOT_DELIVERY_ENABLED':'false','FILINGS_DELIVERY_V2_ENABLED':'false'}))
        for path in output.rglob('*'):
            if path.is_file():
                path.chmod(0o600)
        print('Prepared private installation bundle. No AWS or GitHub changes applied.')
        return 0
    except Exception:
        print('Setup preparation failed; inspect private inputs or synthesis.log.',file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
