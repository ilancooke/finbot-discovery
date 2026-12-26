"""SEC 404 recovery over real checkpoints, with fake time and no live requests."""

from dataclasses import replace
from copy import deepcopy
from datetime import timedelta
import asyncio
import json

import pytest

from finbot_ingestion.ingestion.recovery_service import RecoveryService
from finbot_ingestion.ingestion.work_control import Outcome
from finbot_ingestion.observability.metrics import Metrics
from finbot_ingestion.repositories.errors import RepositoryDataError
from finbot_ingestion.sec.errors import SECHTTPError, SECRequestStopped
from finbot_ingestion.sec.urls import filing_index_url
from finbot_ingestion.selection.policy import AcquisitionPolicy
from finbot_ingestion.repositories.dynamodb.serialization import timestamp
from tests.support.dynamodb import ACCESSION, NOW, make_filing
from tests.support.ingestion import seed, run


def clocked(system, clock, **settings):
    w = system.worker(**settings)
    w.control.now = lambda: clock[0]
    return w


def missing(system, operation, url, count=3):
    system.sec.failures.extend((operation, SECHTTPError(404, url)) for _ in range(count))


def test_micron_shaped_enumeration_wait_survives_rediscovery_and_restart(system):
    async def scenario():
        filing = make_filing()
        await system.db.filings.create_if_absent(filing)
        # A stale GSI row must still hydrate the current durable due time, then
        # stop dispatching after publication even while the old index row lingers.
        system.db.memory.index_snapshots["PendingFilingEnumeration"] = deepcopy(
            list(system.db.memory.tables["filings"].values()))
        clock = [NOW + timedelta(seconds=2)]
        w = clocked(system, clock)
        missing(system, "index", filing.filing_index_url)
        assert await w.process_filing(ACCESSION) == Outcome.DEFERRED
        before = await w.filings.get_checkpoint(ACCESSION)
        assert before.enumeration_failures == 3 and before.terminal_at is None
        assert before.source_retry.phase == "waiting" and before.source_retry.attempts == 0
        assert before.source_retry.next_at == clock[0] + timedelta(seconds=60)
        assert not system.messages.events
        calls = len(system.sec.calls)
        for _ in range(2):
            assert await w.process_filing(ACCESSION) == Outcome.DEFERRED
            summary = await RecoveryService(w, page_size=1).run_pass()
            assert summary.source_waiting == 1
        assert len(system.sec.calls) == calls
        clock[0] = before.source_retry.next_at
        restarted = clocked(system, clock)
        # Direct/rediscovery paths cannot consume the background retry budget.
        assert await restarted.process_filing(ACCESSION) == Outcome.DEFERRED
        await RecoveryService(restarted, page_size=1).run_pass()
        after = await w.filings.get_checkpoint(ACCESSION)
        assert after.ready_published_at is not None
        assert after.enumeration_failures == 3 and after.retry_count == 3
        assert after.source_retry.phase == "resolved" and after.source_retry.attempts == 1
        assert after.source_retry.last_404_at == before.source_retry.last_404_at
        published = [p['Message'] for op, p in system.messages.events if op == 'Publish']
        assert len(published) == 1
        await RecoveryService(restarted, page_size=1).run_pass()
        assert [p['Message'] for op, p in system.messages.events if op == 'Publish'] == published
    run(scenario())


def test_artifact_deferred_attempt_is_single_and_attempt_exhaustion_preserves_counts(system):
    async def scenario():
        child = await seed(system)
        clock = [NOW + timedelta(seconds=2)]
        w = clocked(system, clock, source_retry_max_attempts=2)
        missing(system, "download", child.sec_url, count=5)
        assert await w.process_artifact(child.artifact_id) == Outcome.DEFERRED
        first = await w.artifacts.get_checkpoint(child.artifact_id)
        for attempt in (1, 2):
            clock[0] = (await w.artifacts.get_checkpoint(child.artifact_id)).source_retry.next_at
            before = system.sec.calls.count("download")
            await RecoveryService(w).run_pass()
            state = await w.artifacts.get_checkpoint(child.artifact_id)
            assert system.sec.calls.count("download") == before + 1
            assert state.source_retry.attempts == attempt
            assert state.acquisition_failures == 3 + attempt
            assert state.source_retry.first_at == first.source_retry.first_at
        assert state.terminal_at is not None and state.dead_lettered_at is not None
        assert state.source_retry.phase == "exhausted"
        assert len([p for op, p in system.messages.events if op == "SendMessage"]) == 1
    run(scenario())


