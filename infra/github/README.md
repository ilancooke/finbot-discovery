# GitHub delivery installation

The active repository is `ilancooke/finbot-discovery`. Both delivery switches
were restored during the [identity migration](../../docs/REPOSITORY_RENAME.md). The stack
names and `FILINGS_DELIVERY_V2_ENABLED` variable retain their original names.

The package-owned delivery access and protected environments are installed.
See [CICD_DELIVERY](../../docs/CICD_DELIVERY.md) for current activation status.
Routine delivery, when enabled, is **push main and watch CI**. Infrastructure/mixed
changes need one approval in GitHub; the pipeline handles the stop/apply/start.
Use [CICD_DELIVERY](../../docs/CICD_DELIVERY.md) for the full migration contract.
Historical setup commands are preserved in [DELIVERY_HISTORY](../../docs/DELIVERY_HISTORY.md).

## Policy simplification status

Step 6 policy installation is complete: owner-reviewed-main authorization is installed and the three
App rules are removed. See [the cutover record](../../docs/CICD_POLICY_TRANSITION.md).
The one-time transition plan is now stale; use normal release/recovery procedures. Do not rerun initial installation, seed, qualifier or historical
activation scripts to remove the App. The steps below describe fresh setup and
historical installation prerequisites; the new synthetic proof uses schema 2 with
all checks false and automatic mode disabled. Initial qualification still requires
separately authorized actual permission/provider/seed/gate evidence.

## Prepare once

Run from this repository with its application/CDK environments and pinned Node
dependencies installed. This entry point prepares a private review bundle and
makes no AWS/GitHub calls. A synthetic example is safe for offline validation:

```bash
.venv/bin/python -m scripts.prepare_delivery_setup --example \
  --output /private/tmp/filings-delivery-example-NEW
```

For an actual reviewed installation, fill a private copy of
[`setup.example.json`](../delivery/setup.example.json) from fresh read-only
inventory, preserve the exact existing activation decision, and provide the
separate account/contact file and verified current compatible image:

```bash
.venv/bin/python -m scripts.prepare_delivery_setup \
  --config /PRIVATE/setup.local.json --private-config /PRIVATE/config.local.json \
  --image-digest sha256:VERIFIED_CURRENT_DIGEST \
  --output /PRIVATE/filings-delivery-NEW
```

The new directory is owner-only. It contains the access/archive template,
bootstrap-independent stopped runtime reconciliation assembly, environment API
payloads, disabled repository flags and protected bindings. Do not publish its
contents. The boundary documents must match the approved deployed runtime maximums;
examples use synthetic resources and are never production inputs. Account/contact
inputs cannot override operational settings in tracked `config.prod.json`.

## Separately authorized installation

1. Disable future old delivery before publishing anything; let active handoffs
   finish and drain obsolete queued or approval-waiting runs. Flags do not cancel jobs.
2. Publish the reviewed replacement with both flags disabled. Require successful
   hosted ARM64 validation and review its exact artifact/source parity.
3. Review/install `finbot-filings-delivery-access` through the administrator path.
   It owns only the archive, planner/infrastructure caller, constrained executor,
   maximum runtime boundaries and extra metadata/archive policy on the existing
   application role. The service pipeline cannot deploy or edit this stack.
4. Explicitly authorize the initial stopped baseline reconciliation: capture
   revision/count/image, prove observed tasks STOPPED with the existing helper,
   review/apply state then runtime from the installation assembly, verify current
   settings, role boundaries and retained task policy, and restore the reviewed
   compatible application/count. Shared bootstrap and unrelated resources stay separate.
5. Create/update `production-plan`, `production`, `production-infrastructure` from
   the generated payloads. Each has exactly one main-only branch policy and no
   administrator bypass. Infrastructure requires owner review. Verify immutable
   OIDC subjects; preserve the existing application's exact production subject.
6. Set `AWS_REGION` in all three environments. Put the same `FILINGS_BINDINGS_JSON`
   in all three as a protected secret. Put `PLAN_ROLE_ARN` and
   `FILINGS_PRIVATE_CONFIG_JSON` only in `production-plan`. Put environment-specific
   `APPLY_ROLE_ARN` in production and production-infrastructure, using the existing
   application role for production and the new infrastructure caller for review.
7. Seed the current verified release through installer-only `scripts.deliver seed`.
   Review a private attestation pinned to the snapshot/digest and original image ID,
   source comparison evidence and checkpoint-reader compatibility. This is explicitly
   a verified deployed seed, not invented original CI provenance. Seed after all
   reviewed identity/template changes so the complete signature matches live state.
8. Prove environment/access/provider boundaries and rollback compatibility under
   the approved rollout. Keep `automatic_application_enabled=false` until a genuine
   immutable `authorization/` proof pins the exact installed access fingerprint and
   every required success/denial check. Initial releases route to infrastructure
   review. Neither delivery role can write this authorization prefix.
9. Remove the obsolete `FINBOT_BASELINE_TASK_DEFINITION` GitHub variable deliberately
   after successful output discovery. The new workflows never read it or fall back.
   Other old public target variables are retired in favor of protected bindings.
10. Enable both flags only within the separately reviewed activation scope, verify
    the first exact release and retire the old path. A live rollback exercise,
    initial activation or message test still needs its own explicit scope.

`production-environment.json`, `production-branch-policy.json` and the generated
three-environment payloads are proposed API bodies; editing them changes no live
settings. `repository-variables.env` is deliberately disabled. Routine deployment
never re-runs installation commands, edits baseline variables or builds locally.

## Daily operation

Push main. Inspect the safe plan/result in Actions. Choose a retained release ID
in **Roll back application** for compatible code rollback. Use **Production delivery**
with a successful current-main CI run only for an intermediate retry; expired builds
require a new current-main validation run. Current workflows never consume PR builds.

For emergency maintenance, set `FINBOT_DELIVERY_ENABLED=false`, drain active and
pending release work, then follow the authorized recovery runbook. Disabling a
flag does not stop ingestion or cancel a handoff. Paused services remain paused;
no normal or rollback workflow accepts an activation input.
