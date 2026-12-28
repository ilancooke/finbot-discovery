"""Administrator-only one-time policy cutover. Never invoked by service workflows.

prepare reads live metadata and writes a private review bundle; install publishes
only that bundle's immutable authorization and three binding secrets. Both require
delivery closed, drained jobs, current-main hosted CI and removed App rules.
Neither operation opens the delivery flag or changes the running service.
"""
import argparse
import ast
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import traceback
import tempfile

from botocore.exceptions import ClientError

from scripts.authorization import (ENVIRONMENTS, POLICY, PROOF_CHECKS, QUALIFICATION_CHECKS,
    github_gates, identity, read_evidence, reference, validate_proof, provider_evidence)
from scripts.delivery_core import canonical, sha256, require
from scripts.delivery_aws import AWS

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "ilancooke/finbot-filings"
SUBJECT = "repo:ilancooke@8453151/finbot-filings@1341430877"
FLAGS = ("FINBOT_DELIVERY_ENABLED", "FILINGS_DELIVERY_V2_ENABLED")


def gh(path):
    return json.loads(subprocess.check_output(["gh", "api", "repos/" + REPOSITORY + "/" + path], stderr=subprocess.PIPE))


def inspect_github(commit, get=gh):
    require(get("git/ref/heads/main")["object"]["sha"] == commit, "superseded_main")
    for flag in FLAGS:
        require(get("actions/variables/" + flag)["value"] == "false", "delivery_must_be_closed")
    for status in ("queued", "in_progress", "waiting", "requested", "pending"):
        require(get("actions/runs?status=" + status + "&per_page=1")["total_count"] == 0, "active_delivery_jobs")
    runs = get("actions/runs?head_sha=" + commit + "&event=push&per_page=100")
    require(runs["total_count"] <= 100, "ambiguous_ci_history")
    verified = []
    for run in runs["workflow_runs"]:
        if run["path"] == ".github/workflows/ci.yml" and run["status"] == "completed" and run["conclusion"] == "success":
            jobs = get("actions/runs/" + str(run["id"]) + "/jobs?per_page=100")
            require(jobs["total_count"] <= 100, "ambiguous_ci_jobs")
            if any(j["name"] == "validate" and j["conclusion"] == "success" for j in jobs["jobs"]):
                verified.append(run["id"])
    require(verified, "missing_exact_hosted_ci")
    environments = {}
    for name in ENVIRONMENTS:
        row = get("environments/" + name)
        branches = get("environments/" + name + "/deployment-branch-policies?per_page=100")
        rules = get("environments/" + name + "/deployment_protection_rules")
        require(branches["total_count"] == len(branches["branch_policies"]), "incomplete_environment_snapshot")
        reviewers = [r for r in row["protection_rules"] if r["type"] == "required_reviewers"]
        require(len(reviewers) <= 1 and sum(r["type"] == "branch_policy" for r in row["protection_rules"]) == 1
                and all(r["type"] in {"required_reviewers", "branch_policy"} for r in row["protection_rules"]),
                "unexpected_environment_rule")
        environments[name] = dict(can_admins_bypass=row["can_admins_bypass"],
            deployment_branch_policy=row["deployment_branch_policy"],
            branches=[{k: b[k] for k in ("name", "type")} for b in branches["branch_policies"]],
            reviewers=[{"type": r["type"], "id": r["reviewer"]["id"]} for rule in reviewers for r in rule["reviewers"]],
            custom_app_ids=[r["app"]["id"] for r in rules["custom_deployment_protection_rules"] if r["enabled"]])
    oidc = get("actions/oidc/customization/sub")
    github_gates(environments, oidc, REPOSITORY, SUBJECT)
    return dict(environments=environments, oidc=oidc, hosted_ci_runs=verified)


def provider_unchanged(commit):
    """Reuse qualification only for the same direct provider implementation/toolchain."""
    def update(source):
        cls = next(n for n in ast.parse(source).body if isinstance(n, ast.ClassDef) and n.name == "AWS")
        return ast.dump(next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "update"), include_attributes=False)
    for filename in ("scripts/delivery_aws.py", "scripts/release.py", "infra/cdk/ingestion_stack.py",
                     "infra/cdk/state_stack.py", "infra/cdk/requirements.txt", "package-lock.json",
                     "infra/delivery/provider-reads.json"):
        before = subprocess.check_output(["git", "show", commit + ":" + filename], cwd=ROOT, stderr=subprocess.PIPE).decode()
        after = (ROOT / filename).read_text()
        require((update(before) == update(after)) if filename.endswith("delivery_aws.py") else before == after,
                "provider_path_requires_qualification")


