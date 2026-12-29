"""Versioned administrator evidence. No clients, credentials or cloud writes."""
from datetime import datetime
import json
import re
from pathlib import Path
from scripts.delivery_core import DISCOVERY, FILINGS, subject_for, sha256, require, release_id

POLICY = "owner-reviewed-main-v1"
PROOF_CHECKS = ("pointer_scope_verified", "application_success", "deny_cloudformation", "deny_iam", "deny_other_service",
                "deny_other_task_roles", "deny_bootstrap", "deny_access_stack", "exact_provider_path_verified",
                "baseline_seed_verified", "github_gates_verified", "singleton_restoration_verified")
# Filings' provider path and GitHub gates were separately evidenced by the installer.
QUALIFICATION_CHECKS = tuple(k for k in PROOF_CHECKS if k not in {"github_gates_verified", "exact_provider_path_verified"})
ROOT = Path(__file__).resolve().parents[1]
ENVIRONMENTS = ("production-plan", "production", "production-infrastructure")


def reference(value):
    require(isinstance(value, dict) and set(value) == {"key", "version_id", "sha256"}, "invalid_evidence_reference")
    require(isinstance(value["key"], str) and re.fullmatch(r"authorization/[A-Za-z0-9_./-]+", value["key"])
            and ".." not in value["key"].split("/") and isinstance(value["version_id"], str)
            and value["version_id"] not in ("", "null") and isinstance(value["sha256"], str)
            and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]), "invalid_evidence_reference")
    return value


def read_evidence(read, ref):
    reference(ref)
    raw = read(ref["key"], version=ref["version_id"])
    require(sha256(raw) == ref["sha256"], "wrong_evidence_checksum")
    value = json.loads(raw)
    require(isinstance(value, dict), "invalid_evidence")
    return value


def identity(value, settings):
    require(all(value.get(k) == settings[k] for k in ("account", "runtime_stack")),
            "wrong_permissions_proof")


def github_gates(environments, oidc, repository, subject_prefix):
    require(set(environments) == set(ENVIRONMENTS), "unsafe_environment")
    for name, row in environments.items():
        require(row["can_admins_bypass"] is False and row["deployment_branch_policy"] ==
                {"protected_branches": False, "custom_branch_policies": True}
                and row["branches"] == [{"name": "main", "type": "branch"}], "unsafe_environment")
        require(row["reviewers"] == ([{"type": "User", "id": 8453151}] if name == "production-infrastructure" else []),
                "unsafe_environment_reviewers")
        require(row["custom_app_ids"] == [], "legacy_app_rule_present")
    match = re.fullmatch(r"repo:([^/@:]+)@8453151/([^/@:]+)@[0-9]+", subject_prefix)
    require(match is not None and repository == match[1] + "/" + match[2]
            and oidc.get("use_immutable_subject") is True and oidc.get("sub_claim_prefix") == subject_prefix, "unsafe_oidc")


def validate_proof(value, settings, read, access, *, repository, subject_prefix):
    require(type(value.get("schema_version")) is int and value["schema_version"] in (2, 3)
            and value.get("deployment_policy") == POLICY, "unsupported_authorization_policy")
    identity(value, settings)
    checks = value.get("checks", {})
    require(set(checks) == set(PROOF_CHECKS) and all(checks[k] is True for k in PROOF_CHECKS), "unverified_permissions")
    require(value.get("access_sha256") == access, "changed_effective_access")
    release_id(value.get("qualification_release", ""))
    require(isinstance(value.get("source_commit"), str) and re.fullmatch(r"[0-9a-f]{40}", value["source_commit"]),
            "invalid_qualification_identity")
    qref, pref = reference(value.get("qualification_evidence")), reference(value.get("policy_evidence"))
    require(qref != pref, "invalid_evidence_reference")
    evidence = read_evidence(read, qref)
    q = evidence.get("qualification", evidence)
    require(q.get("access_sha256") == access and q.get("release") == value["qualification_release"]
            and q.get("source_commit") == value["source_commit"], "wrong_qualification_evidence")
    require(all(q.get("checks", {}).get(k) is True for k in QUALIFICATION_CHECKS), "unverified_qualification")
    policy = read_evidence(read, pref)
    identity(policy, settings)
    require(type(policy.get("schema_version")) is int and policy["schema_version"] == 1 and policy.get("deployment_policy") == POLICY
            and policy.get("access_sha256") == access and policy.get("qualification_evidence") == qref
            and policy.get("qualification_release") == value["qualification_release"]
            and policy.get("source_commit") == value["source_commit"], "wrong_policy_evidence")
    require(re.fullmatch(r"[0-9a-f]{40}", policy.get("tooling_commit", "")) is not None, "invalid_policy_revision")
    observed = datetime.fromisoformat(policy.get("observed_at", ""))
    require(observed.tzinfo is not None, "invalid_policy_timestamp")
    previous = read_evidence(read, policy.get("previous_authorization"))
    identity(previous, settings)
    if value["schema_version"] == 3:
        # One bounded rename edge. Preserve the actual v2 parent and its distinct
        # fingerprint rather than manufacturing a previous approval for new access.
        require(repository == DISCOVERY and subject_prefix == subject_for(DISCOVERY)
                and previous.get("schema_version") == 2
                and previous["access_sha256"] != access
                and previous["qualification_release"] != q["release"], "invalid_rename_parent")
        validate_proof(previous, settings, read, previous["access_sha256"],
                       repository=FILINGS, subject_prefix=subject_for(FILINGS))
        original = read_evidence(read, previous["qualification_evidence"])
        require(all(original[k] == evidence[k] for k in
                    ("migration_run", "migration_jobs", "provider_catalogue_sha256")),
                "changed_provider_evidence")
        require(q.get("operation") == "same_verified_image_singleton_handoff"
                and q.get("deployment_policy") == POLICY and q.get("schema_version") == 2
                and q["release"].startswith(q["source_commit"] + "-")
                and policy["tooling_commit"] == q["source_commit"], "invalid_rename_qualification")
    else:
        require(previous.get("access_sha256") == access and previous.get("qualification_release") == value["qualification_release"]
                and previous.get("source_commit") == value["source_commit"], "wrong_previous_authorization")
    require(policy.get("provider_path") == {"assessment": "unchanged", "qualification_release": value["qualification_release"],
            "access_sha256": access}, "provider_path_requires_qualification")
    provider_evidence(evidence)
    github_gates(policy["environments"], policy["oidc"], repository, subject_prefix)
    return True


def provider_evidence(evidence):
    """Keep the original separately observed provider/migration evidence intact."""
    catalogue = sha256((ROOT / "infra/delivery/provider-reads.json").read_bytes())
    require(evidence.get("provider_catalogue_sha256") == catalogue, "provider_catalogue_changed")
    run = evidence.get("migration_run", "")
    require(isinstance(run, str) and re.fullmatch(r"[0-9]+", run) is not None, "invalid_migration_evidence")
    jobs = evidence.get("migration_jobs", [])
    require(len(jobs) == 3 and all(j.get("conclusion") == "success" for j in jobs), "unverified_migration")
