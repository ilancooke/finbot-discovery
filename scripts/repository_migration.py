"""Administrator-only repository transition. Never dispatches or opens delivery."""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import uuid

from scripts import transition_policy as admin
from scripts.authorization import ENVIRONMENTS, POLICY, PROOF_CHECKS, QUALIFICATION_CHECKS, read_evidence, validate_proof
from scripts.check_repository_rename import AUD, SUB, check_templates
from scripts.deliver import source_changes
from scripts.delivery_aws import AWS
from scripts.delivery_core import (DISCOVERY, FILINGS, REPOSITORY, canonical, release_id,
                                   require, sha256, subject_for)
from scripts.release_history import digest, encode, matches

ACCESS = "finbot-filings-delivery-access"


def fingerprint(value):
    return sha256(canonical(value))


def original_proof(aws, access):
    proof = read_evidence(aws.get, aws.settings["permissions_proof"])
    validate_proof(proof, aws.settings, aws.get, access, repository=FILINGS,
                   subject_prefix=subject_for(FILINGS))
    return proof


def observe(aws):
    aws.verify_account()
    state = admin.snapshot(aws)
    stack = aws.stack(ACCESS)
    access, documents = aws.refresh_access()
    receipt = aws.current()
    require(aws.retained(receipt["release"]) == receipt and receipt["digest"] == state["digest"],
            "unverified_running_image")
    return dict(state=state, stack=stack, access=access, documents=documents,
                receipt=receipt, etag=aws.pointer_etag)


def prepare(aws, commit, get):
    require(REPOSITORY == FILINGS and aws.settings["automatic_application_enabled"] is True,
            "unexpected_starting_identity")
    admin.inspect_github(commit, get)
    baseline = observe(aws)
    receipt = baseline["receipt"]
    require(matches(baseline["state"], receipt), "unrecognized_baseline")
    previous = original_proof(aws, baseline["access"])
    admin.verify_provider(aws, read_evidence(aws.get, previous["qualification_evidence"]), previous, get)
    require(not source_changes(receipt["tooling_commit"], commit), "pending_application_change")
    return dict(schema_version=1, commit=commit, bindings=deepcopy(aws.settings), baseline=baseline,
                # Reserve run zero for operator receipts, never a hosted job ID.
                sequence=uuid.uuid4().int)


def identifier(plan, reverse=False):
    return release_id(f"{plan['commit']}-0-{plan['sequence'] + int(reverse)}")


def expected_access(plan):
    docs = deepcopy(plan["baseline"]["documents"])
    names = [plan["bindings"]["application_role_arn"].split("/")[-1],
             "finbot-filings-delivery-plan", "finbot-filings-delivery-infrastructure"]
    for name, env in zip(names, ("production", "production-plan", "production-infrastructure"), strict=True):
        statements = docs[name]["trust"]["Statement"]
        suffix = ":environment:" + env
        require(len(statements) == 1 and statements[0]["Condition"] == {"StringEquals": {
            AUD: "sts.amazonaws.com", SUB: subject_for(FILINGS) + suffix}}, "unexpected_role_trust")
        statements[0]["Condition"]["StringEquals"][SUB] = subject_for(DISCOVERY) + suffix
    return fingerprint(docs)


def check_stack(before, after, reverse):
    expected = deepcopy(before)
    if reverse:
        require(after["template"] == before["template"], "restore_original_access_stack")
    else:
        check_templates("access", before["template"], after["template"])
        expected["template"] = after["template"]
    for key in ("updated", "status"):
        expected[key] = after[key]
    require(expected == after, "changed_access_stack")


def check_state(before, after, *, reverse=False, qualified=False):
    expected = deepcopy(before)
    if reverse:
        require(after["templates"] == before["templates"], "restore_original_runtime_stack")
    else:
        check_templates("runtime", before["templates"]["runtime"], after["templates"]["runtime"])
        expected["templates"]["runtime"] = after["templates"]["runtime"]
    for key in ("updated", "status"):
        expected["stacks"]["runtime"][key] = after["stacks"]["runtime"][key]
    if qualified:
        # Only a verified same-image qualification can advance the service revision.
        expected["service"]["taskDefinition"] = after["service"]["taskDefinition"]
    require(canonical(expected) == canonical(after), "unexpected_runtime_change")