def test_deadline_expiry_records_decision_without_fabricating_an_http_attempt(system):
    async def scenario():
        child = await seed(system)
        clock = [NOW + timedelta(seconds=2)]
        w = clocked(system, clock, source_retry_window_seconds=120)
        missing(system, "download", child.sec_url)
        await w.process_artifact(child.artifact_id)
        before = await w.artifacts.get_checkpoint(child.artifact_id)
        calls = len(system.sec.calls)
        clock[0] = before.source_retry.deadline_at + timedelta(seconds=5)
        await RecoveryService(w).run_pass()
        after = await w.artifacts.get_checkpoint(child.artifact_id)
        assert len(system.sec.calls) == calls
        assert after.acquisition_failures == before.acquisition_failures == 3
        assert after.failure_at == before.failure_at == after.terminal_at
        assert after.source_retry.finished_at == clock[0]
        report = json.loads(next(p["MessageBody"] for op, p in system.messages.events if op == "SendMessage"))
        assert report["failed_attempts"] == 3 and report["error_type"] == "SECHTTPError"
    run(scenario())


def test_reserved_attempt_survives_interruption_and_is_not_repeated_on_restart(system):
    async def scenario():
        child = await seed(system)
        clock = [NOW + timedelta(seconds=2)]
        w = clocked(system, clock)
        missing(system, "download", child.sec_url)
        await w.process_artifact(child.artifact_id)
        clock[0] = (await w.artifacts.get_checkpoint(child.artifact_id)).source_retry.next_at
        system.sec.failures.append(("download", SECRequestStopped("interrupted")))
        with pytest.raises(SECRequestStopped):
            await RecoveryService(w).run_pass()
        reserved = await w.artifacts.get_checkpoint(child.artifact_id)
        assert reserved.source_retry.attempts == 1
        calls = len(system.sec.calls)
        restarted = clocked(system, clock)
        await RecoveryService(restarted).run_pass()
        assert len(system.sec.calls) == calls
        clock[0] = reserved.source_retry.next_at
        await RecoveryService(restarted).run_pass()
        after = await w.artifacts.get_checkpoint(child.artifact_id)
        assert after.source_retry.attempts == 2 and after.source_retry.phase == "resolved"
        assert after.acquisition_failures == 3
        assert after.source_retry.finished_at == clock[0]
        assert (await w.artifacts.get(child.artifact_id)).stored_at == system.s3.clock
    run(scenario())


def test_background_budget_prioritizes_fresh_work_and_metrics_return_to_zero(system):
    async def scenario():
        child = await seed(system)
        clock = [NOW + timedelta(seconds=2)]
        w = clocked(system, clock)
        events = []
        w.control.metrics = Metrics(sink=lambda s: events.append(json.loads(s)))
        missing(system, "download", child.sec_url)
        await w.process_artifact(child.artifact_id)
        clock[0] += timedelta(minutes=20)
        recovery = RecoveryService(w, page_size=1)
        recovery.source_ready = lambda: False  # Fresh work is waiting/running.
        before = len(system.sec.calls)
        summary = await recovery.run_pass()
        assert len(system.sec.calls) == before
        assert summary.source_waiting == 1 and summary.oldest_source_wait_seconds == 1200
        accession = "0000320193-26-000002"
        await w.filings.create_if_absent(make_filing(accession_number=accession,
            filing_index_url=filing_index_url("320193", accession)))
        assert await w.process_filing(accession) == Outcome.COMPLETE
        recovery.source_ready = lambda: True
        summary = await recovery.run_pass()
        assert summary.source_waiting == 0 and summary.oldest_source_wait_seconds == 0
        w.control.metrics.flush()
        assert events[-1]["SourceRetryOldestAgeSeconds"][-1] == 0
        assert events[-1]["SourceRetryPending"][-1] == 0
        assert events[-1]["SourceRetryRecoveries"] == 1
    run(scenario())


