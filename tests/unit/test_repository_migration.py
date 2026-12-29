"""Exercise the operator path against an in-memory versioned journal and GitHub."""
from copy import deepcopy
from io import BytesIO
import json
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from scripts import repository_migration as m, transition_policy as admin, delivery_aws
from scripts.authorization import ENVIRONMENTS, QUALIFICATION_CHECKS, POLICY
from scripts.check_repository_rename import ROLES, AUD, SUB
from scripts.delivery_core import FILINGS, DISCOVERY, Blocked, canonical, subject_for
from tests.support.authorization import authorization, config, COMMIT
from tests.unit.test_policy_transition import github_api

OLD = COMMIT + "-10-1"
NEW = COMMIT + "-222-1"


def template(kind, repo):
    resources = {}
    for logical, env in ROLES[kind].items():
        claims = {AUD: "sts.amazonaws.com", SUB: subject_for(repo) + ":environment:" + env}
        statement = dict(Effect="Allow", Action="sts:AssumeRoleWithWebIdentity",
                         Principal={"Federated": "provider"}, Condition={"StringEquals": claims})
        resources[logical] = dict(Type="AWS::IAM::Role", Properties={
            "AssumeRolePolicyDocument": {"Statement": [statement]}})
    return {"Resources": resources}


class Store:
    def __init__(self, objects):
        self.objects = objects
        self.etag = "original"
        self.race = False

    def get_object(self, Key, VersionId=None, **kwargs):
        versions = [v for k, v in self.objects if k == Key]
        version = VersionId or versions[-1]
        return dict(Body=BytesIO(self.objects[Key, version]), VersionId=version,
                    ServerSideEncryption="AES256", ETag=self.etag)

    def put_object(self, Key, Body, **kwargs):
        if Key == "current.json":
            if self.race or kwargs["IfMatch"] != self.etag:
                raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
            self.etag += "-next"
        elif any(k == Key for k, v in self.objects):
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        version = str(len(self.objects))
        self.objects[Key, version] = Body
        return {"VersionId": version}


@pytest.fixture
def rehearsal(authorization, monkeypatch):
    aws, proof, policy, q, objects, publish = authorization
    state = dict(templates={}, stacks={"runtime": dict(updated="0", status="UPDATE_COMPLETE")},
                 digest="image", service=dict(taskDefinition="first", desiredCount=1))
    stack = dict(updated="0", status="UPDATE_COMPLETE")
    docs = {}
    app = aws.settings["application_role_arn"].split("/")[-1]

    def switch(repo, *, partial=False):
        for module in (m, admin, delivery_aws):
            monkeypatch.setattr(module, "REPOSITORY", repo)
        for module in (admin, delivery_aws):
            monkeypatch.setattr(module, "SUBJECT", subject_for(repo))
        stack["template"] = template("access", repo)
        if not partial:
            state["templates"]["runtime"] = template("runtime", repo)
        for name, role in ((app, "production"), ("finbot-filings-delivery-plan", "production-plan"),
                           ("finbot-filings-delivery-infrastructure", "production-infrastructure")):
            if name == app and partial:
                continue
            claims = {AUD: "sts.amazonaws.com", SUB: subject_for(repo) + ":environment:" + role}
            docs[name] = {"trust": {"Statement": [{"Condition": {"StringEquals": claims}}]}}

    switch(FILINGS)
    old = json.loads(objects["authorization/previous.json", "version-1"])
    for row in (q, policy, proof, old, policy["provider_path"]):
        row["access_sha256"] = m.fingerprint(docs)
    policy["oidc"]["sub_claim_prefix"] = subject_for(FILINGS)
    objects["authorization/previous.json", "version-1"] = canonical(old)
    policy["previous_authorization"]["sha256"] = m.fingerprint(old)
    publish()
    aws.s3 = Store(objects)
    del aws.get, aws.access_fingerprint
    aws.verify_account = lambda: None
    aws.runner = lambda path: None
    aws.snapshot = lambda runner: deepcopy(state)
    aws.stack = lambda name: deepcopy(stack)
    aws.retained = lambda rid: json.loads(aws.get(f"releases/{rid}/receipt.json"))
    aws._access_documents = docs
    aws._read_access = lambda: m.fingerprint(docs)
    aws.pointer_etag = aws.s3.etag
    receipt = dict(release=OLD, result="verified", tooling_commit=COMMIT, manifest={"origin": "old"},
                   digest="image", configuration_sha256="config")
    aws.finish(receipt, state)
    monkeypatch.setattr(m, "source_changes", lambda *args: False)
    monkeypatch.setattr(admin, "verify_provider", lambda *args: None)

    def get(path):
        if path.startswith("actions/runs/222"):
            return dict(head_sha=COMMIT, head_branch="main", status="completed", conclusion="success",
                        path=".github/workflows/qualify-application.yml", event="workflow_dispatch",
                        updated_at="2026-12-29T03:00:00Z")
        return github_api(path)

    def qualify():
        prefix = f"releases/{NEW}/"
        aws.immutable(prefix+"qualification-intent.json", canonical(dict(baseline=state, commit=COMMIT)))
        state["service"]["taskDefinition"] = "second"
        aws.finish(dict(receipt, release=NEW), state)
        evidence = dict(schema_version=2, deployment_policy=POLICY, release=NEW, source_commit=COMMIT,
                        operation="same_verified_image_singleton_handoff", access_sha256=m.fingerprint(docs),
                        checks={k: True for k in QUALIFICATION_CHECKS})
        aws.immutable(prefix+"qualification.json", canonical(evidence))

    prior = deepcopy(objects)
    plan = m.prepare(aws, COMMIT, get)
    assert objects == prior
    bindings = {}
    switch(DISCOVERY)
    def run(phase, install=bindings.__setitem__):
        return m.apply(aws, plan, COMMIT, get, phase, install, lambda result: None)
    return SimpleNamespace(aws=aws, plan=plan, state=state, stack=stack, run=run, docs=docs,
                           qualify=qualify, switch=switch, objects=objects, get=get, bindings=bindings)


