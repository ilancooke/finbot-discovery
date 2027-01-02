# finbot-discovery

`finbot-discovery` acquires SEC documents. The distribution remains `finbot-filings` and the installed
Python namespace is `finbot_ingestion`. It discovers relevant filings, acquires
original document bytes, stores immutable artifacts in S3, maintains DynamoDB
metadata/checkpoints and publishes filing-level `FilingReady` events to SNS. Document
interpretation, earnings extraction, features and consumer queues belong downstream.

Start with the [architecture](docs/ARCHITECTURE.md), [FilingReady contract](docs/FILING_READY.md)
and [reviewed universe](docs/PRODUCTION_UNIVERSE.md). See [decisions](docs/DECISIONS.md)
for rationale. The Finbot workspace root `ROADMAP.md` tracks open work.

## Install and validate

Python 3.12 or newer is required. From this repository:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q
.venv/bin/python -m build
```

Routine tests block network access and use temporary data, fake transports and
SDK Stubber/stateful clients. AWS image checks run separately in hosted CI.
`build` creates an sdist and a wheel under ignored `dist/`. Runtime dependencies
include Boto3, requests, BeautifulSoup, exchange-calendars, `yfinance==1.7.0`
and `curl_cffi==0.16.3`. The calendar libraries need pandas, NumPy, lxml and timezone
helpers. lxml is a yfinance dependency; no document extraction was reintroduced.
Ingestion does not depend on PyArrow.

## Test organization

Tests are grouped by current responsibility rather than migration phase:

- `tests/unit/`: configuration, domain contracts, SEC parsing/transport, selection,
  scheduling, execution, observability and operator helpers.
- `tests/integration/`: repositories and SDK wire contracts, ingestion/recovery,
  calendar synchronization, runtime behavior, SEC package replay and capacity replay.
- `tests/support/`: reusable fakes, builders and runtime setup; test modules do not
  import other test modules. Shared integration fixtures are registered in
  `tests/integration/conftest.py`.
- `tests/container/`: test-only subprocess guards and AWS image fixtures, never
  installed in the production image. Image lifecycle cases run only in hosted CI.
- `infra/cdk/tests/`: independent infrastructure and workflow checks, run with the
  CDK virtual environment.

The application network guard and dummy AWS credentials are centralized in
`tests/conftest.py`. Subprocess, AWS image and infrastructure guards remain independent.
Yahoo no-backoff fixtures apply only to their synthetic-boundary consumers.
Tests can run individually, for example:

```bash
.venv/bin/python -m pytest -q tests/integration/test_ingestion_pipeline.py
.venv/bin/python -m pytest -q tests/unit/test_earnings_satisfaction_policy.py
.venv/bin/python -m pytest -q -s tests/integration/test_runtime_capacity.py
```

## Infrastructure and delivery

Install the independent pinned CDK toolchain and synthesize fixture templates
without AWS access:

```bash
python3.12 -m venv infra/cdk/.venv
infra/cdk/.venv/bin/python -m pip install -r infra/cdk/requirements-dev.txt
npm ci --ignore-scripts --no-audit --no-fund
infra/cdk/.venv/bin/python -m pytest -q infra/cdk/tests
npm run synth -- --no-lookups
```

## AWS Fargate image pipeline

Production remains an AWS ECS/Fargate worker. The Dockerfile and `.dockerignore`
exist for that deployment. Hosted GitHub CI builds the Linux ARM64 image, checks
its installation, native dependencies, runtime lifecycle and heartbeat-volume
permissions offline, then transfers that exact image to the AWS release job.
Local Docker/homelab execution is retired; no Docker installation is needed for
native development or the normal Python test suite.

The image installs a wheel in Python 3.12 slim Linux, runs as UID/GID 10001 and
starts `python -m finbot_ingestion.main` as PID 1. Its root filesystem is read-only;
`/tmp` holds the atomic heartbeat. It exposes no inbound port. Tests, build sources,
credentials and shared data are excluded from the production image.

SIGTERM/SIGINT stops poll producers and new SEC/Yahoo admissions. In-flight I/O
and safe checkpoints finish under the existing bounded cleanup policy. Forced
termination leaves interrupted work recoverable from durable checkpoints.

The ECS health check reads the local heartbeat every 30 seconds, with a five-second
timeout, three retries and a 300-second startup allowance for the SEC quiet period.
It checks liveness; calendar readiness and outages have separate metrics/alarms.

Image lifecycle fixtures are CI-only AWS artifact checks. The normal native suite
skips them. Update source and push through the reviewed CI/release workflow to
rebuild and validate the production image; no workstation image build is required.

Routine main pushes run CI and application delivery. Supported infrastructure
or operational changes require owner approval. Read the [runbook](docs/DEPLOYMENT.md)
for releases, health checks, recovery and adding companies. See
[configuration](docs/ARCHITECTURE.md#configuration-reference) for settings,
[bootstrap](infra/bootstrap/README.md) for the account template and
[validation](infra/validation/README.md) for local policy checks.

## Supported commands

The on-demand [failed-work operator](docs/FAILED_WORK.md) captures queue reports,
previews current DynamoDB state, conditionally retries selected enumeration/
acquisition failures, and acknowledges only verified upstream resolutions. Preview
is read-only; capture changes SQS visibility/receive counts, and retry/acknowledgment
require explicit execution with private audit files. It preserves failure counters
and leaves publication failures and unknown reports for review. No service deployment
or new infrastructure is needed to use this checkout tool.

Enumeration can be retried before any selection decision has been recorded;
normal processing still determines earnings eligibility. Recorded exclusions or
unresolved decisions are not reopened. A later verified normal exclusion can
resolve an enumeration failure report without publishing a filing event.

Use `.venv/bin/python -m finbot_ingestion.main --help` to inspect options.
Running the worker uses live services. The heartbeat check is local to the worker.
The calendar check contacts Yahoo and the finite Fargate check writes diagnostic
records. Use the runbook and obtain explicit authorization before live checks.

[Deferred source retries](docs/SOURCE_RETRIES.md) handle eligible SEC failures.
[Release backfill](docs/RELEASE_BACKFILL.md) stores earlier earnings releases without
announcing them. [Historical 6-K backfill](docs/SIX_K_BACKFILL.md) requires a separately reviewed
scope. Never widen the live cutoff as a substitute.
