"""Workflow settings; independent of SEC, SDK and legacy configuration."""

from dataclasses import dataclass
import os

from finbot_ingestion.config import ConfigurationError
from .retry_policy import RetryPolicy


@dataclass(frozen=True, slots=True)
class WorkflowConfig:
    max_stage_failures: int = 3
    checkpoint_attempts: int = 3
    dead_letter_attempts: int = 3
    max_inflight_artifacts: int = 2
    recovery_page_size: int = 100
    backoff_base_seconds: float = 1
    backoff_cap_seconds: float = 30
    source_retry_enabled: bool = True
    source_retry_window_seconds: int = 86400
    source_retry_max_attempts: int = 30
    source_retry_per_pass: int = 1
    source_retry_lease_seconds: int = 300

    def __post_init__(self):
        for name in ("max_stage_failures", "checkpoint_attempts", "dead_letter_attempts",
                     "max_inflight_artifacts", "recovery_page_size", "source_retry_window_seconds",
                     "source_retry_max_attempts", "source_retry_per_pass", "source_retry_lease_seconds"):
            if type(getattr(self, name)) is not int or getattr(self, name) < 1:
                raise ConfigurationError(f"{name} must be a positive integer")
        if type(self.source_retry_enabled) is not bool:
            raise ConfigurationError("source_retry_enabled must be boolean")
        if self.source_retry_max_attempts > 100 or self.source_retry_per_pass > 100:
            raise ConfigurationError("source retry attempt/pass limits must be at most 100")
        if self.source_retry_window_seconds > 604800:
            raise ConfigurationError("source retry window must be at most seven days")
        if self.recovery_page_size > 1000:
            raise ConfigurationError("recovery_page_size must be at most 1000")
        try:
            RetryPolicy(self.max_stage_failures, self.backoff_base_seconds, self.backoff_cap_seconds)
        except ValueError as exc:
            raise ConfigurationError(str(exc)) from exc

    @classmethod
    def from_env(cls, environ=None):
        values = os.environ if environ is None else environ
        try:
            options = {name: convert(values["INGESTION_" + name.upper()])
                       for name, convert in (("max_stage_failures", int), ("checkpoint_attempts", int),
                          ("dead_letter_attempts", int), ("max_inflight_artifacts", int),
                          ("recovery_page_size", int), ("backoff_base_seconds", float),
                          ("backoff_cap_seconds", float), ("source_retry_window_seconds", int),
                          ("source_retry_max_attempts", int), ("source_retry_per_pass", int),
                          ("source_retry_lease_seconds", int))
                       if "INGESTION_" + name.upper() in values}
            if "INGESTION_SOURCE_RETRY_ENABLED" in values:
                value = values["INGESTION_SOURCE_RETRY_ENABLED"]
                text = value.lower() if isinstance(value, str) else "invalid"
                if text not in ("true", "false"):
                    raise ValueError("source retry flag must be true or false")
                options["source_retry_enabled"] = text == "true"
        except (TypeError, ValueError) as exc:
            raise ConfigurationError("invalid workflow configuration") from exc
        return cls(**options)
