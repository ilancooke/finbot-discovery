"""Policy deadlines and persisted jitter; independent of provider/AWS calls."""

from dataclasses import replace
from datetime import timedelta

import pytest

from finbot_ingestion.config import ConfigurationError
from finbot_ingestion.domain.source_retry import SourceRetry
from finbot_ingestion.ingestion.config import WorkflowConfig
from finbot_ingestion.ingestion.source_retry import failed_retry
from tests.support.dynamodb import NOW

URL = "https://www.sec.gov/Archives/edgar/data/1/test.htm"


def test_positive_jitter_is_applied_once_and_never_extends_deadline():
    config = WorkflowConfig()
    r = None
    for i in range(3):
        r = failed_retry(r, stage="ENUMERATE", url=URL, at=NOW + timedelta(seconds=i),
                         config=config, random_value=lambda: .5)
    assert r.next_at == NOW + timedelta(seconds=63)
    assert r.deadline_at == NOW + timedelta(hours=24)
    assert SourceRetry.from_record(r.to_record()) == r
    recovered = failed_retry(replace(r, attempts=1), stage="ENUMERATE", url=URL, at=r.next_at,
                             config=config, random_value=lambda: .5)
    assert recovered.next_at == NOW + timedelta(seconds=126)
    assert recovered.first_at == NOW
    at = NOW + timedelta(hours=23, minutes=59)
    last = failed_retry(recovered, stage="ENUMERATE", url=URL, at=at, config=config, random_value=lambda: 1)
    assert last.next_at == last.deadline_at


@pytest.mark.parametrize("changes", [{"source_retry_enabled": 1}, {"source_retry_window_seconds": 0},
    {"source_retry_max_attempts": 101}, {"source_retry_per_pass": 0}, {"source_retry_lease_seconds": True}])
def test_bad_workflow_configuration(changes):
    with pytest.raises(ConfigurationError):
        WorkflowConfig(**changes)


def test_environment_configuration_is_explicit():
    c = WorkflowConfig.from_env({"INGESTION_SOURCE_RETRY_ENABLED": "false", "INGESTION_SOURCE_RETRY_WINDOW_SECONDS": "7200",
        "INGESTION_SOURCE_RETRY_MAX_ATTEMPTS": "12", "INGESTION_SOURCE_RETRY_PER_PASS": "2"})
    assert not c.source_retry_enabled and c.source_retry_window_seconds == 7200
    assert c.source_retry_max_attempts == 12 and c.source_retry_per_pass == 2
    with pytest.raises(ConfigurationError):
        WorkflowConfig.from_env({"INGESTION_SOURCE_RETRY_ENABLED": "yes"})


@pytest.mark.parametrize("changes", [{"url": "https://evil.invalid/a"}, {"attempts": True},
    {"phase": "unknown"}, {"last_404_at": NOW - timedelta(seconds=1)},
    {"phase": "resolved"}, {"finished_at": NOW}, {"next_at": NOW + timedelta(days=2)}])
def test_partial_or_invalid_schedule_is_rejected(changes):
    r = SourceRetry("ENUMERATE", NOW, NOW, NOW + timedelta(days=1), NOW, URL)
    with pytest.raises(ValueError):
        replace(r, **changes)
