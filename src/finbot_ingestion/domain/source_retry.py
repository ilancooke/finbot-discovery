"""Durable bounded SEC-404 recovery, independent of cumulative failure counts."""

from dataclasses import dataclass, fields
from datetime import datetime
from decimal import Decimal
import re
from urllib.parse import urlsplit

from .validation import utc_datetime


@dataclass(frozen=True, slots=True)
class SourceRetry:
    stage: str
    first_at: datetime
    last_404_at: datetime
    deadline_at: datetime
    next_at: datetime
    url: str
    phase: str = "rapid"
    rapid_failures: int = 1
    attempts: int = 0
    finished_at: datetime | None = None
    reservation_id: str | None = None

    def __post_init__(self):
        if self.stage not in {"ENUMERATE", "ACQUIRE"} or self.phase not in {"rapid", "waiting", "resolved", "exhausted"}:
            raise ValueError("invalid source retry stage/phase")
        for name in ("first_at", "last_404_at", "deadline_at", "next_at", "finished_at"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, utc_datetime(value, name))
        if not self.first_at <= self.last_404_at or not self.first_at < self.deadline_at:
            raise ValueError("invalid source retry observation/deadline")
        if not self.first_at <= self.next_at <= self.deadline_at:
            raise ValueError("invalid source retry due time")
        for name in ("rapid_failures", "attempts"):
            if type(getattr(self, name)) is not int or getattr(self, name) < (1 if name == "rapid_failures" else 0):
                raise ValueError("invalid source retry count")
        if (self.finished_at is not None) != (self.phase in {"resolved", "exhausted"}):
            raise ValueError("source retry completion fields must be paired")
        if self.finished_at is not None and self.finished_at < self.last_404_at:
            raise ValueError("source retry completion precedes observation")
        if self.reservation_id is not None and (not isinstance(self.reservation_id, str)
                or not re.fullmatch(r"[0-9a-f]{32}", self.reservation_id)):
            raise ValueError("invalid source retry reservation")
        if not isinstance(self.url, str) or not 1 <= len(self.url) <= 2048:
            raise ValueError("invalid source retry URL")
        parts = urlsplit(self.url)
        if (parts.scheme != "https" or parts.hostname not in {"www.sec.gov", "data.sec.gov"}
                or parts.username or parts.password or parts.port not in (None, 443)):
            raise ValueError("source retries require official HTTPS SEC URLs")

    @property
    def active(self):
        return self.phase in {"rapid", "waiting"}

    def to_record(self):
        result = {}
        for field in fields(self):
            value = getattr(self, field.name)
            if value is not None:
                result[field.name] = (value.isoformat(timespec="microseconds").replace("+00:00", "Z")
                                      if isinstance(value, datetime) else value)
        return result

    @classmethod
    def from_record(cls, value):
        if not isinstance(value, dict) or set(value) - {f.name for f in fields(cls)}:
            raise ValueError("invalid source retry record")
        required = {f.name for f in fields(cls)} - {"finished_at", "reservation_id"}
        if not required <= value.keys() or any(v is None for v in value.values()):
            raise ValueError("partial source retry record")
        values = dict(value)
        for name in ("first_at", "last_404_at", "deadline_at", "next_at", "finished_at"):
            if name in values:
                values[name] = datetime.fromisoformat(values[name])
        for name in ("rapid_failures", "attempts"):
            v = values[name]
            if isinstance(v, Decimal) and v.is_finite() and v == v.to_integral_value():
                values[name] = int(v)
        result = cls(**values)
        if result.to_record() != value:
            raise ValueError("source retry record requires canonical timestamps")
        return result
