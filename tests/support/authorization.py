import json
from pathlib import Path
import pytest
from scripts.authorization import POLICY, PROOF_CHECKS, QUALIFICATION_CHECKS
from scripts.delivery_core import canonical, sha256
from scripts.delivery_aws import AWS

ROOT = Path(__file__).resolve().parents[2]
COMMIT = "a" * 40

@pytest.fixture
def config():
    from scripts.prepare_delivery_setup import EXTRA
    value = json.loads((ROOT / "infra/delivery/setup.example.json").read_text())
    return {k:v for k,v in value.items() if k not in EXTRA}

@pytest.fixture
def authorization(config):
    objects = {}
    def store(key, value):
        ref = dict(key="authorization/" + key + ".json", version_id="version-1", sha256=sha256(canonical(value)))
        objects[(ref["key"], ref["version_id"])] = canonical(value)
        return ref
    q = dict(access_sha256="f" * 64, source_commit=COMMIT, release=COMMIT+"-100-1",
        checks={k: True for k in QUALIFICATION_CHECKS})
    # Original actual qualification did not claim the separate installer checks.
    q["checks"].update(github_gates_verified=False, independent_workflow_protection=False, exact_provider_path_verified=False)
    evidence = dict(qualification=q, provider_catalogue_sha256=sha256((ROOT / "infra/delivery/provider-reads.json").read_bytes()),
        migration_run="99", migration_jobs=[dict(id=i, conclusion="success") for i in range(3)])
    qref = store("qualification", evidence)
    previous = dict(account=config["account"], runtime_stack=config["runtime_stack"],
        access_sha256=q["access_sha256"], source_commit=COMMIT, qualification_release=q["release"],
        checks={**{k: True for k in PROOF_CHECKS}, "independent_workflow_protection": True})
    policy = dict(schema_version=1, deployment_policy=POLICY, account=config["account"], runtime_stack=config["runtime_stack"], access_sha256=q["access_sha256"],
        qualification_release=q["release"], source_commit=COMMIT, qualification_evidence=qref,
        previous_authorization=store("previous", previous),
        tooling_commit="b" * 40, observed_at="2026-12-28T00:00:00+00:00",
        provider_path=dict(assessment="unchanged", qualification_release=q["release"], access_sha256=q["access_sha256"]),
        environments={n: dict(can_admins_bypass=False,
            deployment_branch_policy=dict(protected_branches=False, custom_branch_policies=True),
            branches=[dict(name="main", type="branch")], custom_app_ids=[],
            reviewers=[dict(type="User", id=8453151)] if n == "production-infrastructure" else [])
            for n in ("production-plan", "production", "production-infrastructure")},
        oidc=dict(use_immutable_subject=True, sub_claim_prefix="repo:ilancooke@8453151/finbot-filings@1341430877"))
    proof = {k: policy[k] for k in ("account", "runtime_stack", "access_sha256", "qualification_release", "source_commit")}
    proof.update(schema_version=2, deployment_policy=POLICY, qualification_evidence=qref,
        policy_evidence=store("policy", policy), checks={k: True for k in PROOF_CHECKS})
    aws = AWS(config)
    aws.settings["automatic_application_enabled"] = True
    aws.get = lambda key, version: objects[(key, version)]
    aws.access_fingerprint = lambda: "f" * 64
    def publish():
        proof["qualification_evidence"] = policy["qualification_evidence"] = store("qualification", evidence)
        proof["policy_evidence"] = store("policy", policy)
        aws.settings["permissions_proof"] = store("proof", proof)
    publish()
    return aws, proof, policy, q, objects, publish