def test_each_recovery_pass_admits_at_most_one_deferred_source_attempt(system):
    async def scenario():
        clock = [NOW + timedelta(seconds=2)]
        w = clocked(system, clock)
        for accession in (ACCESSION, "0000320193-26-000002"):
            filing = make_filing(accession_number=accession, filing_index_url=filing_index_url("320193", accession))
            await w.filings.create_if_absent(filing)
            missing(system, "index", filing.filing_index_url)
            assert await w.process_filing(accession) == Outcome.DEFERRED
        clock[0] += timedelta(minutes=2)
        await RecoveryService(w, page_size=1).run_pass()
        states = [await w.filings.get_checkpoint(a) for a in (ACCESSION, "0000320193-26-000002")]
        assert sum(s.source_retry.attempts for s in states) == 1
        assert sum(s.source_retry.phase == "waiting" for s in states) == 1
        await RecoveryService(w, page_size=1).run_pass()
        final = [await w.filings.get_checkpoint(a) for a in (ACCESSION, "0000320193-26-000002")]
        assert all(s.ready_published_at for s in final)
    run(scenario())


def test_lost_schedule_ack_does_not_increment_or_reschedule_twice(system):
    async def scenario():
        child = await seed(system)
        clock = [NOW + timedelta(seconds=2)]
        w = clocked(system, clock)
        # Use checkpoint retries for the same logical write and timestamp.
        w.control.config = replace(w.control.config, checkpoint_attempts=2)
        missing(system, "download", child.sec_url)
        system.db.memory.lost.append("UpdateItem")
        assert await w.process_artifact(child.artifact_id) == Outcome.DEFERRED
        state = await w.artifacts.get_checkpoint(child.artifact_id)
        assert state.acquisition_failures == 3 and state.source_retry.rapid_failures == 3
    run(scenario())


def test_malformed_source_schedule_is_rejected_and_non404_policy_is_unchanged(system):
    async def scenario():
        child = await seed(system)
        system.sec.failures.extend(("download", SECHTTPError(500, child.sec_url)) for _ in range(3))
        w = system.worker()
        assert await w.process_artifact(child.artifact_id) == Outcome.TERMINAL
        state = await w.artifacts.get_checkpoint(child.artifact_id)
        assert state.source_retry is None
        before = len(system.sec.calls)
        await RecoveryService(w).run_pass()
        assert len(system.sec.calls) == before
        raw = next(iter(system.db.memory.tables["artifacts"].values()))
        raw["source_retry"] = {"stage": "ACQUIRE"}
        with pytest.raises(RepositoryDataError):
            await w.artifacts.get_checkpoint(child.artifact_id)
    run(scenario())


def test_lost_reservation_ack_and_duplicate_dispatch_issue_only_one_source_request(system):
    async def scenario():
        child = await seed(system)
        clock = [NOW + timedelta(seconds=2)]
        w = clocked(system, clock)
        missing(system, "download", child.sec_url)
        await w.process_artifact(child.artifact_id)
        clock[0] = (await w.artifacts.get_checkpoint(child.artifact_id)).source_retry.next_at
        w.control.config = replace(w.control.config, checkpoint_attempts=2)
        system.db.memory.lost.append("UpdateItem")
        before = system.sec.calls.count("download")
        await asyncio.gather(RecoveryService(w).run_pass(), w.process_artifact(child.artifact_id))
        after = await w.artifacts.get_checkpoint(child.artifact_id)
        assert after.source_retry.attempts == 1 and after.source_retry.phase == "resolved"
        assert system.sec.calls.count("download") == before + 1
        assert len([p for op, p in system.messages.events if op == "Publish"]) == 1
    run(scenario())


def test_completion_racing_reservation_cannot_restore_acquisition_or_issue_a_request(system):
    async def scenario():
        child = await seed(system)
        clock = [NOW + timedelta(seconds=2)]
        w = clocked(system, clock)
        missing(system, "download", child.sec_url)
        await w.process_artifact(child.artifact_id)
        prior = await w.artifacts.get_checkpoint(child.artifact_id)
        clock[0] = prior.source_retry.next_at
        def complete(item):
            item.update(revision=item["revision"] + 1, stored_at=timestamp(clock[0]),
                s3_uri="s3://finbot-artifacts/original", size_bytes=1, pending_work_kind="PUBLISH",
                source_retry=replace(prior.source_retry, phase="resolved", finished_at=clock[0]).to_record())
        system.db.memory.before_update = complete
        calls = len(system.sec.calls)
        await RecoveryService(w).run_pass()
        assert len(system.sec.calls) == calls
        after = await w.artifacts.get_checkpoint(child.artifact_id)
        assert after.source_retry.phase == "resolved" and after.source_retry.attempts == 0
        assert after.terminal_at is None
    run(scenario())


