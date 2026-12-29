"""Current-main image/infrastructure coordinator; detailed output remains private.

Prepare and apply use one immutable candidate. This module is inert on import.
Live installation, activation, seed adoption and execution require rollout authorization.
"""
import argparse
import base64
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import traceback
import uuid
import zipfile
from urllib.request import Request, urlopen

from scripts.delivery_core import (Blocked, REPOSITORY, COMPATIBILITY, canonical, sha256, require, release_id,
    verify_image_manifest, classify, safe_summary, code_neutral, single, preserve_cdk_analytics)
from scripts.delivery_aws import AWS, resolve
from scripts.release import comparable, release_signals

ROOT = Path(__file__).resolve().parents[1]
PRIVATE_CONTEXT = {}


def github(path):
    request = Request('https://api.github.com/repos/'+REPOSITORY+'/'+path, headers={
        'Authorization':'Bearer '+os.environ['GH_TOKEN'], 'Accept':'application/vnd.github+json', 'X-GitHub-Api-Version':'2022-11-28'})
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def verify_github(commit):
    require(os.environ.get('GITHUB_REPOSITORY') == REPOSITORY and os.environ.get('GITHUB_REF') == 'refs/heads/main'
            and os.environ.get('GITHUB_EVENT_NAME') in {'push','workflow_dispatch'}, 'untrusted_workflow')
    require(re.fullmatch(r'[0-9a-f]{40}', commit), 'invalid_commit')
    require(github('git/ref/heads/main')['object']['sha'] == commit, 'superseded_main')
    for name in ('production-plan','production','production-infrastructure'):
        actual = github('environments/'+name)
        require(actual.get('can_admins_bypass') is False and actual.get('deployment_branch_policy') ==
                {'protected_branches':False,'custom_branch_policies':True}, 'unsafe_environment')
        policies = github('environments/'+name+'/deployment-branch-policies?per_page=100')
        require(policies['total_count'] == 1 and [(p['name'],p['type']) for p in policies['branch_policies']] == [('main','branch')], 'unsafe_environment_branch')
        rules = [p for p in actual['protection_rules'] if p['type'] == 'required_reviewers']
        if name == 'production-infrastructure':
            require(len(rules) == 1 and [(r['type'], r['reviewer']['id'])
                    for r in rules[0]['reviewers']] == [('User', 8453151)], 'missing_infrastructure_reviewer')
        else:
            require(not rules, 'unexpected_application_reviewer')


def source_changes(previous, current):
    require(re.fullmatch(r'[0-9a-f]{40}', previous), 'unknown_source_baseline')
    subprocess.run(['git','merge-base','--is-ancestor',previous,current], cwd=ROOT, check=True, capture_output=True)
    paths = subprocess.check_output(['git','diff','--name-only',previous,current], cwd=ROOT, text=True).splitlines()
    app = any(p.startswith('src/') or p in {'Dockerfile','.dockerignore','pyproject.toml'} for p in paths)
    # Paths choose which tested image to retain, never whether owner approval is needed.
    return app


