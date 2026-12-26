"""Work classification, local identity locks and bounded checkpoint retries."""

import asyncio
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from enum import Enum
import logging
import random
import uuid
from typing import Callable

from botocore.exceptions import ClientError, ConnectionClosedError, EndpointConnectionError, HTTPClientError

from finbot_ingestion.repositories.errors import RepositoryBusy, RepositoryConflict, RepositoryDataError
from finbot_ingestion.sec.errors import SECDataError, SECIncompletePackageError, SECNetworkError, SECHTTPError
from finbot_ingestion.storage.errors import StorageConflict, StorageLimitError, StorageNotVisibleError
from finbot_ingestion.messaging.publisher import InvalidPublishResponse
from .retry_policy import RetryPolicy
from .source_retry import failed_retry

LOGGER = logging.getLogger(__name__)


@dataclass
class SourceRetryBudget:
    remaining: int
    ready: Callable[[], bool]


class Outcome(str, Enum):
    COMPLETE = "complete"
    DEFERRED = "deferred"
    TERMINAL = "terminal"
    SKIPPED = "skipped"


def retryable(error):
    if isinstance(error, (SECIncompletePackageError, SECNetworkError, StorageNotVisibleError,
                          InvalidPublishResponse, RepositoryBusy, HTTPClientError,
                          EndpointConnectionError, ConnectionClosedError)):
        return True
    if isinstance(error, SECHTTPError):
        return error.status_code in (403, 404, 429) or error.status_code >= 500
    if isinstance(error, ClientError):
        code = error.response.get("Error", {}).get("Code", "")
        status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        return status >= 500 or status in (409, 429) or code in {
            "Throttling", "ThrottlingException", "ProvisionedThroughputExceededException",
            "RequestLimitExceeded", "RequestThrottled", "TooManyRequestsException",
            "SlowDown", "InternalError", "InternalServerError", "ServiceUnavailable"}
    return False


def work_error(error):
    return retryable(error) or isinstance(error, (SECDataError, SECHTTPError, StorageConflict,
                                                 StorageLimitError, RepositoryConflict, RepositoryDataError))


class IdentityLocks:
    """One registry must be shared by all service callers in this process."""
    def __init__(self):
        self._entries = {}

    @asynccontextmanager
    async def hold(self, key):
        if key not in self._entries:
            self._entries[key] = [asyncio.Lock(), 0]
        entry = self._entries[key]
        entry[1] += 1
        try:
            async with entry[0]:
                yield
        finally:
            entry[1] -= 1
            if not entry[1]:
                del self._entries[key]