def test_rehearse_renew_and_compensate(rehearsal):
    r = rehearsal
    before = deepcopy(r.objects)
    m.verify(r.aws, r.plan, COMMIT, r.get, "baseline")
    assert r.objects == before
    result = r.run("baseline")
    assert result["installed"] == list(ENVIRONMENTS)
    assert not result["bindings"]["automatic_application_enabled"]
    assert r.aws.current()["parent"] == OLD
    with pytest.raises(Blocked, match="missing_fresh"):
        r.run("authorize")
    r.qualify()
    result = r.run("authorize")
    assert len(set(r.bindings.values())) == 1
    assert result["bindings"]["automatic_application_enabled"]
    assert r.run("authorize") == result
    old = r.aws.settings
    r.aws.settings = result["bindings"]
    assert r.aws.proof()
    r.aws.settings = old
    r.switch(FILINGS)
    r.state["stacks"]["runtime"]["updated"] = "later"
    restored = r.run("recover")
    assert restored["bindings"] == old
    assert r.aws.current()["parent"] == NEW
    assert r.aws.proof()
    assert r.run("recover") == restored
    assert all(r.objects[k] == v for k, v in before.items())


@pytest.mark.parametrize("fault", ["policy", "count", "template", "stack", "etag", "race", "image"])
def test_block_unexpected_change(rehearsal, fault):
    r = rehearsal
    if fault == "policy": r.docs["extra"] = {}
    if fault == "count": r.state["service"]["desiredCount"] = 0
    if fault == "template": r.stack["template"]["Outputs"] = {}
    if fault == "stack": r.stack["role"] = "different"
    if fault == "etag": r.aws.s3.etag = "different"
    if fault == "race": r.aws.s3.race = True
    if fault == "image": r.state["digest"] = "other"
    with pytest.raises((Blocked, ClientError)):
        r.run("baseline")
    assert r.aws.current()["release"] == OLD and not r.bindings
    if fault == "race":
        r.aws.s3.race = False
        assert r.run("baseline")["release"] == m.identifier(r.plan)


@pytest.mark.parametrize("phase", ["baseline", "authorize", "recover"])
def test_partial_secret_install_is_retryable(rehearsal, phase):
    r = rehearsal
    if phase != "baseline": r.run("baseline")
    if phase == "authorize": r.qualify()
    if phase == "recover": r.switch(FILINGS)
    def fail(env, raw):
        if env == "production": raise RuntimeError("interrupted")
        r.bindings[env] = raw
    with pytest.raises(RuntimeError):
        r.run(phase, fail)
    saved = deepcopy(r.objects)
    assert r.run(phase)["installed"] == list(ENVIRONMENTS)
    assert saved == r.objects


def test_partial_stack_update_cannot_record_receipt(rehearsal):
    r = rehearsal
    r.switch(FILINGS)
    r.switch(DISCOVERY, partial=True)
    with pytest.raises(Blocked):
        r.run("baseline")
    r.switch(FILINGS)
    assert r.run("recover")["release"] == OLD


def test_invalid_qualification_keeps_delivery_closed(rehearsal):
    r = rehearsal
    r.run("baseline")
    r.qualify()
    key = next(key for key in r.objects if key[0] == f"releases/{NEW}/qualification.json")
    value = json.loads(r.objects[key])
    value["checks"]["deny_iam"] = False
    r.objects[key] = canonical(value)
    with pytest.raises(Blocked, match="unverified_qualification"):
        r.run("authorize")
    assert all(not json.loads(raw)["automatic_application_enabled"] for raw in r.bindings.values())


def test_lost_freeze_before_first_write(rehearsal):
    r = rehearsal
    calls = 0
    def get(path):
        nonlocal calls
        if path == "git/ref/heads/main":
            calls += 1
        if calls > 1 and path.startswith("actions/variables/"):
            return {"value": "true"}
        return r.get(path)
    before = deepcopy(r.objects)
    with pytest.raises(Blocked, match="delivery_must_be_closed"):
        m.apply(r.aws, r.plan, COMMIT, get, "baseline", pytest.fail, pytest.fail)
    assert before == r.objects


def test_restore_after_both_stacks_but_before_receipt(rehearsal):
    r = rehearsal
    r.switch(FILINGS)
    r.state["stacks"]["runtime"]["updated"] = "restored"
    restored = r.run("recover")
    assert restored["release"] == m.identifier(r.plan, True)
    assert r.aws.current()["parent"] == OLD


def test_unrelated_dispatch_cannot_renew(rehearsal):
    r = rehearsal
    r.run("baseline")
    r.qualify()
    def get(path):
        row = r.get(path)
        if "/attempts/" in path:
            row["path"] = ".github/workflows/ci.yml"
        return row
    with pytest.raises(Blocked, match="unverified_qualification_run"):
        m.verify(r.aws, r.plan, COMMIT, get, "authorize")
