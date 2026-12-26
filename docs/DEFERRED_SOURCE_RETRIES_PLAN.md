# Deferred SEC source retries — implementation handoff

Implemented locally in `repos/finbot-filings`; production deployment and
activation remain pending. The implementation plan is retired: its durable
contracts and release procedure now live in [SOURCE_RETRIES](SOURCE_RETRIES.md),
with rationale in [ADR 028](DECISIONS.md#adr-028--keep-rapid-sec-acquisition-and-defer-source-availability-retries).

The accepted scope is SEC HTTP 404 during enumeration/acquisition, preserving
rapid attempts before durable minute/hour recovery, fresh acquisition priority,
restart-safe reservations, failure evidence and 15/60-minute pending-age alarms.
Other packages and the FilingReady event contract are unchanged.

Native verification passed 1,199 tests with nine hosted image checks skipped;
the independent CDK suite passed 52 tests. Compilation and strict fixture
synthesis passed. Hosted production image validation and the separately
authorized monitoring/application/activation rollout remain release steps.
