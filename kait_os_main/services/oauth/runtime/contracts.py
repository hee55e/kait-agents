from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

OAuthRuntimeStatus = Literal[
    "healthy",
    "expiring",
    "cooldown",
    "reauth_required",
    "disabled",
    "unknown",
]


@dataclass(frozen=True, slots=True)
class OAuthProviderError:
    code: str
    message: str | None = None
    status_code: int | None = None
    retry_after_seconds: float | None = None
    terminal: bool = False
    quota_exceeded: bool = False
    model: str | None = None


@dataclass(frozen=True, slots=True)
class OAuthAccountRuntimeSnapshot:
    status: OAuthRuntimeStatus
    unavailable: bool
    cooldown_until: datetime | None = None
    last_error_code: str | None = None
    last_error_message: str | None = None
    last_used_at: datetime | None = None
    last_success_at: datetime | None = None
    last_failure_at: datetime | None = None
    success_count: int = 0
    failure_count: int = 0
    backoff_level: int = 0
    recent_requests: dict[str, dict[str, int]] = field(default_factory=dict)
    model_states: dict[str, dict[str, Any]] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "unavailable": self.unavailable,
            "cooldown_until": self.cooldown_until,
            "last_error_code": self.last_error_code,
            "last_used_at": self.last_used_at,
            "last_success_at": self.last_success_at,
            "last_failure_at": self.last_failure_at,
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "backoff_level": self.backoff_level,
            "recent_requests": dict(self.recent_requests),
            "model_states": dict(self.model_states),
        }
