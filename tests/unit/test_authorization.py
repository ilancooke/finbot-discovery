"""Pinned evidence validates real qualification separately from the new trust policy."""
import pytest

from scripts.authorization import PROOF_CHECKS, QUALIFICATION_CHECKS
from scripts.delivery_core import Blocked
from tests.support.authorization import config, authorization, COMMIT


def test_new_policy_reuses_actual_evidence_without_reasserting_independent_review(authorization):
    aws, proof, _, q, _, _ = authorization
    assert aws.proof() is True
    assert "independent_workflow_protection" not in proof["checks"]
    assert q["checks"]["independent_workflow_protection"] is False
    aws.settings["automatic_application_enabled"] = False
    aws.get = lambda *a, **kw: pytest.fail("disabled mode must not read authorization")
    assert aws.proof() is False


@pytest.mark.parametrize("field,value", [("schema_version", 1), ("schema_version", True), ("schema_version", None),
    ("deployment_policy", "independent-app"), ("runtime_stack", "other"), ("account", "999999999999"),
    ("access_sha256", "e" * 64),
    ("qualification_release", COMMIT+"-999-1"), ("source_commit", "c" * 40)])
def test_old_unknown_or_wrong_identity_proof_is_rejected(authorization, field, value):
    aws, proof, _, _, _, publish = authorization
    proof[field] = value
    publish()
    with pytest.raises(Blocked): aws.proof()


@pytest.mark.parametrize("check", PROOF_CHECKS + ("independent_workflow_protection",))
def test_false_missing_or_fabricated_independence_checks_cannot_authorize(authorization, check):
    aws, proof, _, _, _, publish = authorization
    proof["checks"][check] = check == "independent_workflow_protection"
    publish()
    with pytest.raises(Blocked, match="unverified_permissions"): aws.proof()
    proof["checks"].pop(check)
    publish()
    if check != "independent_workflow_protection":
        with pytest.raises(Blocked, match="unverified_permissions"): aws.proof()


@pytest.mark.parametrize("field,value", [("version_id", "null"), ("version_id", ""), ("version_id", None),
    ("key", "releases/fake.json"), ("key", "authorization/../fake"), ("sha256", "0" * 64)])
def test_all_references_are_versioned_private_and_hash_checked(authorization, field, value):
    aws, _, _, _, _, _ = authorization
    aws.settings["permissions_proof"][field] = value
    with pytest.raises(Blocked): aws.proof()


@pytest.mark.parametrize("which", ["qualification", "policy", "proof", "previous"])
def test_tampered_evidence_bytes_block(authorization, which):
    aws, proof, policy, _, objects, _ = authorization
    ref = (aws.settings["permissions_proof"] if which == "proof" else
           policy["previous_authorization"] if which == "previous" else proof[which + "_evidence"])
    objects[(ref["key"], ref["version_id"])] += b" "
    with pytest.raises(Blocked, match="wrong_evidence_checksum"): aws.proof()


@pytest.mark.parametrize("check", QUALIFICATION_CHECKS)
def test_actual_denials_provider_success_and_cas_cannot_be_substituted_by_admin_booleans(authorization, check):
    aws, _, _, q, _, publish = authorization
    q["checks"][check] = False
    publish()
    with pytest.raises(Blocked, match="unverified_qualification"): aws.proof()


@pytest.mark.parametrize("fault", ["app", "bypass", "reviewer", "production_reviewer", "branch", "oidc", "provider", "identity", "qref", "revision", "timestamp"])
def test_policy_evidence_must_describe_new_gates_and_same_access(authorization, fault):
    aws, _, policy, _, _, publish = authorization
    if fault == "app": policy["environments"]["production"]["custom_app_ids"] = [6420387]
    if fault == "bypass": policy["environments"]["production"]["can_admins_bypass"] = True
    if fault == "reviewer": policy["environments"]["production-infrastructure"]["reviewers"].append(dict(type="User", id=1))
    if fault == "production_reviewer": policy["environments"]["production"]["reviewers"] = [dict(type="User", id=8453151)]
    if fault == "branch": policy["environments"]["production"]["branches"] = [dict(type="branch", name="*")]
    if fault == "oidc": policy["oidc"]["use_immutable_subject"] = False
    if fault == "provider": policy["provider_path"]["assessment"] = "changed"
    if fault == "identity": policy["runtime_stack"] = "other"
    if fault == "qref": policy["qualification_release"] = COMMIT+"-200-1"
    if fault == "revision": policy["tooling_commit"] = "main"
    if fault == "timestamp": policy["observed_at"] = "2026-12-28"
    publish()
    with pytest.raises(Blocked): aws.proof()


def test_fresh_access_is_compared_on_each_new_job(authorization):
    aws, _, _, _, _, _ = authorization
    aws.access_fingerprint = lambda: "changed"
    with pytest.raises(Blocked, match="changed_effective_access"): aws.proof()


def test_other_repository_name_cannot_authorize_delivery(authorization):
    from scripts.delivery_core import DISCOVERY, FILINGS, REPOSITORY, subject_for
    aws, _, policy, _, _, publish = authorization
    other = DISCOVERY if REPOSITORY == FILINGS else FILINGS
    policy["oidc"]["sub_claim_prefix"] = subject_for(other)
    publish()
    with pytest.raises(Blocked, match="unsafe_oidc"):
        aws.proof()