def qualification(aws, plan, current, commit, get):
    receipt = current["receipt"]
    rid = receipt["release"]
    sha, run, attempt = release_id(rid).split("-")
    require(sha == commit == receipt["tooling_commit"] and int(run) > 0, "wrong_qualification_revision")
    job = get(f"actions/runs/{run}/attempts/{attempt}")
    require(job["head_sha"] == commit and job["head_branch"] == "main"
            and job["path"] == ".github/workflows/qualify-application.yml"
            and job["event"] == "workflow_dispatch" and job["conclusion"] == "success"
            and job["status"] == "completed", "unverified_qualification_run")
    prefix = "releases/" + rid + "/"
    q = json.loads(aws.get(prefix + "qualification.json"))
    require(q["release"] == rid and q["source_commit"] == commit
            and q["access_sha256"] == expected_access(plan), "wrong_qualification_evidence")
    require(q["schema_version"] == 2 and q["deployment_policy"] == POLICY
            and q["operation"] == "same_verified_image_singleton_handoff"
            and all(q["checks"].get(k) is True for k in QUALIFICATION_CHECKS), "unverified_qualification")
    intent = json.loads(aws.get(prefix + "qualification-intent.json"))
    parent = aws.retained(identifier(plan))
    require(intent["commit"] == commit and parent["migration"] == fingerprint(plan)
            and parent["after_signature"] == digest(encode(intent["baseline"])), "wrong_qualification_parent")
    check_state(plan["baseline"]["state"], intent["baseline"])
    return q, intent["baseline"], job["updated_at"]


def verify(aws, plan, commit, get, phase):
    reverse = phase == "recover"
    require(REPOSITORY == (FILINGS if reverse else DISCOVERY), "wrong_repository_pin")
    require(plan["schema_version"] == 1 and aws.settings == plan["bindings"], "changed_plan")
    require(not source_changes(plan["commit"], commit), "pending_application_change")
    gates = admin.inspect_github(commit, get)
    old = plan["baseline"]
    previous = original_proof(aws, old["access"])
    current = observe(aws)
    require(current["access"] == (old["access"] if reverse else expected_access(plan)), "changed_effective_access")
    check_stack(old["stack"], current["stack"], reverse)
    receipt = current["receipt"]
    rid = receipt["release"]
    require(all(receipt[k] == old["receipt"][k] for k in ("digest", "manifest", "configuration_sha256")),
            "changed_image_or_configuration")
    qualified = rid not in (old["receipt"]["release"], identifier(plan), identifier(plan, True))
    check_state(old["state"], current["state"], reverse=reverse,
                qualified=qualified or (reverse and rid == identifier(plan, True)))
    if qualified:
        require(phase in ("authorize", "recover"), "unexpected_qualification")
        q, intent, observed_at = qualification(aws, plan, current, receipt["tooling_commit"] if reverse else commit, get)
        post = deepcopy(intent)
        post["service"]["taskDefinition"] = current["state"]["service"]["taskDefinition"]
        require(receipt["after_signature"] == digest(encode(post)), "unrecognized_qualification_state")
        if not reverse:
            require(post == current["state"], "changed_qualification_state")
            original = read_evidence(aws.get, previous["qualification_evidence"])
            admin.verify_provider(aws, original, previous, get)
            current["evidence"] = {k: original[k] for k in
                                   ("migration_run", "migration_jobs", "provider_catalogue_sha256")}
            current["evidence"]["qualification"] = q
            current["observed_at"] = observed_at
    else:
        require(phase != "authorize", "missing_fresh_qualification")
        if rid == old["receipt"]["release"]:
            require(receipt == old["receipt"] and current["etag"] == old["etag"], "changed_parent")
        else:
            require(receipt["migration"] == fingerprint(plan) and
                    (reverse or rid == identifier(plan)), "wrong_transition_receipt")
            if rid == identifier(plan, reverse):
                require(matches(current["state"], receipt), "changed_transition_state")
    return current, gates


def record(aws, plan, current, commit, reverse):
    parent = current["receipt"]
    state = current["state"]
    if matches(state, parent):
        require(reverse or parent["release"] == identifier(plan), "unchanged_runtime_trust")
        return parent
    rid = identifier(plan, reverse)
    prefix = f"releases/{rid}/"
    aws.immutable(prefix + "bundle.json", canonical(dict(
        parent=parent["release"], parent_etag=current["etag"], migration=fingerprint(plan),
        baseline=plan["baseline"]["state"], after=state, reverse=reverse,
        bindings_sha256=fingerprint(aws.settings))))
    receipt = dict(schema_version=1, release=rid, result="verified", tooling_commit=commit,
                   rollback_release=None, parent=parent["release"], migration=fingerprint(plan),
                   manifest=parent["manifest"], digest=parent["digest"],
                   configuration_sha256=parent["configuration_sha256"])
    require(aws.pointer_etag == current["etag"], "changed_parent")
    aws.finish(receipt, state)  # Immutable receipt, IfMatch on the captured pointer.
    saved = aws.baseline_receipt(state)
    require(saved["release"] == rid and aws.retained(rid) == saved, "transition_readback_failed")
    return saved


