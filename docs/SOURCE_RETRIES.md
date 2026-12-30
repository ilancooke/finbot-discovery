# Deferred SEC source retries

Phase-0 inventory verified deployed source parity and enabled source retries.
Phase-3 delivery preserves that state and requires compatible checkpoint readers.
The original December 26 preparation/rollout evidence below remains historical;
do not repeat initial activation or reopen terminal work as part of CI/CD changes.
This behavior belongs entirely to finbot-discovery; event contracts are unchanged.

## Policy and scheduling

SEC HTTP 404 during unfinished `ENUMERATE` or `ACQUIRE` receives the existing
rapid workflow attempts (three by default). An eligible filing/artifact then
stays pending with a persisted source-retry schedule instead of becoming terminal.
Other HTTP/error classes and `PUBLISH` retain their existing policies. SEC
transport retries are separate; a package-index request can make multiple HTTP
attempts inside one workflow attempt.

Deferred offsets are approximately 1, 2, 5, 10, 20, 40 and 60 minutes from the
first qualifying failure, then hourly before the deadline. Each future offset
receives 0–10% positive jitter once, persisted with the checkpoint and capped at
the deadline. A delayed recovery pass skips offsets already in the past. It never
performs a catch-up burst. The default window is 24 elapsed hours, independent of
market hours; a configurable 30 deferred admissions also bounds the work.

Recovery runs on its existing approximately one-minute completion-based cadence.
Offsets are eligibility times, not exact execution guarantees. A backlogged pass,
fresh acquisition, source I/O, restart or outage can delay an attempt. A deadline
is enforced when durable work is next inspected; it is not a timer service.

Waiting work releases its identity lock and acquisition slot. Only recovery may
admit a deferred attempt, at most one per pass by default, and only when the
runtime's fresh filing/artifact queues have no queued or running identities.
Due/phase checks occur again under the identity lock on every entry path,
including direct calls and rediscovery. Deferred work retains its original
pending-index discovery sort key; pagination continues past future-due entries.
There is no new work queue, index or AWS scheduling service. All source requests
retain the shared SEC rate ceiling and normal bounded I/O.

Before source I/O, a conditional update increments the deferred-admission count,
stores a unique reservation and pushes the next eligible time out by a default
five-minute reservation interval, capped at the deadline. A lost acknowledgment
reuses that exact reservation. A crash can consume an admission without producing
an HTTP observation; restart honors the reservation instead of immediately
repeating the request. Normal failed-attempt observations schedule the next offset.
This remains the existing singleton Fargate design, not a multi-task lease service.

## Durable evidence and compatibility

An additive `source_retry` map is paired and validated as a whole. It contains
`stage`, `phase` (`rapid`, `waiting`, `resolved`, `exhausted`), `first_at`,
`last_404_at`, `deadline_at`, `next_at`, `url`, `rapid_failures`, `attempts`, optional
`reservation_id`, and paired `finished_at` for resolved/exhausted episodes.
Timestamps use the existing fixed-width UTC encoding. URLs must use official SEC
HTTPS hosts. Partial, contradictory or noncanonical maps are rejected.

The new map does not reset cumulative stage counters, legacy retry diagnostics,
first discovery, source identity, selection or stored bytes. Completion of the
affected stage atomically marks the episode resolved; successful sibling artifacts
remain stored, and publication still waits for complete selected membership.
The saved FilingReady event and snapshot identities are unchanged.

At deadline/attempt exhaustion, the existing terminal/dead-letter path applies.
Expiry without source I/O does not increment failure counts or invent a new HTTP
error: terminal facts reference the actual last stage failure. The nested
`finished_at` records the later exhaustion decision. Consequently an expiry
report's stable failure ID/time can precede the exhaustion decision time.

`last_404_at` and a resolved episode's `finished_at` bound the observed failed
retry and successful stage completion. They do not establish when SEC first made
the URL public. A recovered enumeration can also change normal selection, so stage
completion must not be described as proof that every previously failing URL was
retrieved. Structured logs retain the SEC path and observation/completion times;
URL query strings, fragments, credentials and non-SEC URLs are excluded from logs.

Old rows without the map retain normal readability. Existing terminal work is
never reopened automatically. A separately authorized `failed_work.py retry`
archives the whole before-state in its private audit, removes the expired episode
alongside terminal markers, and starts a new episode only if another 404 occurs.
All original counters and failure facts remain. Acknowledgment still requires
verified resolution and a fresh plan/receipt handle.

Older binaries ignore this additive map and can prematurely retry/terminalize
waiting work. They are **not safe rollback targets** once these checkpoints exist.
Disabling new episodes on the compatible binary still honors active schedules.
Do not delete maps or reset counters as a rollback shortcut.

## Configuration and monitoring

Native workflow defaults:

| Environment variable | Default | Meaning |
| --- | --- | --- |
| `INGESTION_SOURCE_RETRY_ENABLED` | `true` | Admit new eligible 404 episodes |
| `INGESTION_SOURCE_RETRY_WINDOW_SECONDS` | `86400` | New episode window; positive, at most seven days |
| `INGESTION_SOURCE_RETRY_MAX_ATTEMPTS` | `30` | Deferred admissions, including interrupted reservations; 1–100 |
| `INGESTION_SOURCE_RETRY_PER_PASS` | `1` | Deferred admissions shared across stages in a recovery pass; 1–100 |
| `INGESTION_SOURCE_RETRY_LEASE_SECONDS` | `300` | Persisted reservation interval before I/O |

