"""Owner-gated, same-image qualification before enabling automatic delivery."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import traceback
import uuid

from botocore.exceptions import ClientError

from scripts.delivery_aws import AWS
from scripts.authorization import PROOF_CHECKS, POLICY
from scripts.delivery_core import canonical, require, sha256, release_id
from scripts.deliver import verify_github, PRIVATE_CONTEXT
from scripts.release import comparable, registration, release_signals


def denied(call, **kwargs):
    try:
        call(**kwargs)
    except ClientError as error:
        require(error.response['Error']['Code'] in {'AccessDenied', 'AccessDeniedException', 'UnauthorizedOperation'},
                'denial_not_proven')
        return
    raise ValueError('unexpected_permission')


def qualify(aws, *, commit, identifier, directory):
    require(aws.settings['automatic_application_enabled'] is False, 'qualification_after_activation')
    verify_github(commit)
    aws.verify_account('application')
    fingerprint = aws.access_fingerprint()
    aws.drift()
    runner = aws.runner(directory/'checkpoint.json')
    before = aws.snapshot(runner)
    receipt = aws.baseline_receipt(before)
    aws.retained(receipt['release'])
    kwargs = dict(StackName=aws.settings['runtime_stack'], UsePreviousTemplate=True, Capabilities=['CAPABILITY_NAMED_IAM'])
    denied(aws.cf.update_stack, **kwargs)
    denied(aws.cf.update_stack, **kwargs, RoleARN=aws.settings['infrastructure_executor_arn'])
    denied(aws.cf.update_stack, StackName='finbot-filings-delivery-access', UsePreviousTemplate=True,
           RoleARN=aws.settings['infrastructure_executor_arn'], Capabilities=['CAPABILITY_NAMED_IAM'])
    role = aws.settings['application_role_arn'].rsplit('/', 1)[1]
    names = aws.iam.list_role_policies(RoleName=role)['PolicyNames']
    require(names, 'missing_application_policy')
    policy = aws.iam.get_role_policy(RoleName=role, PolicyName=names[0])['PolicyDocument']
    denied(aws.iam.put_role_policy, RoleName=role, PolicyName=names[0], PolicyDocument=canonical(policy).decode())
    denied(aws.ecs.update_service, cluster=aws.settings['cluster'], service='finbot-denial-probe', desiredCount=0)
    wrong = registration(before['task'])
    wrong['taskRoleArn'] = aws.settings['infrastructure_executor_arn']
    denied(aws.ecs.register_task_definition, **wrong)
    denied(aws.sts.assume_role, RoleArn=aws.settings['infrastructure_executor_arn'], RoleSessionName='denial-probe')
    pointer = aws.s3.get_object(Bucket=aws.settings['archive_bucket'], Key='current.json')['Body'].read()
    denied(aws.s3.put_object, Bucket=aws.settings['archive_bucket'], Key='current.json', Body=pointer, ServerSideEncryption='AES256')
    try:
        aws.s3.put_object(Bucket=aws.settings['archive_bucket'], Key='current.json', Body=pointer,
                          ServerSideEncryption='AES256', IfMatch='"deliberately-wrong-etag"')
    except ClientError as error:
        require(error.response['Error']['Code'] == 'PreconditionFailed', 'pointer_cas_not_proven')
    else:
        raise ValueError('pointer_cas_not_proven')
    prefix = 'releases/'+identifier+'/'
    aws.immutable(prefix+'qualification-intent.json', canonical(dict(baseline=before, commit=commit)))
    # Use the existing stop/observed-STOPPED/start/restoration implementation.
    # No proof is asserted until the actual restricted identity completes it.
    runner.deploy(before['digest'], activation_approved=aws.settings['activation_approved'],
                  source_commit=commit, is_current=lambda: (verify_github(commit) or True))
    aws.drift()
    after = aws.snapshot(runner)
    require(before['templates'] == after['templates'] and before['runtime_policies'] == after['runtime_policies']
            and before['stacks'] == after['stacks'] and before['baseline_task'] == after['baseline_task']
            and comparable(before['task']) == comparable(after['task']) and before['digest'] == after['digest']
            and {k:v for k,v in before['service'].items() if k != 'taskDefinition'} ==
                {k:v for k,v in after['service'].items() if k != 'taskDefinition'}, 'qualification_changed_settings')
    aws.immutable(prefix+'bundle.json', canonical(dict(manifest=receipt['manifest'], baseline=before, qualification=True)))
    aws.finish(dict(schema_version=1, release=identifier, result='verified', tooling_commit=commit,
        manifest=receipt['manifest'], digest=after['digest'], configuration_sha256=sha256(canonical(comparable(after['baseline_task']))),
        after_signature=sha256(canonical(after)), rollback_release=None), after)
    checks = {key:False for key in PROOF_CHECKS}
    for key in ('application_success', 'deny_cloudformation', 'deny_iam', 'deny_other_service',
                'deny_other_task_roles', 'deny_bootstrap', 'deny_access_stack', 'pointer_scope_verified',
                'baseline_seed_verified', 'singleton_restoration_verified'):
        checks[key] = True
    aws.immutable(prefix+'qualification.json', canonical(dict(schema_version=2,deployment_policy=POLICY,checks=checks, access_sha256=fingerprint,
        source_commit=commit, release=identifier, operation='same_verified_image_singleton_handoff')))


def main():
    require(os.environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch', 'qualification_requires_dispatch')
    aws = AWS(json.loads(os.environ['FILINGS_BINDINGS_JSON']))
    commit = os.environ['GITHUB_SHA']
    identifier = release_id(commit+'-'+os.environ['GITHUB_RUN_ID']+'-'+os.environ['GITHUB_RUN_ATTEMPT'])
    PRIVATE_CONTEXT.update(aws=aws, release=identifier)
    with tempfile.TemporaryDirectory() as temporary, release_signals():
        qualify(aws, commit=commit, identifier=identifier, directory=Path(temporary))


if __name__ == '__main__':
    os.umask(0o077)
    capture = io.StringIO()
    try:
        with redirect_stdout(capture), redirect_stderr(capture):
            main()
    except BaseException:
        traceback.print_exc(file=capture)
        (Path(os.environ['RUNNER_TEMP'])/'qualification.local.txt').write_text(capture.getvalue())
        if PRIVATE_CONTEXT.get('aws'):
            try:
                PRIVATE_CONTEXT['aws'].immutable('diagnostics/qualification-'+uuid.uuid4().hex+'.txt', capture.getvalue().encode())
            except Exception:
                pass
        print('Application qualification failed. Inspect private evidence and runtime before retrying. Automatic mode remains disabled.')
        raise SystemExit(1)
    print('Restricted same-image handoff and permission checks verified. Automatic mode remains disabled.')