def snapshot(aws):
    with tempfile.TemporaryDirectory() as directory:
        return aws.snapshot(aws.runner(Path(directory) / "checkpoint.local.json"))


def verify_provider(aws, evidence, previous, get):
    """Revalidate the separately proven scoped migration; never flip false qualification checks."""
    provider_evidence(evidence)
    provider_unchanged(previous["source_commit"])
    catalogue = json.loads((ROOT / "infra/delivery/provider-reads.json").read_text())["resources"]
    for kind, expected in catalogue.items():
        # The custom provider is not a registry resource; snapshot verifies OIDC directly.
        if kind.startswith("Custom::"):
            require(expected == {"error_type": "ClientError"}, "unknown_custom_provider")
            continue
        try:
            schema = json.loads(aws.cf.describe_type(Type="RESOURCE", TypeName=kind)["Schema"])
        except ClientError as error:
            require(expected == {"error_type": error.response["Error"]["Code"]}
                    and error.response["Error"]["Code"] == "TypeNotFoundException", "provider_catalogue_changed")
        else:
            permissions = schema.get("handlers", {}).get("read", {}).get("permissions", [])
            require(isinstance(expected, list) and sorted(permissions) == sorted(expected), "provider_catalogue_changed")
    run = get("actions/runs/" + evidence["migration_run"])
    require(run["head_sha"] == previous["source_commit"] and run["conclusion"] == "success"
            and run["status"] == "completed" and run["head_branch"] == "main"
            and run["path"] == ".github/workflows/infra.yml", "unverified_migration")
    jobs = get("actions/runs/" + evidence["migration_run"] + "/jobs?per_page=100")
    require(jobs["total_count"] == len(jobs["jobs"]) == 3
            and all(j["conclusion"] == "success" for j in jobs["jobs"])
            and {j["id"] for j in jobs["jobs"]} == {j["id"] for j in evidence["migration_jobs"]}, "unverified_migration")
    state = snapshot(aws)
    require(all(stack["role"] == aws.settings["infrastructure_executor_arn"] and not stack["parameters"]
                for stack in state["stacks"].values()), "changed_provider_executor")


def prepare(aws, commit, *, get=gh):
    github = inspect_github(commit, get)
    aws.verify_account()
    access = aws.access_fingerprint()
    aws.drift()
    state = snapshot(aws)
    receipt = aws.baseline_receipt(state)
    aws.retained(receipt["release"])
    require(aws.settings["automatic_application_enabled"] is True, "unexpected_transition_bindings")
    bundle = json.loads(aws.get("releases/" + receipt["release"] + "/bundle.json"))
    require(bundle["bindings_sha256"] == sha256(canonical(aws.settings)), "unrecognized_transition_bindings")
    previous = read_evidence(aws.get, aws.settings["permissions_proof"])
    identity(previous, aws.settings)
    require("schema_version" not in previous and previous["access_sha256"] == access
            and set(previous["checks"]) == set(PROOF_CHECKS) | {"independent_workflow_protection"}
            and all(v is True for v in previous["checks"].values()), "invalid_legacy_authorization")
    response = aws.s3.get_object(Bucket=aws.settings["archive_bucket"], Key=previous["evidence_key"])
    raw = response["Body"].read(4 * 1024 * 1024 + 1)
    require(len(raw) <= 4 * 1024 * 1024 and response.get("ServerSideEncryption") == "AES256", "invalid_qualification_evidence")
    qref = reference(dict(key=previous["evidence_key"], version_id=response.get("VersionId"), sha256=sha256(raw)))
    q = json.loads(raw)["qualification"]
    require(q["release"] == previous["qualification_release"] and q["source_commit"] == previous["source_commit"]
            and q["access_sha256"] == access and all(q["checks"].get(k) is True for k in QUALIFICATION_CHECKS),
            "unverified_qualification")
    verify_provider(aws, json.loads(raw), previous, get)
    policy = dict(schema_version=1, deployment_policy=POLICY, account=aws.settings["account"], runtime_stack=aws.settings["runtime_stack"], access_sha256=access,
        qualification_release=q["release"], source_commit=q["source_commit"], qualification_evidence=qref,
        previous_authorization=aws.settings["permissions_proof"], tooling_commit=commit,
        observed_at=datetime.now(timezone.utc).isoformat(), **github,
        provider_path=dict(assessment="unchanged", qualification_release=q["release"], access_sha256=access))
    return dict(schema_version=1, commit=commit, bindings=deepcopy(aws.settings), policy=policy,
        baseline_sha256=sha256(canonical(state)), current_release=receipt["release"], pointer_etag=aws.pointer_etag,
        prefix="authorization/filings-owner-reviewed-main-" + commit)


