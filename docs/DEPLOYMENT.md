# Deployment and recovery

Use [routine delivery](#github-application-delivery-and-activation) for main pushes,
[recovery](#exceptional-infrastructure-migrations-and-release-recovery) for a
failed handoff and [release retry](#release-retry-and-evidence-repair) for
receipt repair. The installed schema-3 authorization links the discovery identity
and fresh qualification to the original schema-2 proof. Retain both generations.

Use [README](../README.md) for local commands/settings,
[ARCHITECTURE](ARCHITECTURE.md) for durable contracts and
[DECISIONS](DECISIONS.md) for policy rationale. Commands that deploy, publish, seed,
launch, change alarms or delete diagnostic fixtures affect real systems; execute
only for the reviewed target and authorized operation. Offline validation does
not itself activate a service. Historical plans and deployment chronology remain
recoverable in Git.

## Deployment ownership

CDK defines the package-owned state/runtime stacks. The installed delivery pipeline
applies supported changes through a separate approval gate; shared bootstrap and
delivery-access installation remain separately administered. GitHub builds/tests/
delivers application images through scoped OIDC. The service is a
background worker with outbound SEC/Yahoo access and no inbound API.

| Owner | Responsibility |
| --- | --- |
| `CDKToolkit` | Shared deployment asset bucket/repository, five roles and bootstrap version |
| State stack | Raw S3, four tables/indexes, Filings SNS, failed-work SQS, application ECR |
| Runtime stack | Network, cluster/service, baseline task definition, roles, logs and alarms |
| GitHub release | Tested digest-pinned application revisions and approved ordered state/runtime updates |
| Operator | Infrastructure approval, installation, company inputs, initial readiness and exceptional migrations |

Task role accesses application data; execution role pulls images/writes logs;
application role publishes images/updates this service and cannot deploy infrastructure,
mutate IAM/data or launch standalone tasks. Infrastructure uses a distinct gated
caller and constrained CloudFormation executor; neither can edit delivery access. Bootstrap assets are separate from
application artifact storage/ECR. Baseline and application revisions have different
owners. Delivery reads the current CloudFormation baseline output every time; no
GitHub baseline variable is used.

## GitHub application delivery and activation

Owner review before merging to main covers deployment tooling as well as application
code. Supported infrastructure changes require a separate owner review of the private
plan. Unsupported changes block. Both
`FINBOT_DELIVERY_ENABLED` and `FILINGS_DELIVERY_V2_ENABLED` are true. Either switch alone can block new coordinator work. Neither flag stops ingestion or cancels
an active handoff. Fresh setup payloads default off and are not routine inputs.

For routine delivery, push a change to main and watch `CI`.

1. Credential-free application/CDK/workflow checks build and exercise one ARM64 image.
2. `infra.yml`, the only production coordinator, transfers that exact run/attempt's
   tar, verifies its checksum and image ID, and resolves its immutable ECR digest.
3. Protected planning discovers `BaselineTaskDefinitionArn` from the runtime stack,
   verifies drift and the retained baseline, and synthesizes a private assembly.
4. Image-only changes use the existing scoped application role once effective
   access has been proven. Supported infrastructure,
   operational or mixed changes show a safe summary and wait for approval in
   `production-infrastructure`. Tooling filenames alone do not require approval;
   actual unknown/unsupported targets block before interruption. Documentation-only
   changes with no intended runtime difference do not restart the worker.
5. The pipeline rechecks the exact candidate, main, access and deployed state.
   It deploys, verifies identity/health/intended count, and archives a success receipt.

One concurrency group covers publishing, planning, approval, application,
state/runtime updates and rollback. Active handoffs are not cancelled. A newer
main commit invalidates an ordinary pending approval; there is no silent replan.
After a handoff starts, finish or recover it even if main advances.

For infrastructure work, the pipeline captures the prior revision/count/image and
configuration, proves every observed task STOPPED, applies state then runtime with
an explicit constrained CloudFormation executor, rediscovers the baseline output,
settles the reviewed revision at zero and separately restores the captured count.
An intentionally paused service stays paused. Application changes reuse the existing
`release.py` stop/wait/start and bounded restoration. No image is rebuilt after review.

Use GitHub Actions **Production delivery → Run workflow** with a successful
current-main CI run to retry an intermediate release. The latest validation attempt
must have passed; a failure later in delivery does not invalidate that tested build.
Image artifacts expire after 14 days. Rebuild current main if an intermediate artifact
has expired; never substitute another run or an unverified image.

Use **Roll back application → Run workflow** and enter a retained successful
release ID to roll back. Current tooling selects its retained compatible ECR digest,
preserves current infrastructure/settings/count and uses the same coordinator.
Rollback does not depend on the old CI tar. Current configuration and checkpoint
compatibility must match; old pre-filter, pre-FilingReady or pre-source-retry images
are excluded. Do not select a raw digest or rerun obsolete workflow code.

The pipeline never activates a stopped service. Initial activation requires separate
readiness approval and an explicitly authorized operator operation. Keep
`activation_approved` in protected bindings at the already reviewed value; setting
it true permits replacing an active worker, not starting a paused one. The direct
`release.py` operator interface remains available only for separately reviewed
activation/emergency recovery. Normal delivery does not use its legacy `--github`
wrapper or the old copied baseline variable.

Health verification reads metadata and exact task/container digest/HEALTHY status.
It does not fetch SEC/Yahoo data, inspect business records, replay filings, send
messages, run the finite cloud diagnostic or prove downstream delivery/financial
accuracy. Normal enabled ingestion resumes under the existing service authorization.
The handoff still incurs downtime and the 150-second SEC startup quiet period;
ECS API observations do not provide formal distributed exclusion. Forced runner
termination can prevent cleanup, so preserve and inspect the private checkpoints.

## Exceptional infrastructure migrations and release recovery

Routine supported infrastructure updates use the approved pipeline above. New or
replaced state/network/access resources, changed exports, subscriptions, cutoffs,
source-retry activation, destructive/schema changes and runtime upgrades remain
separate reviewed migrations. Unsupported changes are blocked before stopping ECS.
Do not bypass a blocked plan by changing private settings or selecting an old image.

Before authorized manual maintenance, pause both delivery paths, drain active jobs
and obsolete approval-waiting runs, then capture the current revision/count/digest.
Use the existing quiescence helper to prove every observed task STOPPED. Review the
current stack outputs and compatible image/configuration; a historical ARN is not a
fallback. Direct CDK/operator commands in the provisioning and recovery references
are exceptional procedures, not routine deployment steps. Never reapply a saved
old complete stack to roll back application code.

| Result | Recovery |
| --- | --- |
| `verified_running` / `verified_paused` | Exact digest and intended count verified; retained receipt written last |
| `failed_restored` | Previous application restored only after compatibility proof; release remains failed |
| `failed_paused` | Partial infrastructure/configuration cannot be proven compatible; keep paused and review private checkpoint |
| `failed_pause_unverified` / `failed_restore_unverified` / missing checkpoint | Pause delivery, prove STOPPED, inspect exact resources and events; restore only after explicit compatibility review |
| stale/changed baseline or access | Prepare a fresh current-main plan; previous approval cannot authorize it |
| runtime changed but no completion receipt | Inspect exact state and adopt a new verified baseline through the separately administered seed process |

Each mutation is preceded by an owner-only local checkpoint and immutable private
archive checkpoint. Raw exceptions, production assemblies and configuration remain
private, including failures; public output contains fixed reasons and a diagnostic ID.
The coordinator does not reverse a successful state change, delete evidence or launch
an old image after unverified quiescence. A failed CloudFormation operation may have
rolled back normally; recovery still verifies its resulting resources. Terminal or
unknown stack states remain paused. API polls and restoration have finite deadlines;
normal workflow timeouts and forced runner loss remain recovery limitations.

Do not reset checkpoints, delete raw objects, purge queues or resend notifications
to repair a deployment. Existing targeted recovery runbooks retain their own explicit
operation scopes. Historical application workflow instructions are preserved in
[DELIVERY_HISTORY](https://github.com/ilancooke/finbot-discovery/blob/1960becf85c68fa8eaf1160267e4dcb0c3ae0add/docs/DELIVERY_HISTORY.md); their old dispatch inputs are retired.

## Release retry and evidence repair

Use **Re-run failed jobs** for a temporary failure. The original build and
prepared plan keep their own IDs. For a fresh plan, open
**Actions → Production delivery → Run workflow** (`infra.yml`) on main.
Supply only `ci_run` from the current main push. If the latest actual validation failed or its artifact
expired, rerun all CI jobs on current main. A changed plan needs fresh review.

When AWS completes a rollback and the prior configuration, permissions and
health still match the receipt, push the correction normally. If AWS completed
the intended deployment but the archive write failed, retry the failed job.
For reviewed repair, use the same workflow with only `recover_release` set to
the original **plan release ID**. Inspect the preview and private
`candidates/<id>/changes.diff`, then approve the infrastructure job. It can
complete evidence for an exact, previously started deployment without updating
the runtime. Wrong settings, changed permissions, unknown releases or uncertain
health require investigation. Never use repair to adopt unexplained changes.

Rollback remains a separate action for restoring compatible retained code.

## Release controls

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

## Configuration and offline validation

Application setup is in [README](../README.md#install-and-validate). Install the
independent pinned CDK toolchain with Python 3.12+ and Node 24:

```bash
python3.12 -m venv infra/cdk/.venv
infra/cdk/.venv/bin/python -m pip install -r infra/cdk/requirements-dev.txt
npm ci --ignore-scripts --no-audit --no-fund
infra/cdk/.venv/bin/python -m pytest -q infra/cdk/tests
npm run synth -- --no-lookups
```

Default synthesis uses the dummy pair `infra/cdk/config.example.json` and
`infra/cdk/config.private.example.json`; never deploy those inputs. They mirror
the production public/private structure, with fictitious account, contacts,
GitHub subject, and image digest. The example environment is named `example`.
Production settings (including the approved image digest and live cutoff) are
tracked in `infra/cdk/config.prod.json`. Copy `infra/cdk/config.private.example.json`
to ignored `infra/cdk/config.local.json` and supply the real account and contact
details. The private file permits only `account`, `sec_user_agent`, and optional
`alarm_email`; it cannot override tracked deployment settings. Existing local
files containing all settings must be split before using this configuration.

From the repository root, select both files explicitly:

```bash
export FINBOT_INFRA_CONFIG="$PWD/infra/cdk/config.prod.json"
export FINBOT_INFRA_PRIVATE_CONFIG="$PWD/infra/cdk/config.local.json"
```

Both files are JSON inputs, not `cdk -c` context. Unset both variables for the
default offline fixture synthesis. Real private input is read only when explicitly
selected; missing or invalid private input fails. Keep account/contact values out
of new public configuration. Existing historical account references elsewhere in
the repository remain unchanged by this configuration split.
On restricted macOS use `JSII_RUNTIME_PACKAGE_CACHE=/private/tmp/finbot-jsii`.
Strict synthesis is credential-free with no AWS lookups. Run the pinned local
schema/policy checks in [infra/validation](../infra/validation/README.md).

| Input | Meaning/default |
| --- | --- |
| `account`, `region`, `prefix`, `environment` | Explicit target/names; environment identifies metrics |
| `sec_user_agent` | Identifying contact in ignored local configuration |
| `github_subject` | Exact protected production-environment OIDC subject |
| `github_oidc_provider_arn` | Optional existing provider to import |
| `image_digest` | Validated Linux ARM64 ECR `sha256:...` digest |
| `cpu`, `memory_mib` | Initially 512/1024; supported Fargate combinations |
| `calendar_provider` | `yahoo` or default unavailable `placeholder` |
| `calendar_lookahead_days` | 30 inclusive dates; validated 3–360 |
| `calendar_full_refresh_seconds`, `calendar_near_term_refresh_seconds` | 86400 / 0 after completion |
| `yahoo_cache_dir` | Private writable `/tmp/finbot-yahoo` |
| `live_ingestion_start_at` | Fixed inclusive `2026-10-06T04:00:00Z` |
| `alarm_email`, `alarm_action_arn` | Mutually exclusive managed email/existing topic |
| `monitoring_enabled` | Notification actions; default false, independent of ingestion |
| `sec_error_threshold`, `publish_error_threshold` | Initially 10 / 3 per minute |
| `discovery_latency_alarm_enabled` | Default false; explicitly opt in when latency becomes an operational commitment |
| `discovery_latency_ms`, `failed_work_age_seconds` | Initially 60000 / 300; latency threshold applies only when its alarm is enabled |

Read the actual GitHub OIDC subject before configuring trust:

```bash
gh api repos/ilancooke/finbot-discovery/actions/oidc/customization/sub
```

Append `:environment:production` to the returned prefix, including permanent IDs
when immutable subjects are enabled. `use_default=true` does not imply name-only
subjects. Expected GitHub subject after the rename (verify IAM separately):
`repo:ilancooke@8453151/finbot-discovery@1341430877:environment:production`.
Trust also requires `aud=sts.amazonaws.com`. Protect production with the main-only
environment branch policy. Routine delivery has no required reviewer or wait timer
(ADR 025). No static AWS keys belong in variables/images.

Supported VPC: two public subnets (region suffixes a/b), public task IP, HTTPS-only
egress, no ingress/NAT/load balancer. Verify target AZ availability; private egress
needs reviewed changes. Retain data/images, stack termination protection, S3
conditional writes/versioning, DynamoDB on-demand/PITR/deletion protection, 14-day
SSE-SQS failed-work retention and 30-day logs. ECR tags are immutable; preserve
rollback images. Encryption follows [ADR 010](DECISIONS.md#adr-010). RETAIN does
not make construct renaming/resource replacement safe.

## Provision a new environment

1. Confirm operator AWS identity/account/region. Keep delivery/activation flags
   false until configuration and readiness are reviewed.
2. Review [bootstrap](../infra/bootstrap/README.md) and the customized template.
   Bootstrap is a separate shared account/region operation:

   ```bash
   npm run cdk -- bootstrap aws://ACCOUNT/REGION \
     --template infra/bootstrap/bootstrap-template.yaml \
     --profile default --termination-protection \
     --cloudformation-execution-policies arn:aws:iam::aws:policy/AdministratorAccess
   ```

   Always pass the saved template: version 32, qualifier `hnb659fds`, variant
   `Finbot: SSE-S3 v1`. CLI upgrades need upstream comparison.
3. Configure/synthesize/review state, then deploy it:

   ```bash
   npm run cdk -- diff PREFIX-ENV-state --method template --profile default --no-lookups
   npm run cdk -- deploy PREFIX-ENV-state --exclusively --profile default
   ```

4. Build/test the Linux ARM64 image using the [hosted-CI AWS image pipeline](../README.md#aws-fargate-image-pipeline).
   Publish an immutable tag to application ECR with `--provenance=false` for the
   single-platform manifest; record registry digest and scan findings.
5. Save the digest in tracked production config, review/deploy runtime using the same pattern.
   Runtime CDK leaves desired zero. Record outputs and actual stopped task state.
6. Configure GitHub via [infra/github](#installation-reference), company inputs,
   diagnostics/notifications and readiness before activation.

State exports are strong cross-stack references; removal requires deliberate
migration. No hotswap/express bypass. UID/GID 10001, read-only root and declared
`/tmp` volume must retain writable permissions in ECS. No shared-data mount or
production test shim is used.

## Company universe

[PRODUCTION_UNIVERSE](PRODUCTION_UNIVERSE.md) records the reviewed scope.
`infra/seed/companies.prod.json` is the consolidated input for all 248 reviewed
companies. Append newly reviewed company records to this file, then run:

```bash
.venv/bin/python scripts/load_companies.py --profile default
```

This works with an empty or populated table: missing CIKs are conditionally
inserted; existing CIKs are skipped successfully. It never overwrites existing
names/symbols, re-enables disabled companies or removes records absent from the
file. The runtime reads DynamoDB, not the file. Review ticker/CIK/name identities
against SEC before appending; the loader does not resolve them or call providers.

For a read-only preview, append `--dry-run`. `--companies-file PATH` selects a
reviewed alternate input; all rows must target one explicit table ARN. The loader
uses its region and checks the active AWS account against its account before
accessing DynamoDB. Use normal operator credentials with STS GetCallerIdentity,
DynamoDB GetItem and conditional PutItem access to that table. No ingestion-role
or infrastructure permission changes are needed.

The complete input is validated before opening clients; identical duplicate CIK
records collapse, and conflicting duplicates or ambiguous ticker mappings reject
the input. Each CIK is strongly read first. Conditional creation handles concurrent
writers/lost acknowledgments by strongly rereading and reporting a skip. Existing
record differences are listed by field name in `existing_differences`; this command
is additive and does not reconcile changes to existing configuration.

JSON output includes `status`, `requested`, `inserted`, `skipped`, `would_insert`,
`duplicates_in_file` and `existing_differences`. Existing rows are a successful
outcome. Malformed inputs, wrong-account credentials and actual AWS failures exit
nonzero; failures retain completed progress counts without exposing raw SDK errors.
Loads are per record, not an all-or-nothing transaction. If interrupted or failed,
resolve the underlying error and rerun the same command: earlier inserts are now
skipped. There is no transaction-token window or 100-record transaction limit in
the loader. No service restart or image rebuild is required for this local tool.

The underlying file retains its create-only DynamoDB transaction format, but do
not submit the full file directly to `transact-write-items` for routine additions;
the consolidated input exceeds that API's 100-action limit, and an existing row
also rejects a transaction. The loader ignores its top-level token and processes
records individually. Do not delete rows
or remove the conditional protection to make a load succeed.

For an independent enabled-universe count (GSI propagation may lag):

```bash
aws dynamodb query --table-name finbot-prod-companies --index-name EnabledCompanies \
  --key-condition-expression 'enabled_marker = :enabled' \
  --expression-attribute-values '{":enabled":{"S":"ENABLED"}}' --select COUNT \
  --profile default --region us-east-1 --output json --no-cli-pager
```

The historical initial scope was 50, expanding to 72 on October 15 and 92 on
October 26. The December 4 reviewed seed and verified enabled index contain
248 companies. Do not request strong GSI consistency; allow propagation and
investigate persistent mismatches rather than reseeding. Runtime configuration is
DynamoDB, not the local seed/document.

## One-shot live calendar check

Use the production provider without AWS/SEC/runtime startup or durable writes:

```bash
.venv/bin/python -m finbot_ingestion.calendar.check \
  --companies-file infra/seed/companies.prod.json --days 30 \
  --output /private/tmp/finbot-calendar-check-NEW-ID.json
```

Output must be new; optional `--start-date YYYY-MM-DD` fixes dates. This is a bounded
live Yahoo check; help is offline. It uses a new private temporary cache, inclusive
New York dates and normal bounds (600 seconds, 300 HTTP attempts, 30000 rows) with
validated `YAHOO_*` overrides. For changed scope review a new company input.
Require `status=collection_complete`, correct scope/matches and reviewed absences.
Exit zero proves consistent observed collection, not all-company coverage,
authoritative cancellation, durable sync, Fargate access, ongoing rights or future
reliability. Reports exclude raw payloads/cookies/authenticated URLs/arbitrary
errors. Preserve evidence outside Git; do not invent events/substitute tickers to
force matches. Keyless access does not settle ongoing provider-use arrangements.

## Finite Fargate deployment check

`--deployment-check --check-id ID` dispatches before ingestion wiring, refusing
credentials outside the task role. Run a separate finite diagnostic while normal
ingestion is stopped. It makes bounded AWS test writes but no SEC/Yahoo/company
writes/SNS/SQS work. Budget is 180 seconds; SDK connect/read timeouts are three/five
seconds with two attempts. It validates the 50-company initial scope.

Use [RunTask input](../infra/checks/run-task.prod.json) as a reviewed template.
**Its historical check was executed and cleaned up.** A new execution needs a new
check ID, RunTask clientToken/startedBy and matching
[cleanup input](../infra/checks/delete-checkpoints.prod.json). Verify current
network/region/roles and exact staged task-definition ARN/digest. Release role
cannot launch this standalone task; no application IAM expansion is expected.

| Resource | Owned fixture for ID |
| --- | --- |
| Raw S3 | `deployment-checks/ID/probe.txt`, fewer than 100 bytes, SSE-S3 |
| Calendar | `expected_date=__deployment_check__`, `cik=__deployment_check__:ID` |
| Filings | `accession_number=__deployment_check__:ID` |
| Artifacts | `artifact_id=__deployment_check__:ID` |
| Logs/EMF | Sanitized report; `Finbot/DeploymentChecks` / `DeploymentCheckSucceeded` |

Rows have no application schema/pending keys and lie outside date/identity queries.
Ownership-guarded writes/strong reads reject existing fixtures. Check S3 absence
404, duplicate create 412, unconditional overwrite denial 403 and original
version/bytes. Validate private writable `/tmp`/atomic heartbeat and checkpoint
roundtrips. Load calendar dependencies and touch 256 MiB of buffers, requiring
256 MiB headroom in the initial 1-GiB task. This is synthetic, not production peak
memory; it emits no RuntimeHealthy metric.

```bash
aws ecs run-task --cli-input-json file://REVIEWED_RUN_TASK_INPUT.json \
  --task-definition STAGED_TASK_DEFINITION_ARN \
  --profile default --region us-east-1 --output json --no-cli-pager
```

Require one task/no failures. Wait using `aws ecs wait tasks-stopped`, then describe
expected digest/override and exit zero. Read `ingestion/ingestion/<task-id>` in
`/finbot/finbot-prod`, require passed report and independently extracted
`DeploymentCheckSucceeded=1` with expected Service/Environment. Log receipt alone
is not EMF verification. Confirm stopped service/diagnostic task.

Preserve report/exact S3 version before operator cleanup:

```bash
aws dynamodb transact-write-items --cli-input-json file://REVIEWED_CLEANUP_INPUT.json \
  --profile default --region us-east-1 --no-cli-pager
aws s3api delete-object --bucket REVIEWED_BUCKET \
  --key deployment-checks/ID/probe.txt --version-id REPORTED_TEST_VERSION_ID \
  --profile default --region us-east-1 --no-cli-pager
```

Verify strong row absence/S3 HEAD 404. Partial/lost acknowledgments require inspecting
owned keys first; complete cleanup transaction fails for missing/different owners.
Never use unversioned deletion or touch application objects. A failed-to-start task
can reuse check ID only after proving no fixtures exist, with fresh RunTask token.
An executed/partial check needs new ID and matching cleanup keys/tokens. This does
not test both AZs, live provider egress or sustained memory.

## Readiness and post-release verification

Before a new environment/material image change, review correct resources/scope,
explicit Yahoo/SEC identity, compatible immutable digest/scan findings, task-role
permissions, writable cache/heartbeat, logs/EMF, memory and retained data/images.
Use cloud diagnostics where needed and verify cleanup. Confirm alarms, reviewed
calendar absences and ongoing provider access. Placeholder cannot establish readiness.

After release independently verify one healthy ARM64 task/exact digest/cutoff,
full calendar company/date scope and age, configured provider, SEC progress,
selection diagnostics and selected S3/stored/published facts. HEALTHY alone does
not prove calendar coverage/delivery. Short observations do not establish sustained
reliability or worst-case memory. Record unresolved findings under Discovery in the workspace root `ROADMAP.md`.

## Automatic recovery and alarms

[ADR 008](DECISIONS.md#adr-008): active count one, min/max 0/100, stop timeout 120s,
SEC quiet period 150s, ECS health allowance 300s, 30s checks/5s timeout/three retries.
Native development uses zero quiet delay; production ECS startup allowances remain unchanged. Calendar outages alarm separately
from live process health. Recovery can miss earnings latency goals; measure ARCH-001.

Set ignored `alarm_email` for a retained managed SNS subscription/topic, or
`alarm_action_arn` for an existing same-account/region destination. Enabled
monitoring without destination fails. Managed policy scopes CloudWatch publishing
to exact account/alarm ARNs and HTTPS. Provision with actions disabled, confirm
email/receipt, then review/deploy action enablement. Notification setup does not
start ingestion. Verify SNS receipt with reviewed `aws sns publish`/inbox; MessageId
alone proves only acceptance. For CloudWatch-originated delivery while stopped,
inspect actions and temporarily reset the liveness alarm:

```bash
aws cloudwatch set-alarm-state --alarm-name REVIEWED_LIVENESS_ALARM \
  --state-value OK --state-reason 'Operator notification test; ingestion intentionally stopped.' \
  --profile default --region us-east-1 --no-cli-pager
```

Normal missing-heartbeat evaluation restores ALARM; verify successful SNS action
history/email. This changes temporary alarm state, not configuration/data/ECS count.
The managed alarm has only SNS ALARM action, no compute/scaling action.

Twelve default alarm definitions use `Finbot/Ingestion`, Service=`finbot-ingestion`, Environment from
config, plus native failed-work SQS metrics. Liveness treats three missing/unhealthy
one-minute periods as breaching. Calendar scope/stale/provider checks do not require
an age sample. Failed-work counts/age, SEC/publication errors, terminal transitions
surface issues. Acceptance-to-discovery latency remains a metric; its alarm is
opt-in through `discovery_latency_alarm_enabled=true`. Non-liveness sparse missing
data is nonbreaching. Planned stops can breach liveness; evaluation continues stopped.

The installed template includes `SourceRetryWarning` and `SourceRetryCritical`
at 900/3600 seconds of unresolved source-wait age. Source retries were enabled in
the verified Phase-0 baseline and remain enabled after Phase 4. Fresh CDK settings
default false. Preserve the effective production flag, alarms and compatible
checkpoint readers during delivery. Turning the flag off through a reviewed setting
change still honors existing schedules; an older revision is unsafe with deferred
retry checkpoints. The [original staged rollout](https://github.com/ilancooke/finbot-discovery/blob/1960becf85c68fa8eaf1160267e4dcb0c3ae0add/docs/SOURCE_RETRIES.md#original-release-and-rollback-procedure-historical)
is historical and must not be repeated for routine application delivery.

TerminalFailures emits on new transitions, not continuous zeros. Sparse evaluation
may retain ALARM longer than nominal window; OK does not mean failures repaired or
queue emptied. Historical catch-up can inflate acceptance latency. No default
RunningTaskCount, Container Insights or metrics sidecar is required.

### Discovery latency in research deployments

Keep `discovery_latency_alarm_enabled=false` in tracked production configuration
until discovery latency becomes an operational commitment. This omits the alarm
entirely: no email actions and no ALARM entry in CloudWatch. Disabling actions
alone does not meet that requirement. `DiscoveryLatencyMs` emission and historical
metric data are unchanged; `monitoring_enabled` continues to govern the other
alarms' notification actions. Re-enabling the latency alarm requires an explicit
configuration change and reviewed CDK deployment.

On `2026-10-16T01:13:55Z` (October 15 Pacific), the operator-requested discovery
latency alarm was deleted directly and verified absent; the metric retained data
and the two calendar alarms were unchanged. This scoped operation did not deploy
CDK, change ECS desired count, restart ingestion, or alter company/calendar data.
The deployed CloudFormation stack still records the removed alarm until its next
normal infrastructure reconciliation. Use the updated configuration on that
reviewed deployment so the omitted resource is removed from the stack rather than
recreated. Application delivery does not deploy this CDK change. Alarm configuration
backup and removal verification are saved outside Git in
`/private/tmp/finbot-discovery-latency-alarm-{before,removed}-20261016.json`.

## Failed-work investigation

Correlate `ingestion.work_failed` envelopes, durable terminal/dead-letter facts and
contextual logs. Queue retention is 14 days; checkpoints persist. Normal workers
never redrive. Do not consume/delete evidence or raw bytes as incidental repair.

Use the [failed-work operator](FAILED_WORK.md) for an explicit capture, read-only
preview, selected retry or acknowledgment of verified resolutions. Capture changes
receive counts/visibility; apply actions require a reviewed plan and new private
audit. The tool verifies the caller/target, rejects changed checkpoints and never
purges the queue. Recovered upstream image reports can be acknowledged independently
of a separate downstream extraction review. Follow that runbook before any live
queue consumption or terminal checkpoint change.

```bash
aws logs filter-log-events --log-group-name /finbot/finbot-prod \
  --filter-pattern '{ $.message = "Workflow attempt failed" }' \
  --profile default --region us-east-1 \
  --query 'events[].{Task:logStreamName,Event:message}' --output json --no-cli-pager
```

Selection logs use `operation=acquisition_selection`,
`policy_version=earnings-acquisition-v5`, `selection_decision` and stable reason
(historical logs can show earlier versions).
`unresolved_items`, `conflicting_items`, `unresolved_exhibit_role` and
`possible_image_only_content` need review; they are not terminal download failures.
Clear selected documents can proceed with unresolved attachments omitted.

### Optional submission archive handling

Verify the running image supports optional archive rows before any targeted
retry. Capture and preview current failure reports with the failed-work operator.
Select only reviewed enumeration failures. A deployment does not reopen terminal
checkpoints. Check normal selection and publication before acknowledgment.
Never reset counters, purge reports or force publication. See [failed work](FAILED_WORK.md)
for exclusion proof and preview requirements.

## Separately authorized operations

Storing earlier earnings releases has its own runbook: [RELEASE_BACKFILL](RELEASE_BACKFILL.md).

Never reset acquisition as routine recovery. A reset can destroy stored data.
For historical compatibility analysis, consult the [original procedures](https://github.com/ilancooke/finbot-discovery/blob/1960becf85c68fa8eaf1160267e4dcb0c3ae0add/docs/DEPLOYMENT.md)
including image and attachment recovery. Revalidate the current scope, tooling,
backups and approval before considering any destructive operation.

## Installation reference

The installed environments are main-only with administrator bypass disabled.
Use `AWS_REGION` and the same protected `FILINGS_BINDINGS_JSON` in all three.
Keep `PLAN_ROLE_ARN` and `FILINGS_PRIVATE_CONFIG_JSON` in `production-plan`.
Use separate `APPLY_ROLE_ARN` values for `production` and `production-infrastructure`.
Only the latter requires infrastructure owner review. Changes to delivery access
need separate authorization. Do not rerun the [original installation](https://github.com/ilancooke/finbot-discovery/blob/1960becf85c68fa8eaf1160267e4dcb0c3ae0add/infra/github/README.md)
for routine changes.

### Prepare a fresh review bundle

Run from this repository with its application/CDK environments and pinned Node
dependencies installed. This entry point prepares a private review bundle and
makes no AWS/GitHub calls. A synthetic example is safe for offline validation:

```bash
.venv/bin/python -m scripts.prepare_delivery_setup --example \
  --output /private/tmp/filings-delivery-example-NEW
```

For an actual reviewed installation, fill a private copy of
[`setup.example.json`](../infra/delivery/setup.example.json) from fresh read-only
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
payloads, disabled repository flags and protected bindings. Do not publish its contents.

## Historical records

For audit only. Do not replay installation or migration steps. The original files are available at commit `1960becf` via `git show 1960becf:docs/FILE.md`.

[CI/CD Policy Transition](https://github.com/ilancooke/finbot-discovery/blob/1960becf85c68fa8eaf1160267e4dcb0c3ae0add/docs/CICD_POLICY_TRANSITION.md) · [Repository Rename](https://github.com/ilancooke/finbot-discovery/blob/1960becf85c68fa8eaf1160267e4dcb0c3ae0add/docs/REPOSITORY_RENAME.md) · [Delivery History](https://github.com/ilancooke/finbot-discovery/blob/1960becf85c68fa8eaf1160267e4dcb0c3ae0add/docs/DELIVERY_HISTORY.md) · [CI/CD Delivery](https://github.com/ilancooke/finbot-discovery/blob/1960becf85c68fa8eaf1160267e4dcb0c3ae0add/docs/CICD_DELIVERY.md)
