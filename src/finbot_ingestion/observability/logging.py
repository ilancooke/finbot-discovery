"""Allowlisted structured fields; never print arbitrary provider/SDK payloads."""

from datetime import datetime, timezone
import json
import logging
import sys
from urllib.parse import urlsplit, urlunsplit

FIELDS = frozenset(("operation", "cik", "ticker", "accession_number", "artifact_id", "work_id",
    "attempt_number", "http_status", "error_type", "will_retry", "provider", "sync_kind", "event_count",
    "cancelled_count", "company_count", "start_date", "end_date", "change", "expected_date",
    "time_of_day", "previous_date", "previous_time_of_day", "reason", "policy_version", "task", "failure_id", "selection_decision",
    "source_url", "next_source_retry_at", "last_404_at", "stage_recovered_at"))


class JSONFormatter(logging.Formatter):
    def format(self, record):
        # Exception messages may contain provider URLs/credentials; types suffice.
        result = {"timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
                  "service": "finbot-ingestion", "level": record.levelname, "logger": record.name,
                  "message": record.getMessage() if record.name.startswith("finbot_ingestion") else "External library log"}
        for name in FIELDS:
            value = getattr(record, name, None)
            if name == "source_url" and value is not None:
                try:
                    url = urlsplit(value)
                    if (url.scheme != "https" or url.hostname not in {"www.sec.gov", "data.sec.gov"}
                            or url.username or url.password or url.port not in (None, 443)):
                        continue
                    value = urlunsplit((url.scheme, url.netloc, url.path, "", ""))
                except (ValueError, TypeError, AttributeError):
                    continue
            if value is not None and isinstance(value, (str, int, float, bool)):
                result[name] = value[:2048] if isinstance(value, str) else value
        if record.exc_info:
            result["error_type"] = record.exc_info[0].__name__
        return json.dumps(result, allow_nan=False)


def configure_logging(level="INFO"):
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JSONFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
