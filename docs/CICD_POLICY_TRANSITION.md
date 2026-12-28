# Owner-reviewed-main policy transition

Status: **Step 5 prepared locally, not installed**, 2026-12-28. Step 6 requires a
separate request. Production still uses Deploy Guard and its original proof.
**Do not publish the prepared code with delivery enabled.** Keep the App/host and
retained resources until all cutovers pass and cleanup is separately authorized.

The intended flow is owner review → merge main → watch CI. Merged pipeline code is
trusted. This is not independent protection against malicious merged code or an
administrator. No new approval service, package, IAM grant or event contract is
introduced. Supported infrastructure/configuration changes keep owner review;
unknown/unsupported targets still block. Application-only changes use the existing
restricted ECS/ECR role; **do not retire or deny that reused application role**.

## Prepared contract

`scripts/authorization.py` validates schema 2, `owner-reviewed-main-v1`, exact
key/version/SHA256 evidence references, original actual qualification/access and
new policy/gate evidence. The original qualification's false independence, GitHub
and provider checks remain false. Its separately captured administrator evidence
retains the successful constrained migration and provider catalogue hash. Current
provider/toolchain, catalogue metadata and the original successful migration are
rechecked before reuse. A mismatch blocks activation and needs real investigation
or separately authorized qualification; never flip historical checks to pass.

Actual target routing is unchanged → `noop`; compatible tested image only →
`application / tested_image_only`; supported settings/resources → infrastructure
owner review; unknown/unsafe target → block before stop, even after approval.
Paths select a new tested image only for source/build inputs. A tooling filename
does not add an approval. Both planning and apply validate the exact target.
Documentation/tooling-only no-ops retain the current verified image. CI can publish
an unused image; this is not a deployment and must not restart the worker.

Keep hosted native ARM64 image/lifecycle/heartbeat-volume checks, exact tested-image
publication, changing baseline discovery from CloudFormation outputs, constrained
executor, CAS journal, immutable archive, access/drift checks and serialization.
The application handoff remains observed STOPPED → stage/start → exact revision/
image/HEALTHY verification, preserving count and compatible restoration. Reviewed
infrastructure uses stopped state/runtime updates and baseline rediscovery before
restoring intended count. A paused service stays paused. Keep source retries,
cutoff, contacts, destinations, settings, subscriptions and checkpoint compatibility.

## Step 6 — authorized live sequence

1. Read the workspace plan/latest handoff, this guide, [delivery design](CICD_DELIVERY.md)
   and [deployment/recovery](DEPLOYMENT.md). Revalidate local/remote main, existing
   local edits, all three packages' active/waiting work, actual healthy filings
   task/digest/count, current receipt/pointer, installed permissions and known bindings.
   GitHub cannot return secret values: reconcile the prior installer binding bytes
   to the current successful bundle hash. Keep details owner-only.
2. Close only `FINBOT_DELIVERY_ENABLED` and `FILINGS_DELIVERY_V2_ENABLED`; let active
   handoffs finish and drain obsolete queued/waiting jobs. Flags neither cancel jobs
   nor stop ingestion. Do not touch notifications/earnings controls or the App host.
3. Publish the reviewed Step-5 changes with both flags closed. Require successful
   exact-main `ci.yml` / `validate`, including native ARM64 build/lifecycle checks.
   Do not dispatch old workflow revisions during the transition.
4. Re-read/verify the App identity and current rule IDs, then remove only its rules
   from filings' `production-plan`, `production`, `production-infrastructure`.
   Preserve exactly one main-only branch rule, no administrator bypass, immutable
   OIDC and exactly user 8453151 as infrastructure reviewer. Plan/production have
   no mandatory manual reviewer. No other secret, permission or runtime change.
5. With no jobs active, use the prepared administrator-only helper from the clean,
   published checkout and an explicitly authorized deployment identity:

   ```bash
   .venv/bin/python -m scripts.transition_policy prepare \
     --bindings /PRIVATE/current-bindings.local.json --directory /PRIVATE/filings-policy-NEW
   # Inspect the private plan, exact CI, unchanged provider/permissions and baseline.
   .venv/bin/python -m scripts.transition_policy install \
     --bindings /PRIVATE/current-bindings.local.json --directory /PRIVATE/filings-policy-NEW
   ```

   `prepare` verifies both flags closed, drained jobs, exact hosted CI, gates/OIDC,
   account, effective access, drift, healthy known receipt/pointer, recognized old
   bindings, actual qualification and original provider/migration evidence.
   `install` rechecks, writes only immutable `authorization/filings-owner-reviewed-main-<commit>`
   policy/proof objects and identical `FILINGS_BINDINGS_JSON` to all three environments.
   It checkpoints each binding update privately. It never changes flags, App rules,
   IAM, service runtime, intended count or business state. Keep its plan/results private.
6. With fresh clients independently verify proof/version/hash, same access, all
   gates/bindings and unchanged healthy task/settings/count/receipt/pointer. Only
   then reopen both filings flags.
7. Make a harmless source-description main push and observe ordinary CI through
   automatic application deployment without App/manual application approval.
   This uses the existing planned singleton downtime; monitor through full heartbeat
   and HEALTHY verification. Verify the exact tested/published image identity,
   actual task, intended count, unchanged configuration and successful receipt.
8. Follow with a documentation-only main push. Require plan `noop`, skipped apply,
   identical runtime/task/digest/configuration/count and receipt/pointer. Do not
   restart to manufacture acceptance. Offline route tests plus actual infrastructure
   gates demonstrate supported review/unknown blocking without live infra changes.
9. Drain all jobs/approvals, save private final evidence and public safe run/receipt
   summaries, update current docs/workspace plan and stop. No App/AWS deletion,
   live rollback, queue read/replay/redrive, SEC/Yahoo diagnostic, test message or
   business operation belongs to this cutover acceptance.

## Partial failure and recovery

Leave both filings flags closed and keep normal processing intact. Inspect actual
runtime, permission, receipt/pointer, gate/binding and job state before any retry.
An interrupted installation can reuse the same private plan only while exact main,
gates/access/baseline/receipt/pointer still match. Existing immutable bytes must
match; conflicting objects block. All-three binding values must agree before reopen.
After state/main advances, the old plan is stale: reconcile and prepare a new
reviewed action. Never reseed, reset `current.json`, blindly restore old bindings or
rerun hard-coded Phase 4 activation helpers.

If restoring the original trust model is necessary, keep flags closed; prepare a
reviewed current-main revert of proof semantics, reinstate filings' three App rules
and old exact environment controls, obtain the App's exact-revision tooling approval,
and revalidate original proof/binding identities and access. Reuse old evidence only
if still applicable. Check a coherent code/gates/proof combination and current healthy
runtime before reopening. Preserve receipts and business state throughout.
