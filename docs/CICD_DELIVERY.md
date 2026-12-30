# Delivery automation

**Discovery delivery restored · 2026-12-29.** Both delivery switches are enabled.
The v3 authorization links the original v2 proof to the discovery
[qualification](https://github.com/ilancooke/finbot-discovery/actions/runs/52647712535).
The [controlled run](https://github.com/ilancooke/finbot-discovery/actions/runs/52664973387)
published the tested image and found no runtime change. Keep the historical
evidence referenced by the [rename runbook](REPOSITORY_RENAME.md).

**Deploy Guard retirement — 2026-12-28:** all three service cutovers are complete.
The GitHub App, two dedicated AWS stacks, webhook table and pinned host ZIP version
are removed; App-only source was retired from workspace tooling. The dedicated
secret has 30-day recovery until 2027-01-27 17:13:51.395 UTC; restoring it cannot
restore the App. Audit logs retain 30-day event retention, owner `ilancooke`, group
review 2027-01-27; group deletion requires separate authorization. Service resources,
shared release storage/tooling, historical authorization/qualification objects and
release receipts remain. Current proof validation still needs those old evidence
objects. Routine delivery and recovery use the installed owner-reviewed-main policy.

**Simplification Step 6 policy installed (2026-12-28).** Schema-2 `owner-reviewed-main-v1`
authorization and actual-target routing were installed before the rename. Both flags were enabled and
filings' three Deploy Guard rules are removed. See the
[cutover evidence and recovery guide](CICD_POLICY_TRANSITION.md). The owner trusts
code merged to main, including pipeline code; this provides no independent review
of malicious merged tooling. Permissions, immutable evidence, infrastructure owner
review and singleton recovery remain. No new service or IAM grant is introduced.

Pre-rename status (2026-12-28): Phase 4 installation, constrained infrastructure
migration and actual restricted application-role qualification are complete.
Automatic application delivery was enabled at qualification. Routine application changes require a
main push and watching Actions; supported infrastructure changes require the owner
approval shown by the coordinator. Pipeline code accepted into main is trusted;
a tooling filename does not require another approval.

The original production image was verified and retained as the compatible seed.
Migration [52201402122](https://github.com/ilancooke/finbot-discovery/actions/runs/52201402122)
and same-image qualification
[52202908652](https://github.com/ilancooke/finbot-discovery/actions/runs/52202908652)
passed with original settings, resource identities and intended count preserved.
Normal main-push acceptance
[52204288809](https://github.com/ilancooke/finbot-discovery/actions/runs/52204288809)
then passed CI, publication, planning and application apply without manual approval.
Its route was `application / tested_image_only`; no CloudFormation update occurred.
The state and runtime stacks use the constrained executor without bootstrap-version parameters.
The qualification exercised actual permission denials and conditional pointer
writes. Installer-owned immutable authorization is bound by exact version, hash
and access fingerprint in all three protected environments. Infrastructure retains
owner review; routine application delivery has no manual reviewer.

The phase-0 observations and local implementation records below are historical.
They describe the original rollout prerequisites; installation is now complete.
Private configuration, templates and detailed evidence remain outside Git.

## Phase-0 verified baseline (historical)

Runtime: ECS/Fargate ARM64.

The service was running one healthy task at revision 42, against CDK baseline revision 41. Their task configurations matched except for the image. The current application source matches main; the image-building commit differs only in subsequent deployment settings. Source retries are enabled, and the saved fixed ingestion cutoff is unchanged.

The current running image/task is the pre-migration rollback seed. Older images that cannot read source-retry checkpoint metadata are excluded. The existing application release identity has no CloudFormation deployment rights; retain that separation.

These are dated observations, not constants to put into a deployment workflow.
Exact artifact locations, object versions, checksums, task/alias identities,
configuration fingerprints and inspection receipts are kept in the private
workspace phase-0 inventory outside Git. No source ZIP or secret/configuration
contents were exported. No production rollback or message test was performed.
The seed was revalidated and archived during Phase 4 before the first coordinator release.

## Release boundary

Only a tested ingestion image change with the same task configuration and the existing singleton handoff. Preserve the intended count; an already paused service remains paused.

One mixed code/infrastructure push takes one ordered, approval-gated release path.
No-op changes avoid deployment. Unknown/unsupported differences block; stale plans,
wrong checksums/identities, unexplained drift and incompatible rollback targets
block mutation until investigated and replanned. Filename filters alone cannot
authorize deployment.

For a documentation-only merge, hosted CI still validates and builds an image.
The planner checks source/build paths against the successful release's commit;
when those inputs are unchanged, it retains the verified production image. It
then compares the actual state/runtime targets. An unchanged target selects
`noop` and skips apply, preserving the running task, image and release pointer.
The unused CI image does not cause a deployment. Mixed documentation/source or
infrastructure changes follow the normal target classification and approval rules.

Use an exact tested artifact, preserve deployed operational state and history,
and verify the actual deployed identity and health. Rollback uses current workflow
code and a verified compatible retained application artifact, while preserving
current settings. Storage rollback and historical replay are separate operations.

## Reviewable setup specification

[`infra/delivery/phase0-setup.json`](../infra/delivery/phase0-setup.json) contains
proposed GitHub environment API bodies, the main-only branch rule, exact immutable
OIDC subjects, role capabilities, approval/blocking rules and activation conditions.
It is not an executable IAM/CloudFormation template and no current workflow reads
it. Actual access/archive infrastructure and workflow integration belong to this
package's implementation phase.

The proposed identities are plan, automatic application and reviewer-gated
infrastructure, each with a distinct environment subject. The infrastructure gate
has an explicit reviewer and administrator bypass disabled. The application path
cannot assume generic bootstrap roles, alter IAM/operational configuration, or
execute privileged existing change sets. For Lambda, routine updates must explicitly
use a constrained application execution role; omitting it must not reuse the
stack's current privileged role. Restricting PassRole alone is insufficient.

Keep production configuration/templates/detailed diffs private, including failure
output. Public CI uses synthetic settings; public summaries use allowlisted fields.
The planner must not read provider credentials or mutate business/runtime state.
Candidate archive writes are limited to the package's private candidate prefix.

## Implementation and activation

Run the package's documented offline compile, full tests and distribution build
checks for changes to these specifications. Keep target-native artifact execution
in hosted CI. The new security-contract tests validate the proposed setup's
boundaries; they do not claim live IAM enforcement or activate standing authority.

Before enabling automation: prepare/review the actual package-owned roles and
archive, prove the effective access boundaries, seed the verified rollback artifact,
recheck private settings and deploy through the separately authorized migration.
Preserve the existing service, subscriptions and operational state throughout.

## Phase 3 implementation (2026-12-27)

The package-owned replacement was implemented and checked locally before its
separately authorized Phase 4 installation. The phase-0 observations and setup
specification above remain dated evidence. Installation and qualification are now
complete. The replacement requires both `FINBOT_DELIVERY_ENABLED=true` and
`FILINGS_DELIVERY_V2_ENABLED=true`. Closing these flags prevents
new coordinator work but does not stop ingestion or cancel an active handoff.

### Release path

The owner-gated **Qualify restricted application delivery** workflow is a one-time
installation check. While automatic mode is disabled, it redeploys the same verified
image through the actual application identity, checks effective permission denials
and conditional journal writes, and verifies the singleton count and settings were
preserved. Its successful evidence does not itself enable automation; the installer
must verify actual GitHub/provider gates before writing authorization. The historical
App gate belonged to the original policy; the current policy records its removal.
It does not perform a rollback or business replay and refuses post-activation use.

`ci.yml` keeps the credential-free application/CDK/workflow checks and hosted native
ARM64 image lifecycle/heartbeat-volume validation. It exports the tested image once,
with source/run/attempt, image config ID, tar checksum, architecture and explicit
checkpoint compatibility evidence. The CI tar/manifest has 14-day retention.

`infra.yml` is the one coordinator and concurrency owner. It supports a local CI
call and exact current-main retry. It verifies tar/provenance, loads and publishes
that exact image, verifies ECR's config ID and resolves its immutable digest. It never
builds a production image. Publishing an otherwise unused image during no-op or
infrastructure-only validation is allowed; only the selected verified digest deploys.

Protected planning checks exact GitHub main/environment gates, account, installed
access, drift and a known durable baseline. It resolves the changing baseline from
CloudFormation outputs directly. Source paths only select
whether the tested new image or retained current image is needed. Actual target
resource/configuration changes decide the route; a tooling filename never adds an
approval. Unchanged targets are no-ops. For
infrastructure-only/no-code changes it keeps the verified current image. Mixed
changes select the exact tested compatible image and one reviewed assembly.

The plan pins complete state/runtime templates, physical identities, stack/output
state, actual task revision/configuration/intended count, current image, effective
access fingerprint, protected bindings, target digest and private assembly checksum/
object version. Apply rechecks these and main immediately before handoff. Changed
or stale inputs block; approval does not permit silent re-synthesis/replanning.

The service guard accepts ECS's documented circuit-breaker response defaults
(`resetOnHealthyTask=true`, bounded-percent threshold 50) when omitted from the
template. It still rejects changed or unknown controls and pins the complete
observed deployment configuration in the release snapshot. This does not update
the live service settings.

Access verification fingerprints CDK's own infrastructure overflow managed policy,
including its default-version document, and rejects unrelated managed attachments.
CloudFormation reports the access stack's one extra inline metadata policy on the
existing release role as aggregate role drift. Only that named policy addition is
accepted, with its complete actual IAM document pinned in the access fingerprint
and checked again. CloudFormation's aggregate rendering omits some S3 conditions;
IAM supplies the authoritative document. Trust, boundary, policy removals and
unrelated changes block.

Production planning preserves the installed `AWS::CDK::Metadata.Analytics` value.
CDK includes the synthesizer's Python runtime in this non-operational telemetry,
so workstation and hosted Linux values differ. Metadata inventory or unknown fields
still block; application, IAM and operational resource comparisons remain strict.
The private reviewed assembly contains the preserved value. Failed planning also
retains its complete target in the private diagnostic for operator investigation.

Application-only changes use the existing restricted ECS/ECR identity after genuine
access proof. Supported infrastructure/configuration or mixed changes use `production-infrastructure`
and an explicit own-stack CloudFormation executor; omitting it or supplying another
executor is denied. Image-only delivery does not call CloudFormation or introduce
hotswap drift. The intentionally independent application revision/count is verified
against CDK's current baseline and declared service settings.

The infrastructure sequence is observed STOPPED → state → runtime → observed
STOPPED → verify new baseline → settle revision at zero → restore captured count →
exact digest/HEALTHY/configuration verification. The new CF-created baseline task is
used directly, avoiding a redundant task revision and nested recovery deadlines.
The existing `release.py` handoff/restoration is retained for application releases.
An already paused service stays paused; no workflow requests first activation.

### Supported changes and recovery boundaries

Supported reviewed changes include task CPU/memory and permitted operational
environment settings, own task/execution inline policies within installer-owned
maximum boundaries, alarm thresholds/action enablement and new default-named alarms,
log/queue retention increases and backup-preserving settings. Preserve all existing
logical IDs, physical data/network identity, exports and retained state. The initial
boundary/task-retention/bootstrap-rule reconciliation belongs to installation.

New/replaced/deleted data/network/access resources, changed exports, subscriptions,
cutoff/contact/data destinations, source-retry activation, runtime/platform/health
contract upgrades and other unsupported changes block before interruption and need
a separately reviewed migration. Delivery cannot expand its own authority or modify
the maximum boundaries/shared bootstrap. This deliberately bounded executor does
not promise arbitrary CloudFormation template changes through one click.

On partial failure, re-quiesce and inspect actual stable templates, physical resource
identity and task configuration. Restore the previous application/count only after
compatibility proof. Otherwise leave paused, preserving the successful state change
and private recovery checkpoint. If task visibility or pause/restoration cannot be
proved, report `failed_pause_unverified` rather than claiming the service is stopped. No storage reversal, checkpoint deletion, business
replay, queue redrive, SEC/Yahoo check, test notification or paid operation occurs.
Forced runner termination remains an operational limit, not a success claim.

### Retained evidence and rollback

A package-owned private, versioned, SSE-S3 archive requires TLS, explicit encryption
and conditional create-only evidence writes. It retains all releases/checkpoints initially,
with no automatic expiration or deletion grant. Complete assemblies/configuration/
errors remain private. Public summaries contain only fixed result/reason codes,
source/release IDs, route, resource types and recovery outcome; detailed exceptions
are captured privately on failure. GitHub receives only the tested CI image/manifest,
never a production assembly or raw diff. Checkpoints precede every mutation, are
mode 600 locally and are durably archived under opaque diagnostic keys.

A successful release stores its exact reviewed assembly/bundle and writes the verified
receipt last. Partial archives are not rollback candidates. `rollback.yml` selects a
retained successful release ID and calls the same current-main coordinator. It uses
the retained compatible ECR digest with current infrastructure/settings, not an old
full stack or expired CI tar. Configuration/checkpoint compatibility mismatches block.
The installer must seed the verified current source-retry-compatible baseline first.

### Permissions and drift coverage

`infra/cdk/delivery_access.py` is separately administered. It adds planner and gated
infrastructure identities, preserves the existing application identity, and attaches
only needed metadata/archive permissions to that existing role. Runtime maximum
boundaries are installer-reviewed and unchanged by delivery. Exact immutable OIDC
subjects, main-only environments and no administrator bypass are mandatory. The
application has no infrastructure deployment authority; the infrastructure caller
can pass only the constrained executor or the two existing ECS task roles.

The source-based SDK action catalogue was generated with `iam-policy-autopilot 0.5.0`;
raw baseline output stays private. Policies grant a narrowed subset, not dependent
false positives (for example repository creation or KMS/object ACL changes).
Provider capabilities are checked separately with CloudFormation `DescribeType`.
A reproducible catalogue command, with private account/region inputs, is:

```bash
DISABLE_IAM_POLICY_AUTOPILOT_TELEMETRY=true uvx iam-policy-autopilot@latest generate-policies \
  /ABS/finbot-discovery/scripts/release.py /ABS/finbot-discovery/scripts/deliver.py \
  /ABS/finbot-discovery/scripts/delivery_aws.py /ABS/finbot-discovery/scripts/release_history.py --account ACCOUNT --region REGION \
  --service-hints ecs ecr cloudformation s3 iam sts sns sqs --pretty
```

Drift checks exclude only the intentionally separate ECS service revision/count;
explicit service checks still verify network, platform, controller, deployment and
attachment settings, exact baseline task configuration and intended state. Unsupported
IAM inline and SNS/SQS resource-policy drift is independently compared with the
resolved declared policies. OIDC metadata is checked independently. CF provider
functions, roles and networking remain frozen/read-checked. Required EC2 and some
log/CF metadata APIs cannot be scoped to individual resources and reveal account
metadata; no raw business object/message/table read permissions are added.

Access Analyzer validation of the six synthetic policies reported no errors or
security warnings. Four general warnings identify intentionally literal `*` values
for the HTTP `If-None-Match: *` create-only condition (three archive writers and the
task boundary). `StringEquals` is intentional; changing it to wildcard matching
would weaken this check. The bucket independently requires the exact header.
This is policy validation, not proof of effective permissions or provider execution.
Phase 4 separately proved effective permissions through the actual restricted role;
automatic mode now requires the installed immutable authorization proof.

### Installation and validation

Use the single offline [setup entry point](../infra/github/README.md) to prepare
access/archive assets, the stopped runtime reconciliation assembly, environment
payloads and disabled bindings. Refresh production inventory and review the actual
application/settings diff before the separately authorized rollout. Drain old jobs,
install without a self-privilege path, preserve activation/count/settings, seed and
prove access, deliberately retire the legacy baseline variable, then enable flags.

Run the repository's full application tests/compile/distribution checks, independent
CDK suite, strict synthetic no-lookup synthesis and pinned actionlint. Hosted ARM64
Docker execution stays in hosted CI; no local Docker or live runtime operation is
part of routine offline validation. [DEPLOYMENT](DEPLOYMENT.md) owns daily operation
and exceptional recovery; [DELIVERY_HISTORY](DELIVERY_HISTORY.md) preserves the prior
manual workflow evidence.

Retry selection preserves the actual validation attempt on GitHub failed-job reruns.
The CI caller passes its original `needs.validate.outputs.image_artifact`; manual
retry looks backward only past attempts without a validation job, stopping at the
most recent executed validation. A failed/skipped newer validation never falls back
to an older success. Expired/missing artifacts require fresh current-main validation.
See the [GitHub workflow-job API](https://docs.github.com/en/rest/actions/workflow-jobs)
for per-attempt job listing.

## Phase 3.5 release controls

The seed creates a versioned `current.json` pointing to its verified receipt.
Planning reads the pointer and checks the receipt checksum and live signature
without listing historical releases. Only deployment roles can advance this
key with the previously observed ETag and `If-Match`. The planner cannot.
Immutable objects keep conditional creation, encryption and retention.
An intent binds the candidate version and prior pointer before mutation.
The verified receipt closes the evidence bundle before the pointer advances.
A retry accepts existing evidence only when its bytes match.

A completed rollback may change timestamps and revision tokens. The recovery
comparison still checks stack identity, executor, application, configuration,
permissions and trigger or service state. Active updates, failed rollbacks and
incompatible releases block. Keep runtime health checks and access fingerprint
verification in each job. The retained schema-2 parent proof keeps `pointer_scope_verified`
and every applicable real permission/health check, with pinned original qualification
and new policy evidence. It rejects the old proof and an affirmative independent-
protection claim. Filings' original qualification leaves provider/GitHub checks false;
its separate administrator evidence retains the provider catalogue/migration proof.
The transition helper revalidates those plus fresh gates, preserving original bytes.
The synthetic example contains no affirmative checks and cannot enable automation.

The original Phase 4 activation installed App rules and an externally pinned tooling
revision. Step 6 removed only filings' three App rules and installed coherent new
proof/bindings with delivery closed, preserving main-only/no-bypass controls and
exact infrastructure owner review. Do not reinstall or repin the App using
historical setup/activation scripts. Step 8 subsequently retired the App and host.
Direct scoped CloudFormation updates preserve the executor restriction. Review
the private candidate diff for supported infrastructure changes before approving.