def write_private(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open('wb') as stream:
        stream.write(data)
    path.chmod(0o600)


def archive_assembly(directory):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(directory.rglob('*')):
            if path.is_file():
                archive.writestr(str(path.relative_to(directory)), path.read_bytes())
    return output.getvalue()


def synthesize(directory, digest, private, settings, *, baseline=None):
    public = json.loads((ROOT/'infra/cdk/config.prod.json').read_text())
    public['image_digest'] = digest
    require(public['region'] == settings['region'] and public['prefix']+'-'+public['environment'] == 'finbot-prod', 'wrong_config_target')
    require(private.get('account') == settings['account'] and set(private) <= {'account','sec_user_agent','alarm_email'}, 'wrong_private_config')
    public_path, private_path = directory/'config.json', directory/'config.local.json'
    write_private(public_path, canonical(public))
    write_private(private_path, canonical(private))
    environment = {k:v for k,v in os.environ.items() if not k.startswith('AWS_')}
    environment.update(FINBOT_INFRA_CONFIG=str(public_path), FINBOT_INFRA_PRIVATE_CONFIG=str(private_path),
        FINBOT_DELIVERY_SYNTH='true', CDK_DISABLE_CLI_TELEMETRY='1', CDK_DISABLE_VERSION_CHECK='1',
        AWS_EC2_METADATA_DISABLED='true', AWS_SHARED_CREDENTIALS_FILE=os.devnull, AWS_CONFIG_FILE=os.devnull,
        JSII_RUNTIME_PACKAGE_CACHE=str(directory/'jsii'))
    output = directory/'cdk.out'
    try:
        subprocess.run([str(ROOT/'node_modules/.bin/cdk'),'synth','--strict','--no-lookups','--quiet','--output',str(output)],
            cwd=ROOT, env=environment, capture_output=True, check=True, timeout=180)
    except subprocess.CalledProcessError as error:
        error.add_note((error.stdout+error.stderr).decode(errors='replace'))
        raise
    templates = {kind:json.loads((output/f'finbot-prod-{kind}.template.json').read_text()) for kind in ('state','runtime')}
    if baseline is not None:
        templates = preserve_cdk_analytics(baseline, templates)
        for kind, template in templates.items():
            write_private(output/f'finbot-prod-{kind}.template.json',canonical(template))
    return templates, archive_assembly(output)


def verify_target(target, baseline, digest, settings):
    _, service = single(target['runtime'], 'AWS::ECS::Service')
    require(service['Properties']['DesiredCount'] == 0, 'infrastructure_must_stay_stopped')
    _, task = single(target['runtime'], 'AWS::ECS::TaskDefinition')
    state = baseline['stacks']['state']
    exports = {v['Export']['Name']:state['outputs'][k] for k,v in target['state'].get('Outputs',{}).items() if 'Export' in v}
    actual = resolve(task['Properties']['ContainerDefinitions'][0]['Image'], physical={}, exports=exports,
                     account=settings['account'], region=settings['region'])
    require(actual == settings['repository_uri']+'@'+digest, 'wrong_target_image')
    require(all(len(canonical(t)) <= 51200 for t in target.values()), 'template_requires_new_transfer_design')


def publish(aws, artifact, commit, run, attempt):
    """Upload the already tested image with the existing application identity; no ECS changes."""
    verify_github(commit)
    aws.verify_account('application')
    manifest = json.loads((artifact/'image-manifest.json').read_text())
    verify_image_manifest(manifest, commit=commit, run=run, attempt=attempt, tar=artifact/'ingestion-image.tar')
    subprocess.run(['docker','load','--input',str(artifact/'ingestion-image.tar')], check=True, capture_output=True, timeout=180)
    actual = subprocess.check_output(['docker','image','inspect',manifest['image_id'],'--format','{{.Architecture}}'], text=True).strip()
    require(actual == 'arm64', 'wrong_loaded_architecture')
    registry, repository = aws.settings['repository_uri'].split('/',1)
    tag = f'{commit}-{run}-{attempt}'
    # An existing immutable tag is accepted only when its manifest's config digest
    # proves it is this exact tested image. No stale-tag fallback.
    def resolve_published():
        response = aws.ecr.batch_get_image(repositoryName=repository, imageIds=[{'imageTag':tag}],
            acceptedMediaTypes=['application/vnd.docker.distribution.manifest.v2+json','application/vnd.oci.image.manifest.v1+json'])
        require(not response.get('failures') and len(response.get('images', [])) == 1, 'missing_published_image')
        image = response['images'][0]
        require(json.loads(image['imageManifest'])['config']['digest'] == manifest['image_id'], 'published_image_id_mismatch')
        digest = image['imageId']['imageDigest']
        aws.image(digest)
        return digest
    try:
        digest = resolve_published()
    except Blocked as error:
        if str(error) != 'missing_published_image':
            raise
        token = aws.ecr.get_authorization_token()['authorizationData'][0]
        user, password = base64.b64decode(token['authorizationToken']).decode().split(':',1)
        try:
            subprocess.run(['docker','login','--username',user,'--password-stdin',registry],input=password.encode(),check=True,capture_output=True,timeout=60)
            subprocess.run(['docker','tag',manifest['image_id'],registry+'/'+repository+':'+tag],check=True,capture_output=True,timeout=30)
            subprocess.run(['docker','push',registry+'/'+repository+':'+tag],check=True,capture_output=True,timeout=300)
            digest = resolve_published()
        finally:
            subprocess.run(['docker','logout',registry],check=False,capture_output=True,timeout=30)
    return digest


def prepare(aws, *, identifier, commit, directory, manifest=None, published_digest=None, rollback=None):
    release_id(identifier)
    verify_github(commit)
    aws.verify_account('plan')
    access_fingerprint = aws.access_fingerprint()
    aws.drift()
    runner = aws.runner(directory/'checkpoint.json')
    baseline = aws.snapshot(runner)
    receipt = aws.baseline_receipt(baseline)
    app_changed = source_changes(receipt['tooling_commit'], commit)
    source_receipt = None
    if rollback:
        source_receipt = aws.retained(rollback)
        require(source_receipt['configuration_sha256'] == sha256(canonical(comparable(baseline['baseline_task']))), 'incompatible_rollback_configuration')
        manifest, digest = source_receipt['manifest'], source_receipt['digest']
        # Current tooling + current infrastructure/settings. Never replay an old stack.
        target = deepcopy(baseline['templates'])
        _, task = single(target['runtime'], 'AWS::ECS::TaskDefinition')
        old_image = task['Properties']['ContainerDefinitions'][0]['Image']
        def replace(value):
            if isinstance(value, str):
                return re.sub(r'sha256:[0-9a-f]{64}', digest, value)
            if isinstance(value, list):
                return [replace(x) for x in value]
            if isinstance(value, dict):
                return {k:replace(v) for k,v in value.items()}
            return value
        task['Properties']['ContainerDefinitions'][0]['Image'] = replace(old_image)
        assembly_dir = directory/'rollback-assembly'
        for kind, template in target.items():
            write_private(assembly_dir/f'finbot-prod-{kind}.template.json', canonical(template))
        assembly = archive_assembly(assembly_dir)
    else:
        if app_changed:
            require(manifest.get('artifact_origin') == 'ci-build', 'not_a_ci_image')
            verify_image_manifest(manifest, commit=commit, run=os.environ['CI_RUN_ID'], attempt=os.environ['CI_RUN_ATTEMPT'])
            require(published_digest, 'missing_tested_digest')
            digest = published_digest
        else:
            source_receipt = receipt
            manifest, digest = receipt['manifest'], baseline['digest']
        private = json.loads(os.environ.pop('FILINGS_PRIVATE_CONFIG_JSON'))
        target, assembly = synthesize(directory, digest, private, aws.settings, baseline=baseline['templates'])
    PRIVATE_CONTEXT['prepared_target'] = target
    verify_image_manifest(manifest, retained=source_receipt is not None)
    # Link old-name evidence to a verified release for apply and recovery.
    historical_release = None
    if manifest['repository'] != REPOSITORY:
        historical_release = source_receipt['release']
        require(digest == source_receipt['digest'], 'wrong_retained_digest')
    aws.image(digest,manifest)
    verify_target(target, baseline, digest, aws.settings)
    route, reason = classify(baseline['templates'],target,
        access_verified=aws.proof(), digest_changed=digest != baseline['digest'], task_policy_ids=aws.settings['task_policy_ids'])
    verify_github(commit)
    version = aws.put(f'candidates/{identifier}/assembly.zip',assembly)
    bundle = dict(schema_version=1, release=identifier, tooling_commit=commit, rollback_release=rollback,
        manifest=manifest, digest=digest, baseline=baseline, parent=aws.pointer_etag, target=target, route=route, reason=reason,
        bindings_sha256=sha256(canonical(aws.settings)), access_sha256=access_fingerprint, assembly_version=version, assembly_sha256=sha256(assembly))
    if historical_release:
        bundle['historical_release'] = historical_release
    aws.private_diff(f'candidates/{identifier}/', baseline['templates'], target)
    candidate = aws.put(f'candidates/{identifier}/bundle.json',canonical(bundle))
    return bundle, candidate


def compatible_restoration(aws, runner, before):
    """Conservative proof after a partial failure, using actual current stable resources."""
    aws.drift()
    for kind in ('state','runtime'):
        actual = aws.stack(aws.settings[kind+'_stack'])
        old = before['templates'][kind]
        same = actual['template'] == old if kind == 'state' else code_neutral(actual['template']) == code_neutral(old)
        require(same, 'infrastructure_not_compatible_for_restoration')
        # A replaced task revision is expected; no data/network/role replacement is accepted.
        task_ids = {k for k,v in old['Resources'].items() if v['Type'] == 'AWS::ECS::TaskDefinition'}
        previous = before['stacks'][kind]['physical']
        require({k:v for k,v in actual['physical'].items() if k not in task_ids} ==
                {k:v for k,v in previous.items() if k not in task_ids}, 'replaced_infrastructure')
    runner.baseline = aws.baseline()
    require(comparable(runner.task_definition(runner.baseline)) == comparable(before['task']), 'restoration_task_incompatible')


def handoff(aws, runner, bundle, *, is_current):
    before = bundle['baseline']
    count, previous = before['service']['desiredCount'], before['service']['taskDefinition']
    require(not count or aws.settings['activation_approved'], 'active_release_not_approved')
    if bundle['route'] == 'application':
        return runner.deploy(bundle['digest'], activation_approved=aws.settings['activation_approved'],
            source_commit=bundle['tooling_commit'], is_current=is_current)
    require(is_current(), 'superseded_main')
    runner.record(previous_revision=previous, previous_count=count, image_digest=bundle['digest'], checkpoint='infrastructure_prepared')
    try:
        # Quiesce even a paused service; STOPPING containers may still exist.
        runner.quiesce()
        runner.record(checkpoint='state_applying')
        aws.update('state',bundle['target']['state'],bundle['release'])
        runner.record(checkpoint='state_applied_runtime_applying')
        aws.update('runtime',bundle['target']['runtime'],bundle['release'])
        runner.record(checkpoint='runtime_applied')
        runner.quiesce()
        runner.baseline = aws.baseline()
        # Use the exact CF-created revision after independently checking drift.
        # Avoid a second nested application recovery deadline during infrastructure recovery.
        aws.drift()
        task = runner.task_definition(runner.baseline)
        container = runner.validate_task(task)
        require(container['image'] == aws.settings['repository_uri']+'@'+bundle['digest'], 'wrong_new_baseline_image')
        runner.record(checkpoint='staging_reviewed_baseline',new_revision=runner.baseline)
        runner.install_stopped_revision(runner.baseline,bundle['digest'])
        if count:
            runner.record(checkpoint='starting_reviewed_baseline')
            runner.ecs.update_service(cluster=runner.cluster,service=runner.service,desiredCount=count)
            runner.await_revision(runner.baseline,bundle['digest'],count)
        runner.record(outcome='running' if count else 'staged',checkpoint='verified')
        return runner.manifest
    except BaseException:
        runner.deadline = runner.clock()+runner.timeout
        pause_verified = False
        try:
            runner.quiesce()
            pause_verified = True
            compatible_restoration(aws,runner,before)
            runner.record(checkpoint='restoring_compatible_application')
            runner.install_stopped_revision(previous,before['digest'])
            if count:
                runner.record(checkpoint='restarting_previous_application')
                pause_verified = False
                runner.ecs.update_service(cluster=runner.cluster,service=runner.service,desiredCount=count)
                runner.await_revision(previous,before['digest'],count)
            runner.record(outcome='failed_restored',checkpoint='restored_compatible_application')
        except BaseException:
            # Never claim STOPPED after a failed restoration/start acknowledgment.
            if not pause_verified:
                try:
                    runner.quiesce()
                    pause_verified = True
                except BaseException:
                    pass
            runner.record(outcome='failed_paused' if pause_verified else 'failed_pause_unverified',
                          checkpoint='manual_compatibility_review_required')
        raise


def verify_candidate_manifest(aws, bundle):
    manifest = bundle['manifest']
    historical = manifest.get('repository') != REPOSITORY
    verify_image_manifest(manifest, retained=historical)
    if historical:
        source = release_id(bundle.get('historical_release', ''))
        if bundle['rollback_release']:
            require(source == bundle['rollback_release'], 'wrong_retained_release')
        else:
            require(bundle['digest'] == bundle['baseline']['digest'], 'wrong_retained_digest')
        receipt = aws.retained(source)
        require(receipt['manifest'] == manifest and receipt['digest'] == bundle['digest'], 'wrong_retained_image')


def apply(aws, *, identifier, commit, candidate, route, directory, recovery=False):
    release_id(identifier)
    verify_github(commit)
    aws.verify_account('infrastructure' if recovery else route)
    access_fingerprint = aws.access_fingerprint()
    raw = aws.get(f'candidates/{identifier}/bundle.json',version=candidate)
    bundle = json.loads(raw)
    require(bundle['access_sha256'] == access_fingerprint, 'changed_effective_access')
    require(bundle['schema_version'] == 1 and bundle['release'] == identifier and (recovery or bundle['tooling_commit'] == commit)
            and bundle['bindings_sha256'] == sha256(canonical(aws.settings)), 'changed_plan_identity')
    require(route in {'application','infrastructure'} and bundle['route'] == route, 'wrong_apply_route')
    require(os.environ.get('DELIVERY_ENVIRONMENT') == ('production' if route == 'application' and not recovery else 'production-infrastructure'), 'wrong_apply_environment')
    assembly = aws.get(f'candidates/{identifier}/assembly.zip',version=bundle['assembly_version'])
    require(sha256(assembly) == bundle['assembly_sha256'], 'assembly_checksum_mismatch')
    with zipfile.ZipFile(io.BytesIO(assembly)) as archive:
        for kind in ('state','runtime'):
            require(json.loads(archive.read(f'finbot-prod-{kind}.template.json')) == bundle['target'][kind], 'assembly_template_mismatch')
    verify_candidate_manifest(aws, bundle)
    aws.image(bundle['digest'],bundle['manifest'])
    aws.drift()
    runner = aws.runner(directory/'checkpoint.json')
    observed = aws.snapshot(runner)
    before = bundle['baseline']
    mode, receipt = aws.resume(bundle, candidate, observed, recovery=recovery)
    if mode == 'current':
        bundle['result'] = 'verified_running' if observed['service']['desiredCount'] else 'verified_paused'
        return bundle
    actual_route, reason = classify(before['templates'],bundle['target'],
        access_verified=aws.proof(),digest_changed=bundle['digest'] != before['digest'],task_policy_ids=aws.settings['task_policy_ids'])
    require((actual_route,reason) == (route,bundle['reason']), 'changed_classification')
    verify_target(bundle['target'], before, bundle['digest'], aws.settings)
    def current():
        verify_github(commit)
        return True
    if mode == 'deploy':
        aws.start(bundle, candidate)
        PRIVATE_CONTEXT['mutation_started'] = True
        handoff(aws,runner,bundle,is_current=current)
        aws.drift()
        after = aws.snapshot(runner)
    else:
        after = observed
        for kind, stack in after['stacks'].items():
            old = before['stacks'][kind]
            require(stack['id'] == old['id'] and stack['role'] in
                    (old['role'], aws.settings['infrastructure_executor_arn']), 'unexpected_stack_identity')
        if route == 'application':
            require(after['templates'] == before['templates'], 'unexpected_infrastructure')

    require(after['digest'] == bundle['digest'] and after['service']['desiredCount'] == before['service']['desiredCount'], 'wrong_final_runtime')
    if route == 'application' or bundle['rollback_release']:
        require(comparable(after['task']) == comparable(before['task']), 'operational_settings_changed')
    else:
        require(after['templates'] == bundle['target'], 'wrong_final_infrastructure')
    prefix = f'releases/{identifier}/'
    aws.immutable(prefix+'assembly.zip',assembly)
    aws.immutable(prefix+'bundle.json',raw)
    # Completion receipt is last; partial evidence is never a rollback candidate.
    aws.finish(dict(schema_version=1, release=identifier,result='verified',tooling_commit=bundle['tooling_commit'],
        manifest=bundle['manifest'],digest=after['digest'],configuration_sha256=sha256(canonical(comparable(after['baseline_task']))),
        after_signature=sha256(canonical(after)),rollback_release=bundle['rollback_release']), after)
    bundle['result'] = 'verified_running' if after['service']['desiredCount'] else 'verified_paused'
    return bundle


def seed(aws, *, evidence):
    """Installer-only baseline adoption; an attestation is not fabricated CI provenance."""
    aws.verify_account()
    aws.access_fingerprint()
    aws.drift()
    with tempfile.TemporaryDirectory() as temporary:
        runner = aws.runner(Path(temporary)/'checkpoint.json')
        state = aws.snapshot(runner)
    identifier = aws.settings['seed_release']
    require(evidence['release'] == identifier and evidence['snapshot_sha256'] == sha256(canonical(state))
            and evidence['digest'] == state['digest'] and evidence['source_comparison_verified'] is True
            and evidence['checkpoint_compatibility_verified'] is True, 'unverified_seed_attestation')
    require(re.fullmatch(r'[0-9a-f]{64}',evidence['private_comparison_sha256']) and
            evidence['private_comparison_sha256'] == evidence['manifest'].get('source_comparison_sha256'), 'missing_seed_comparison_evidence')
    require(re.fullmatch(r'[0-9a-f]{40}',evidence['tooling_commit']) and
            subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip() == evidence['tooling_commit'], 'wrong_seed_tooling')
    verify_image_manifest(evidence['manifest'])
    require(evidence['manifest'].get('artifact_origin') == 'verified-deployed-seed', 'wrong_seed_origin')
    aws.image(state['digest'],evidence['manifest'])
    aws.immutable(f'releases/{identifier}/seed-evidence.json',canonical(evidence))
    receipt = dict(schema_version=1,release=identifier,result='verified',tooling_commit=evidence['tooling_commit'],manifest=evidence['manifest'],
        digest=state['digest'],configuration_sha256=sha256(canonical(comparable(state['baseline_task']))),after_signature=sha256(canonical(state)),rollback_release=None)
    aws.finish(receipt, state, seed=True)


def entry(argv=None):
    PRIVATE_CONTEXT.clear()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation',choices=['publish','prepare','apply','seed','recover'])
    parser.add_argument('--artifact',type=Path)
    parser.add_argument('--evidence',type=Path)
    args = parser.parse_args(argv)
    captured = io.StringIO()
    aws = None
    outcome = None
    public_error = 'release_failed'
    diagnostic = str(uuid.uuid4())
    try:
        with redirect_stdout(captured), redirect_stderr(captured), release_signals(), tempfile.TemporaryDirectory(prefix='filings-release-') as temporary:
            os.umask(0o077)
            settings = json.loads(os.environ.pop('FILINGS_BINDINGS_JSON'))
            aws = AWS(settings)
            commit = os.environ.get('GITHUB_SHA','')
            directory = Path(temporary)
            if args.operation != 'seed':
                require(subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip() == commit, 'wrong_checkout')
                require(not subprocess.check_output(['git','status','--porcelain','--untracked-files=normal'],cwd=ROOT,text=True).strip(), 'dirty_checkout')
            identifier = commit+'-'+os.environ.get('GITHUB_RUN_ID','')+'-'+os.environ.get('GITHUB_RUN_ATTEMPT','')
            if args.operation == 'publish':
                digest = publish(aws,args.artifact,commit,os.environ['CI_RUN_ID'],os.environ['CI_RUN_ATTEMPT'])
                outcome = {'result':'image_published', 'digest':digest}
                with open(os.environ['GITHUB_OUTPUT'],'a') as output:
                    output.write('digest='+digest+'\n')
            elif args.operation == 'prepare' and os.environ.get('RECOVER_RELEASE'):
                verify_github(commit)
                aws.verify_account('plan')
                aws.drift()
                identifier = release_id(os.environ['RECOVER_RELEASE'])
                state = aws.snapshot(aws.runner(directory/'checkpoint.json'))
                version, approved, changes = aws.preview_repair(identifier, state)
                expected = approved['baseline']['templates'] if approved['route'] == 'application' else approved['target']
                require(state['digest'] == approved['digest'] and state['templates'] == expected and
                        state['service']['desiredCount'] == approved['baseline']['service']['desiredCount'], 'wrong_recovery_target')
                with open(os.environ['GITHUB_OUTPUT'],'a') as output:
                    output.write(f"plan_id={identifier}\nroute=infrastructure\nenvironment=production-infrastructure\ncandidate={version}\n")
                outcome = {'result':'repair_preview','release':identifier,'differences':changes}
            elif args.operation == 'prepare':
                rollback = os.environ.get('ROLLBACK_RELEASE') or None
                manifest = None if rollback else json.loads((args.artifact/'image-manifest.json').read_text())
                bundle, version = prepare(aws,identifier=identifier,commit=commit,directory=directory,manifest=manifest,
                    published_digest=os.environ.get('PUBLISHED_DIGEST'),rollback=rollback)
                outcome = safe_summary(bundle)
                with open(os.environ['GITHUB_OUTPUT'],'a') as output:
                    environment = 'production' if bundle['route'] == 'application' else 'production-infrastructure'
                    output.write(f"plan_id={identifier}\nroute={bundle['route']}\nenvironment={environment}\ncandidate={version}\n")
            elif args.operation == 'recover':
                verify_github(commit)
                aws.verify_account('infrastructure')
                identifier = release_id(os.environ['PLAN_ID'])
                version, approved = aws.recovery_candidate(identifier)
                require(version == os.environ['CANDIDATE_VERSION'], 'changed_recovery_plan')
                outcome = safe_summary(apply(aws,identifier=identifier,commit=commit,candidate=version,
                    route=approved['route'],directory=directory,recovery=True))
            elif args.operation == 'apply':
                identifier = release_id(os.environ['PLAN_ID'])
                outcome = safe_summary(apply(aws,identifier=identifier,commit=commit,candidate=os.environ['CANDIDATE_VERSION'],
                    route=os.environ['EXPECTED_ROUTE'],directory=directory))
            else:
                seed(aws,evidence=json.loads(args.evidence.read_text()))
                outcome = {'result':'baseline_seed_verified'}
    except BaseException as error:
        if isinstance(error,Blocked):
            public_error = str(error)
        traceback.print_exc(file=captured)
        if PRIVATE_CONTEXT.get('prepared_target'):
            captured.write('\nPrepared target (private diagnostic only):\n')
            captured.write(canonical(PRIVATE_CONTEXT['prepared_target']).decode())
        # Checkpoint remains private on every failure, including cancellation.
        if getattr(aws,'last_checkpoint',None):
            captured.write(json.dumps(aws.last_checkpoint))
    if outcome is not None:
        rendered = json.dumps(outcome,sort_keys=True)
        print(rendered)
        if os.environ.get('GITHUB_STEP_SUMMARY'):
            with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as summary:
                titles = {'application':'Application release','infrastructure':'Infrastructure review','noop':'No deployment needed'}
                route = outcome.get('route')
                if outcome['result'] == 'repair_preview':
                    summary.write(f"Repair archive for `{outcome['release']}`. Differences from previous release include "
                                  f"{outcome['differences']}. Approval repairs evidence only. No worker restart.\n")
                elif args.operation == 'recover':
                    summary.write('Release verified and evidence repaired without restarting the worker.\n')
                elif route in titles:
                    reasons = {'tested_image_only':'The tested image changes; production settings stay the same.',
                        'no_runtime_change':'There is no intended production change.',
                        'automatic_access_not_proven':'Automatic deployment permissions still need verification.',
                        'reviewed_configuration':'Supported infrastructure or operational configuration changed.'}
                    summary.write('### Filings delivery: '+titles[route]+'\n\n')
                    summary.write('Commit: `'+outcome['commit']+'`  \nRelease: `'+outcome['release']+'`\n\n')
                    if route == 'infrastructure':
                        summary.write('The worker stops for this update. Its prior running or paused state is restored after verification. '
                                      'If recovery cannot prove compatibility, check the service before restarting.\n\n')
                        for item in outcome['changes']:
                            summary.write(f"- {item['stack']} / {item['type']} / {item['action']}\n")
                        summary.write('Review possible replacements in the private candidate changes.diff before approval.\n\n')
                    summary.write(reasons.get(outcome['reason'],'Review the production change.')+'\n\n')
                    summary.write({'prepared':'Plan prepared; the selected GitHub environment controls approval.',
                        'verified_running':'Verified the exact image and one healthy running worker.',
                        'verified_paused':'Verified the exact image with the service remaining paused.'}.get(outcome['result'],'Completed.')+'\n')
                else:
                    summary.write('### Filings delivery\n\nImage or baseline evidence verified.\n')
        return 0
    raw = captured.getvalue().encode()
    fallback = Path(os.environ.get('RUNNER_TEMP',tempfile.gettempdir()))/('filings-diagnostic-'+diagnostic+'.txt')
    write_private(fallback,raw)
    if aws is not None:
        try:
            aws.put('diagnostics/'+diagnostic+'.txt',raw)
        except BaseException:
            pass
    # SDK exception strings and raw subprocess output are never printed publicly.
    print(json.dumps({'result':'blocked_or_failed','reason':public_error,'diagnostic':diagnostic,
                      'mutation_started':bool(PRIVATE_CONTEXT.get('mutation_started')),
                      'recovery':getattr(aws,'last_checkpoint',{}).get('outcome','not_started')}))
    return 1


if __name__ == '__main__':
    raise SystemExit(entry())
