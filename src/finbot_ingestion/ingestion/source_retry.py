"""One persisted schedule per SEC availability episode; no sleeping workers."""

from dataclasses import replace
from datetime import timedelta

from finbot_ingestion.domain.source_retry import SourceRetry

OFFSETS = (60, 120, 300, 600, 1200, 2400, 3600)


def failed_retry(previous, *, stage, url, at, config, random_value):
    retry = previous if previous is not None and previous.active and previous.stage == stage else None
    if retry is None:
        retry = SourceRetry(stage, at, at, at + timedelta(seconds=config.source_retry_window_seconds), at, url)
    else:
        retry = replace(retry, last_404_at=at, url=url,
                        rapid_failures=retry.rapid_failures + (retry.phase == "rapid"))
    if at >= retry.deadline_at or retry.attempts >= config.source_retry_max_attempts:
        return replace(retry, phase="exhausted", finished_at=at)
    if retry.phase == "rapid" and retry.rapid_failures < config.max_stage_failures:
        return retry
    # Absolute offsets preserve the original recovery window. Positive jitter
    # never schedules earlier than the nominal offset; it is drawn only on failure.
    schedule = OFFSETS + tuple(range(7200, config.source_retry_window_seconds, 3600))
    offsets = [offset for offset in schedule if offset > (at - retry.first_at).total_seconds()]
    due = (retry.first_at + timedelta(seconds=offsets[0] * (1 + .1 * random_value()))
           if offsets else retry.deadline_at)
    return replace(retry, phase="waiting", next_at=min(due, retry.deadline_at))