Window/deadline and each scheduled due time are persisted. Changing the window
does not extend an existing episode. Current admission/pass limits apply on each
inspection. `INGESTION_MAX_STAGE_FAILURES` remains the rapid-404 threshold and
the existing total failure threshold for other error policies.

CDK explicitly supplies `INGESTION_SOURCE_RETRY_ENABLED` from
`source_retry_enabled`, default **false** in the dataclass/public example. The
reviewed production configuration is **true**, as verified in phase 0. The original
rollout provisioned monitoring before activation; preserve current state.
The new positive alarm thresholds are `source_retry_warning_seconds=900` and
`source_retry_critical_seconds=3600`; warning must be below critical. Both use the
existing alarm destination and `monitoring_enabled` action control.

In `Finbot/Ingestion`, with only Service/Environment dimensions:

- `SourceRetryPending` and `SourceRetryOldestAgeSeconds` are gauges sampled after
  a complete, error-free recovery pass. They include unresolved active episodes,
  even when capacity prevents another source attempt, and emit explicit zeros
  after clearance. Failed/incomplete passes do not emit false healthy zeros.
- `SourceRetryAttempts` counts successful deferred reservations, not HTTP calls.
- `SourceRetryRecoveries` counts observed successful affected-stage completions.

`SourceRetryWarning` and `SourceRetryCritical` alarm on oldest unresolved age at
15 and 60 minutes. Automatic recovery continues during those alarms. Age follows
the first qualifying failure, not the latest retry. Normal one-minute CloudWatch
periods/evaluation and recovery-pass delay apply; sparse missing data is
nonbreaching. These gauges are pending-index observations, not an atomic global
inventory; repeated passes handle delayed index entries. Existing runtime-health,
SEC-error and terminal/failed-work alarms remain applicable.

## Original release and rollback procedure (historical)

Current ordinary delivery and retained-release rollback follow
[CICD_DELIVERY](CICD_DELIVERY.md) and [DEPLOYMENT](DEPLOYMENT.md). Older binaries
that ignore source-retry maps remain blocked. The original feature rollout follows.

1. Review local application/CDK changes and run the documented native checks,
   independent infrastructure tests and credential-free strict synthesis.
2. Before application delivery, separately authorize infrastructure reconciliation
   with `source_retry_enabled=false`, the two age alarms and reviewed action
   routing. Confirm the effective task-definition/baseline environment contains
   `INGESTION_SOURCE_RETRY_ENABLED=false`; an old task definition without that
   override would use the native true default after an application-only release.
   Use the existing controlled handoff and preserve the service's intended state.
3. Release through hosted CI, including the production ARM64 image validation and
   existing singleton STOPPED/quiet-period handoff. Verify the compatible running
   revision and disabled new-episode flag. A push to main can deploy; do not use a
   push as an incidental validation step.
4. Separately review/authorize `source_retry_enabled=true`, ensure the activation
   applies to the effective running revision/release baseline, and verify the
   controlled handoff. Observe pending-age/zero metrics and real traffic without
   fabricating missing source data or forcing downstream notifications.
5. To stop admitting new episodes, use the compatible revision with the flag false;
   active episodes still honor their persisted schedules. Keep alarm coverage.
   For an older-binary rollback, stop the service and prepare a separately reviewed
   compatibility/reconciliation plan for all retry metadata before execution.

Infrastructure deployment, runtime changes, live SEC/provider calls and any
operator retry/acknowledgment require their normal explicit authorization. Local
tests must use fake clocks, isolated records and mocked network clients.

## Local verification — 2026-12-26

- `.venv/bin/python -m pytest -q`: 1,199 passed; nine hosted image checks skipped.
- `infra/cdk/.venv/bin/python -m pytest -q infra/cdk/tests`: 52 passed.
- `.venv/bin/python -m compileall -q src tests scripts infra/cdk`: passed.
- `.venv/bin/python -m build`: isolated sdist/wheel build passed.
- `JSII_RUNTIME_PACKAGE_CACHE=/private/tmp/finbot-jsii npm run synth -- --no-lookups --output /private/tmp/finbot-source-retries-synth-20261226`:
  strict fixture synthesis passed. The runtime template has twelve alarms,
  900/3600-second source-wait thresholds and an explicit false activation flag.
- `git diff --check`: passed.

Coverage includes delayed 404 recovery, restart reservations, lost acknowledgments,
duplicate dispatch, stale index hydration, completion/selection races, deadline
expiry without a fabricated HTTP attempt, partial package bytes, operator recovery,
and a 50-filing deferred backlog alongside fresh acquisition. Existing native
capacity/rate-limit tests also passed. These are offline tests, not measured live
SEC availability or a production latency guarantee. Hosted ARM64 image validation
and production rollout were pending at that local checkpoint. Subsequent Phase-0
inspection verified the feature deployed/enabled; Phase 4 preserved the settings.
See [current delivery status](CICD_DELIVERY.md).