class WorkControl:
    def __init__(self, config, *, sleeper=asyncio.sleep, now=None, random_value=None):
        self.config, self.sleep = config, sleeper
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.random_value = random_value
        self.metrics = None
        self.policy = RetryPolicy(config.max_stage_failures, config.backoff_base_seconds, config.backoff_cap_seconds)
        self._source_budget = ContextVar("source_retry_budget", default=None)

    @contextmanager
    def background_retries(self, *, ready=lambda: True):
        token = self._source_budget.set(SourceRetryBudget(self.config.source_retry_per_pass, ready))
        try:
            yield
        finally:
            self._source_budget.reset(token)

    async def source_ready(self, repo, identity, stage, progress):
        """Called under the identity lock, before any source request."""
        retry = progress.source_retry
        if retry is None or not retry.active or retry.stage != stage:
            return True
        at = max(self.now(), retry.last_404_at)
        if at >= retry.deadline_at or (retry.phase == "waiting" and
                retry.attempts >= self.config.source_retry_max_attempts):
            exhausted = replace(retry, phase="exhausted", finished_at=at)
            changed = await self.checkpoint(lambda: repo.change_source_retry(identity, stage, retry, exhausted, expire=True),
                operation="expire_source_retry", identity=identity)
            if changed and self.metrics is not None:
                self.metrics.count("TerminalFailures")
            return False
        if retry.phase == "rapid":
            return True
        budget = self._source_budget.get()
        if at < retry.next_at or budget is None or budget.remaining <= 0 or not budget.ready():
            return False
        reserved = replace(retry, attempts=retry.attempts + 1,
            reservation_id=uuid.uuid4().hex,
            next_at=at + timedelta(seconds=min(self.config.source_retry_lease_seconds,
                                               (retry.deadline_at - at).total_seconds())))
        changed = await self.checkpoint(lambda: repo.change_source_retry(identity, stage, retry, reserved),
            operation="reserve_source_retry", identity=identity)
        if not changed:
            return False
        budget.remaining -= 1
        if self.metrics is not None:
            self.metrics.count("SourceRetryAttempts")
        LOGGER.info("Deferred SEC source retry started", extra={"work_id": identity, "operation": stage,
            "source_url": retry.url, "attempt_number": reserved.attempts})
        return True

    def source_recovered(self, previous, identity):
        retry = previous.source_retry
        if retry is not None and retry.active:
            if self.metrics is not None:
                self.metrics.count("SourceRetryRecoveries")
            LOGGER.info("SEC source stage recovered", extra={"work_id": identity, "operation": retry.stage,
                "source_url": retry.url, "last_404_at": retry.last_404_at.isoformat(),
                "stage_recovered_at": self.now().isoformat()})

    async def backoff(self, attempt):
        if self.metrics is not None:
            self.metrics.count("RetryAttempts")
        options = {"random_value": self.random_value} if self.random_value is not None else {}
        await self.sleep(self.policy.delay(attempt, **options))

    async def checkpoint(self, action, *, operation, identity):
        """Replay the same logical action, including its original timestamp."""
        for attempt in range(1, self.config.checkpoint_attempts + 1):
            try:
                result = await action()
                if attempt > 1:
                    LOGGER.info("Checkpoint recovered", extra={"operation": operation, "work_id": identity,
                                                               "attempt_number": attempt})
                return result
            except Exception as exc:
                will_retry = retryable(exc) and attempt < self.config.checkpoint_attempts
                LOGGER.warning("Checkpoint failed", extra={"operation": operation, "work_id": identity,
                    "attempt_number": attempt, "error_type": type(exc).__name__, "will_retry": will_retry})
                if not will_retry:
                    raise
                await self.backoff(attempt)

    async def failure(self, repo, identity, stage, error, progress):
        from finbot_ingestion.domain.validation import utc_datetime
        at = utc_datetime(self.now(), "failure timestamp")
        if progress.failure_at is not None:
            at = max(at, progress.failure_at + timedelta(microseconds=1))
        source = None
        if ((self.config.source_retry_enabled or (progress.source_retry is not None and progress.source_retry.active))
                and stage in {"ENUMERATE", "ACQUIRE"}
                and isinstance(error, SECHTTPError) and error.status_code == 404):
            source = failed_retry(progress.source_retry, stage=stage, url=error.url, at=at,
                config=self.config, random_value=self.random_value or random.random)
        terminal = not retryable(error) or (source is not None and source.phase == "exhausted")
        maximum = (progress.failures(stage) + 2 if source is not None and not terminal
                   else self.config.max_stage_failures)
        will_retry = not terminal and (source is not None or progress.failures(stage) + 1 < maximum)
        LOGGER.warning("Workflow attempt failed", extra={"operation": stage, "work_id": identity,
            "attempt_number": progress.failures(stage) + 1, "error_type": type(error).__name__,
            "error_message": str(error)[:2048], "will_retry": will_retry,
            "http_status": error.status_code if isinstance(error, SECHTTPError) else None,
            "next_source_retry_at": source.next_at.isoformat() if source is not None else None})
        options = {"source_retry": source, "expected_failures": progress.failures(stage)} if source is not None else {}
        await self.checkpoint(lambda: repo.record_stage_failure(identity, stage, str(error) or type(error).__name__, at,
            max_failures=maximum, error_type=type(error).__name__, terminal=terminal, **options),
            operation="record_stage_failure", identity=identity)
        if self.metrics is not None:
            current = await repo.get_checkpoint(identity)
            if current is not None and current.terminal_at is not None and progress.terminal_at is None:
                self.metrics.count("TerminalFailures")
        return source is not None and source.phase == "waiting"