def create(aws, key, value):
    """Resume an interrupted installation only if the immutable bytes agree."""
    raw = canonical(value)
    try:
        version = aws.put(key, raw)
    except ClientError as error:
        if error.response["Error"]["Code"] != "PreconditionFailed":
            raise
        existing = aws.s3.get_object(Bucket=aws.settings["archive_bucket"], Key=key)
        require(existing.get("ServerSideEncryption") == "AES256" and existing["Body"].read(len(raw) + 1) == raw,
                "conflicting_authorization_installation")
        version = existing.get("VersionId")
    return reference(dict(key=key, version_id=version, sha256=sha256(raw)))


def install(aws, plan, *, get=gh, set_binding, checkpoint):
    require(plan["schema_version"] == 1 and aws.settings == plan["bindings"], "changed_transition_bindings")
    require(plan["prefix"] == "authorization/filings-owner-reviewed-main-" + plan["commit"], "invalid_transition_prefix")
    require(plan["policy"]["previous_authorization"] == aws.settings["permissions_proof"], "changed_transition_bindings")
    fresh = inspect_github(plan["commit"], get)
    require(all(fresh[k] == plan["policy"][k] for k in ("environments", "oidc")), "changed_transition_gates")
    aws.verify_account()
    require(aws.access_fingerprint() == plan["policy"]["access_sha256"], "changed_effective_access")
    aws.drift()
    state = snapshot(aws)
    receipt = aws.baseline_receipt(state)
    require(sha256(canonical(state)) == plan["baseline_sha256"] and receipt["release"] == plan["current_release"]
            and aws.pointer_etag == plan["pointer_etag"], "changed_transition_baseline")
    previous = read_evidence(aws.get, plan["policy"]["previous_authorization"])
    require(previous["access_sha256"] == aws.access_fingerprint(), "changed_effective_access")
    original = read_evidence(aws.get, plan["policy"]["qualification_evidence"])
    verify_provider(aws, original, previous, get)
    pref = create(aws, plan["prefix"] + "-policy.json", plan["policy"])
    proof = {k: plan["policy"][k] for k in ("account", "runtime_stack", "access_sha256",
        "qualification_release", "source_commit", "qualification_evidence")}
    proof.update(schema_version=2, deployment_policy=POLICY, checks={k: True for k in PROOF_CHECKS}, policy_evidence=pref)
    validate_proof(proof, aws.settings, aws.get, aws.access_fingerprint(), repository=REPOSITORY, subject_prefix=SUBJECT)
    ref = create(aws, plan["prefix"] + "-proof.json", proof)
    settings = {**aws.settings, "permissions_proof": ref}
    result = dict(bindings=settings, installed_environments=[], delivery_enabled=False)
    checkpoint(result)
    for environment in ENVIRONMENTS:
        # Re-check closed flag, main, active runs and gates before every secret write.
        current = inspect_github(plan["commit"], get)
        require(all(current[k] == fresh[k] for k in ("environments", "oidc")), "changed_transition_gates")
        set_binding(environment, canonical(settings))
        result["installed_environments"].append(environment)
        checkpoint(result)
    return result


def private_write(path, value):
    path.write_bytes(canonical(value) + b"\n")
    path.chmod(0o600)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "install"))
    parser.add_argument("--bindings", type=Path, required=True)
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    require(not args.directory.resolve().is_relative_to(ROOT) or args.directory.resolve().is_relative_to(ROOT / "build"),
            "transition_output_must_be_private")
    aws = AWS(json.loads(args.bindings.read_text()))
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    require(not subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT), "dirty_release_tools")
    if args.operation == "prepare":
        args.directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        private_write(args.directory / "plan.local.json", prepare(aws, commit))
    else:
        plan = json.loads((args.directory / "plan.local.json").read_text())
        require(plan["commit"] == commit, "changed_transition_revision")
        def set_binding(environment, content):
            subprocess.run(["gh", "secret", "set", "FILINGS_BINDINGS_JSON", "--repo", REPOSITORY,
                "--env", environment], input=content, check=True, capture_output=True)
        install(aws, plan, set_binding=set_binding,
            checkpoint=lambda value: private_write(args.directory / "install-result.local.json", value))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except Exception:
        # All provider errors/configuration stay private, including failed preparation.
        target = Path(os.environ.get("TMPDIR", "/tmp")) / "finbot-filings-transition-error.local.txt"
        target.write_text(traceback.format_exc())
        target.chmod(0o600)
        print("Policy transition stopped. Inspect private diagnostics; keep delivery disabled and reconcile before retrying.")
        raise SystemExit(1)
    print("Private policy transition step completed. Delivery flag remains disabled; runtime was not changed.")