def test_partial_package_preserves_other_bytes_and_waits_for_complete_snapshot(system):
    async def scenario():
        await system.db.filings.create_if_absent(make_filing())
        clock = [NOW + timedelta(seconds=2)]
        w = clocked(system, clock)
        missing(system, "download", "https://www.sec.gov/Archives/edgar/data/320193/missing.htm")
        assert await w.process_filing(ACCESSION) == Outcome.DEFERRED
        assert (await w.filings.get_checkpoint(ACCESSION)).ready_snapshot_id is None
        assert len(system.s3.objects) == 3 and not system.messages.events
        original = dict(system.s3.objects)
        assert w._slots._value == w.control.config.max_inflight_artifacts
        clock[0] += timedelta(minutes=2)
        await RecoveryService(w, page_size=1).run_pass()
        assert len(system.s3.objects) == 4
        assert all(system.s3.objects[k] == v for k, v in original.items())
        assert len([p for op, p in system.messages.events if op == "Publish"]) == 1
    run(scenario())


def test_disabling_new_episodes_still_honors_existing_durable_schedule(system):
    async def scenario():
        child = await seed(system)
        clock = [NOW + timedelta(seconds=2)]
        w = clocked(system, clock)
        missing(system, "download", child.sec_url)
        await w.process_artifact(child.artifact_id)
        prior = await w.artifacts.get_checkpoint(child.artifact_id)
        restarted = clocked(system, clock, source_retry_enabled=False)
        clock[0] = prior.source_retry.next_at
        missing(system, "download", child.sec_url, count=1)
        await RecoveryService(restarted).run_pass()
        after = await w.artifacts.get_checkpoint(child.artifact_id)
        assert after.terminal_at is None and after.source_retry.attempts == 1
        assert after.source_retry.first_at == prior.source_retry.first_at
    run(scenario())


def test_many_deferred_filings_do_not_block_fresh_acquisition_or_end_pagination_early(system):
    async def scenario():
        clock = [NOW + timedelta(seconds=2)]
        w = clocked(system, clock)
        for number in range(1, 51):
            accession = f"0000320193-26-{number:06d}"
            filing = make_filing(accession_number=accession, filing_index_url=filing_index_url("320193", accession))
            await w.filings.create_if_absent(filing)
            missing(system, "index", filing.filing_index_url)
            assert await w.process_filing(accession) == Outcome.DEFERRED
        recovery = RecoveryService(w, page_size=3)
        before = len(system.sec.calls)
        summary = await recovery.run_pass()
        assert summary.source_waiting == 50 and len(system.sec.calls) == before
        accession = "0000320193-26-000051"
        await w.filings.create_if_absent(make_filing(accession_number=accession,
            filing_index_url=filing_index_url("320193", accession)))
        assert await w.process_filing(accession) == Outcome.COMPLETE
        assert w._slots._value == w.control.config.max_inflight_artifacts
        clock[0] += timedelta(minutes=2)
        summary = await recovery.run_pass()
        assert summary.source_waiting == 49
    run(scenario())


def test_current_cutoff_exclusion_precedes_expiry_and_never_fetches_source(system):
    async def scenario():
        child = await seed(system)
        clock = [NOW + timedelta(seconds=2)]
        w = clocked(system, clock)
        missing(system, "download", child.sec_url)
        await w.process_artifact(child.artifact_id)
        prior = await w.artifacts.get_checkpoint(child.artifact_id)
        clock[0] = prior.source_retry.deadline_at
        w.discovery.selection = AcquisitionPolicy.from_env({'LIVE_INGESTION_START_AT': '2027-01-01T00:00:00Z'})
        calls = len(system.sec.calls)
        assert await w.process_artifact(child.artifact_id) == Outcome.SKIPPED
        after = await w.artifacts.get_checkpoint(child.artifact_id)
        assert after.terminal_at is None and after.selection_decision == "EXCLUDE"
        assert after.acquisition_failures == 3 and len(system.sec.calls) == calls
    run(scenario())
