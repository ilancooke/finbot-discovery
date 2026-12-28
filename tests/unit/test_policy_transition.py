"""One-time administrator tooling is fail-closed and never controls the runtime."""
from copy import deepcopy
from io import BytesIO
import json
from types import SimpleNamespace

from botocore.exceptions import ClientError
import pytest

from scripts import transition_policy as transition
from scripts.authorization import ENVIRONMENTS, PROOF_CHECKS
from scripts.delivery_core import canonical, sha256
from scripts.delivery_core import Blocked
from tests.support.authorization import authorization, config, COMMIT


def github_api(path):
    if path == "git/ref/heads/main": return {"object": {"sha": COMMIT}}
    if path.startswith("actions/variables/"): return {"value": "false"}
    if path.startswith("actions/runs?status="): return {"total_count": 0}
    if path.startswith("actions/runs?head_sha="):
        return {"total_count": 1, "workflow_runs": [dict(id=100, path=".github/workflows/ci.yml", status="completed", conclusion="success")]}
    if path.startswith("actions/runs/100/jobs"):
        return {"total_count": 2, "jobs": [dict(name="validate", conclusion="success"), dict(name="delivery", conclusion="skipped")]}
    if path == "actions/oidc/customization/sub":
        return dict(use_default=True, use_immutable_subject=True, sub_claim_prefix=transition.SUBJECT)
    name = path.split("/")[1]
    if path.endswith("/deployment_protection_rules"): return {"custom_deployment_protection_rules": []}
    if "/deployment-branch-policies" in path:
        return {"total_count": 1, "branch_policies": [dict(name="main", type="branch")]}
    return dict(can_admins_bypass=False, deployment_branch_policy=dict(protected_branches=False, custom_branch_policies=True),
        protection_rules=[dict(type="branch_policy")] +
            ([dict(type="required_reviewers", reviewers=[dict(type="User", reviewer=dict(id=8453151))])]
             if name == "production-infrastructure" else []))


@pytest.mark.parametrize("fault", ["flag", "jobs", "main", "ci", "app", "reviewer", "oidc"])
def test_transition_preconditions_block_before_aws_or_secret_writes(fault):
    def broken(path):
        value = github_api(path)
        if fault == "flag" and path.startswith("actions/variables/"): value["value"] = "true"
        if fault == "jobs" and path.startswith("actions/runs?status="): value["total_count"] = 1
        if fault == "main" and path == "git/ref/heads/main": value["object"]["sha"] = "b" * 40
        if fault == "ci" and path.startswith("actions/runs?head_sha="): value["workflow_runs"][0]["conclusion"] = "failure"
        if fault == "app" and path.endswith("/deployment_protection_rules"):
            value["custom_deployment_protection_rules"] = [dict(app=dict(id=6420387), enabled=True)]
        if fault == "reviewer" and path == "environments/production-infrastructure": value["protection_rules"] = []
        if fault == "oidc" and path == "actions/oidc/customization/sub": value["use_immutable_subject"] = False
        return value
    with pytest.raises(Blocked): transition.inspect_github(COMMIT, broken)


@pytest.fixture
def administrator(authorization, monkeypatch):
    aws, proof, policy, q, objects, _ = authorization
    qref = proof["qualification_evidence"]
    previous = {k: proof[k] for k in ("account", "runtime_stack", "access_sha256", "qualification_release", "source_commit")}
    previous.update(checks={**proof["checks"], "independent_workflow_protection": True}, evidence_key=qref["key"])
    oldref = dict(key="authorization/legacy.json", version_id="legacy", sha256=sha256(canonical(previous)))
    objects[(oldref["key"], oldref["version_id"])] = canonical(previous)
    aws.settings["permissions_proof"] = oldref
    state = {"templates": {}, "healthy": True}
    aws.verify_account = lambda: None
    aws.drift = lambda: None
    aws.snapshot = lambda runner: deepcopy(state)
    aws.runner = lambda path: object()
    aws.retained = lambda identifier: None
    aws.pointer_etag = "pointer-etag"
    aws.baseline_receipt = lambda observed: dict(release=COMMIT+"-100-1", manifest={})
    original_read = aws.get
    def read(key, version=None):
        if key == "releases/" + COMMIT + "-100-1/bundle.json": return canonical(dict(bindings_sha256=sha256(canonical(aws.settings))))
        return original_read(key, version)
    aws.get = read
    def s3_get(Bucket, Key):
        pairs = [(v, raw) for (key, v), raw in objects.items() if key == Key]
        version, raw = pairs[-1]
        return dict(Body=BytesIO(raw), VersionId=version, ServerSideEncryption="AES256")
    aws.s3 = SimpleNamespace(get_object=s3_get)
    writes = []
    def put(key, content):
        if any(k == key for k,v in objects):
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        objects[(key, "installed-version")] = content
        writes.append(key)
        return "installed-version"
    aws.put = put
    monkeypatch.setattr(transition, "verify_provider", lambda *args: None)
    return aws, state, writes, objects