def renew(aws, plan, current, gates):
    q = current["evidence"]["qualification"]
    prefix = "authorization/discovery-" + q["release"]
    qref = admin.create(aws, prefix + "-qualification.json", current["evidence"])
    fields = dict(account=aws.settings["account"], runtime_stack=aws.settings["runtime_stack"],
                  access_sha256=current["access"], qualification_release=q["release"],
                  source_commit=q["source_commit"], qualification_evidence=qref, deployment_policy=POLICY)
    policy = dict(**fields, schema_version=1, tooling_commit=q["source_commit"],
                  observed_at=current["observed_at"], previous_authorization=plan["bindings"]["permissions_proof"],
                  provider_path=dict(assessment="unchanged", qualification_release=q["release"],
                                     access_sha256=current["access"]),
                  environments=gates["environments"], oidc=gates["oidc"])
    pref = admin.create(aws, prefix + "-policy.json", policy)
    proof = dict(**fields, schema_version=3, policy_evidence=pref, checks={k: True for k in PROOF_CHECKS})
    validate_proof(proof, aws.settings, aws.get, current["access"], repository=DISCOVERY,
                   subject_prefix=subject_for(DISCOVERY))
    ref = admin.create(aws, prefix + "-proof.json", proof)
    require(read_evidence(aws.get, ref) == proof, "proof_readback_failed")
    return dict(aws.settings, permissions_proof=ref)


def apply(aws, plan, commit, get, phase, set_binding, checkpoint):
    require(phase in ("baseline", "authorize", "recover"), "unknown_phase")
    current, gates = verify(aws, plan, commit, get, phase)
    # Recheck the freeze after provider reads, before the first external write.
    fresh = admin.inspect_github(commit, get)
    require(all(fresh[k] == gates[k] for k in ("environments", "oidc")), "changed_gates")
    require(observe(aws) == {k: current[k] for k in plan["baseline"]}, "changed_migration_state")
    if phase == "authorize":
        settings = renew(aws, plan, current, gates)
        receipt = current["receipt"]
    else:
        receipt = record(aws, plan, current, commit, phase == "recover")
        settings = dict(aws.settings, automatic_application_enabled=phase == "recover")
    result = dict(phase=phase, release=receipt["release"], bindings=settings, installed=[])
    checkpoint(result)
    for env in ENVIRONMENTS:
        fresh = admin.inspect_github(commit, get)
        require(all(fresh[k] == gates[k] for k in ("environments", "oidc")), "changed_gates")
        require(aws.refresh_access()[0] == current["access"] and
                aws.baseline_receipt(admin.snapshot(aws)) == receipt, "changed_installation_state")
        set_binding(env, canonical(settings))
        result["installed"].append(env)
        checkpoint(result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "verify", "apply", "recover"))
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--bindings", type=Path)
    parser.add_argument("--plan-sha256")
    parser.add_argument("--phase", choices=("baseline", "authorize", "recover"))
    args = parser.parse_args()
    directory = args.directory.resolve()
    require(not directory.is_relative_to(admin.ROOT), "use_private_directory")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=admin.ROOT, text=True).strip()
    require(not subprocess.check_output(["git", "status", "--porcelain"], cwd=admin.ROOT), "dirty_release_tools")
    path = directory / "plan.local.json"
    if args.operation == "prepare":
        require(args.bindings and not args.phase and not args.plan_sha256, "invalid_prepare")
        directory.mkdir(mode=0o700, exist_ok=False)
        plan = prepare(AWS(json.loads(args.bindings.read_text())), commit, admin.gh)
        admin.private_write(path, plan)
        print("Prepared private plan. Retain this digest separately:", fingerprint(plan))
        return
    require(directory.stat().st_mode & 0o077 == 0 and not args.bindings, "invalid_directory_or_bindings")
    plan = json.loads(path.read_text())
    require(args.plan_sha256 == fingerprint(plan), "changed_plan")
    aws = AWS(plan["bindings"])
    if args.operation == "verify":
        require(args.phase, "missing_phase")
        verify(aws, plan, commit, admin.gh, args.phase)
        print("Read-only phase checks passed.")
        return
    if args.operation == "recover":
        require(not args.phase, "invalid_recovery")
        phase = "recover"
    else:
        require(args.phase in ("baseline", "authorize"), "invalid_apply")
        phase = args.phase

    def install(env, raw):
        subprocess.run(["gh", "secret", "set", "FILINGS_BINDINGS_JSON", "--repo", REPOSITORY,
                        "--env", env], input=raw, check=True, capture_output=True)

    def save(value):
        temp = directory / (phase + ".tmp")
        admin.private_write(temp, value)
        temp.replace(directory / (phase + ".local.json"))

    apply(aws, plan, commit, admin.gh, phase, install, save)
    print("Private bindings installed. Delivery remains closed.")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except Exception as exc:
        from scripts.delivery_core import Blocked
        reason = str(exc) if isinstance(exc, Blocked) else type(exc).__name__
        raise SystemExit("Migration stopped. Keep delivery closed. " + reason) from None