def test_prepare_is_read_only_and_install_is_resumable_without_runtime_or_flag_writes(administrator):
    aws, _, writes, _ = administrator
    plan = transition.prepare(aws, COMMIT, get=github_api)
    assert not writes and plan["policy"]["qualification_release"] == COMMIT+"-100-1"
    checkpoints, secrets = [], []
    def fail_after_one(environment, content):
        if environment == "production": raise RuntimeError("simulated private failure")
        secrets.append((environment, content))
    with pytest.raises(RuntimeError):
        transition.install(aws, plan, get=github_api, set_binding=fail_after_one, checkpoint=lambda r: checkpoints.append(deepcopy(r)))
    assert checkpoints[-1]["installed_environments"] == ["production-plan"]
    assert all(k.startswith("authorization/") for k in writes) and len(writes) == 2
    result = transition.install(aws, plan, get=github_api, set_binding=lambda env, raw: secrets.append((env, raw)), checkpoint=lambda r: None)
    assert result["installed_environments"] == list(ENVIRONMENTS) and result["delivery_enabled"] is False
    assert len(writes) == 2  # Existing immutable bytes are verified, not overwritten.
    assert len({raw for env, raw in secrets}) == 1
    old = deepcopy(aws.settings)
    aws.settings = result["bindings"]
    assert aws.proof() is True
    assert {k:v for k,v in aws.settings.items() if k != "permissions_proof"} == {k:v for k,v in old.items() if k != "permissions_proof"}


@pytest.mark.parametrize("fault", ["state", "access", "gates", "provider", "conflict"])
def test_install_rechecks_live_state_and_never_updates_bindings_on_failure(administrator, fault, monkeypatch):
    aws, state, writes, objects = administrator
    plan = transition.prepare(aws, COMMIT, get=github_api)
    if fault == "state": state["healthy"] = False
    if fault == "access": aws.access_fingerprint = lambda: "changed"
    if fault == "gates": plan["policy"]["oidc"]["use_default"] = False
    if fault == "provider": monkeypatch.setattr(transition, "verify_provider", lambda *args: (_ for _ in ()).throw(Blocked("provider_path_requires_qualification")))
    if fault == "conflict": objects[(plan["prefix"] + "-policy.json", "conflict")] = b"different immutable object"
    with pytest.raises(Blocked):
        transition.install(aws, plan, get=github_api, set_binding=lambda *args: pytest.fail("must not write bindings"), checkpoint=lambda r: None)
    assert not writes


def test_provider_implementation_change_requires_real_requalification(monkeypatch, tmp_path):
    root = tmp_path
    (root / "scripts").mkdir()
    source = 'class AWS:\n    def update(self):\n        return "direct-scoped-provider"\n'
    (root / "scripts/delivery_aws.py").write_text(source.replace("direct-scoped-provider", "other-path"))
    monkeypatch.setattr(transition, "ROOT", root)
    monkeypatch.setattr(transition.subprocess, "check_output", lambda *args, **kwargs: source.encode())
    with pytest.raises(Blocked, match="provider_path_requires_qualification"): transition.provider_unchanged(COMMIT)


@pytest.mark.parametrize('flag', transition.FLAGS)
def test_both_filings_delivery_flags_must_be_closed(flag):
    def get(path):
        value = github_api(path)
        if path == 'actions/variables/'+flag: value['value'] = 'true'
        return value
    with pytest.raises(Blocked, match='delivery_must_be_closed'):
        transition.inspect_github(COMMIT, get)


@pytest.mark.parametrize('fault', [None, 'catalogue', 'permissions', 'migration', 'jobs', 'executor', 'bootstrap'])
def test_original_provider_catalogue_and_migration_are_actually_rechecked(fault, monkeypatch):
    from scripts.authorization import ROOT
    catalogue = json.loads((ROOT/'infra/delivery/provider-reads.json').read_text())['resources']
    evidence = dict(provider_catalogue_sha256=sha256((ROOT/'infra/delivery/provider-reads.json').read_bytes()),
        migration_run='99', migration_jobs=[dict(id=i, conclusion='success') for i in range(3)])
    if fault == 'catalogue': evidence['provider_catalogue_sha256'] = '0'*64
    observed = []
    def describe_type(Type, TypeName):
        observed.append(TypeName)
        expected = catalogue[TypeName]
        if isinstance(expected, dict):
            raise ClientError({'Error': {'Code': expected['error_type']}}, 'DescribeType')
        permissions = expected + (['iam:Unreviewed'] if fault == 'permissions' and TypeName == 'AWS::IAM::Role' else [])
        return dict(Schema=json.dumps(dict(handlers=dict(read=dict(permissions=permissions)))))
    def get(path):
        if path.endswith('/jobs?per_page=100'):
            return dict(total_count=3, jobs=[dict(id=i, conclusion='failure' if fault == 'jobs' else 'success') for i in range(3)])
        return dict(head_sha='b'*40 if fault == 'migration' else COMMIT, conclusion='success', status='completed',
            head_branch='main', path='.github/workflows/infra.yml')
    role = 'scoped-executor'
    state = dict(stacks={k:dict(role='other' if fault == 'executor' else role,
        parameters=[dict(ParameterKey='BootstrapVersion')] if fault == 'bootstrap' else []) for k in ('state','runtime')})
    aws = SimpleNamespace(settings=dict(infrastructure_executor_arn=role), cf=SimpleNamespace(describe_type=describe_type))
    monkeypatch.setattr(transition, 'provider_unchanged', lambda commit: None)
    monkeypatch.setattr(transition, 'snapshot', lambda aws: state)
    if fault:
        with pytest.raises(Blocked): transition.verify_provider(aws, evidence, dict(source_commit=COMMIT), get)
    else:
        transition.verify_provider(aws, evidence, dict(source_commit=COMMIT), get)
        assert set(observed) == {k for k in catalogue if not k.startswith('Custom::')}
