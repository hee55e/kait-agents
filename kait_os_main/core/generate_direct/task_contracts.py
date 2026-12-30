from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote
from uuid import UUID

GenerateTaskScope = Literal["user", "session", "ai", "execution"]
GenerateTaskExecutionMode = Literal["sync", "async", "sync_or_task"]

GENERATE_TASK_STATUSES: tuple[str, ...] = (
    "accepted",
    "queued",
    "running",
    "submitted",
    "provider_waiting",
    "materializing",
    "completed",
    "failed",
    "timeout",
    "cancel_requested",
    "cancelled",
    "expired",
)

GENERATE_TASK_ACTIVE_STATUSES: frozenset[str] = frozenset(
    {
        "accepted",
        "queued",
        "running",
        "submitted",
        "provider_waiting",
        "materializing",
        "cancel_requested",
    }
)

GENERATE_TASK_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {
        "completed",
        "failed",
        "timeout",
        "cancelled",
        "expired",
    }
)

GENERATE_TASK_SCOPE_VALUES: tuple[str, ...] = ("user", "session", "ai", "execution")
GENERATE_TASK_EXECUTION_MODES: tuple[str, ...] = ("sync", "async", "sync_or_task")

_ALLOWED_STATUS_TRANSITIONS: dict[str, frozenset[str]] = {
    "accepted": frozenset({"accepted", "queued", "running", "failed", "timeout", "cancel_requested", "cancelled", "expired"}),
    "queued": frozenset({"queued", "running", "failed", "timeout", "cancel_requested", "cancelled", "expired"}),
    "running": frozenset(
        {"running", "submitted", "provider_waiting", "materializing", "completed", "failed", "timeout", "cancel_requested"}
    ),
    "submitted": frozenset(
        {"submitted", "running", "provider_waiting", "materializing", "completed", "failed", "timeout", "cancel_requested"}
    ),
    "provider_waiting": frozenset(
        {
            "provider_waiting",
            "running",
            "submitted",
            "materializing",
            "completed",
            "failed",
            "timeout",
            "cancel_requested",
            "expired",
        }
    ),
    "materializing": frozenset({"materializing", "completed", "failed", "timeout", "cancel_requested"}),
    "cancel_requested": frozenset({"cancel_requested", "cancelled", "failed", "timeout", "expired"}),
    "completed": frozenset({"completed"}),
    "failed": frozenset({"failed"}),
    "timeout": frozenset({"timeout"}),
    "cancelled": frozenset({"cancelled"}),
    "expired": frozenset({"expired"}),
}


@dataclass(slots=True)
class GenerateTaskStorageError(RuntimeError):
    """Structured GenerateTask storage/runtime error payload carrier."""

    code: str
    message: str
    retryable: bool = False
    retry_after_ms: int | None = None
    detail: dict[str, object] | None = None

    def __str__(self) -> str:  # pragma: no cover - dataclass repr is not the contract
        return self.message

    def to_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "success": False,
            "ok": False,
            "error_code": self.code,
            "error": self.message,
            "retryable": bool(self.retryable),
        }
        if self.retry_after_ms is not None:
            payload["retry_after_ms"] = self.retry_after_ms
        if self.detail is not None:
            payload["detail"] = self.detail
        return payload


def generate_task_error(
    code: str,
    message: str,
    *,
    retryable: bool = False,
    retry_after_ms: int | None = None,
    detail: dict[str, object] | None = None,
) -> dict[str, object]:
    return GenerateTaskStorageError(
        code=code,
        message=message,
        retryable=retryable,
        retry_after_ms=retry_after_ms,
        detail=detail,
    ).to_payload()


def normalize_generate_task_status(value: str) -> str:
    status = str(value or "").strip().lower()
    if status not in GENERATE_TASK_STATUSES:
        raise ValueError(f"unsupported GenerateTask status: {value}")
    return status


def is_generate_task_terminal(status: str) -> bool:
    return normalize_generate_task_status(status) in GENERATE_TASK_TERMINAL_STATUSES


def is_generate_task_active(status: str) -> bool:
    return normalize_generate_task_status(status) in GENERATE_TASK_ACTIVE_STATUSES


def can_transition_generate_task_status(current_status: str, next_status: str) -> bool:
    current = normalize_generate_task_status(current_status)
    next_value = normalize_generate_task_status(next_status)
    return next_value in _ALLOWED_STATUS_TRANSITIONS[current]


def validate_generate_task_transition(current_status: str, next_status: str) -> None:
    if not can_transition_generate_task_status(current_status, next_status):
        raise GenerateTaskStorageError(
            code="generate_task_invalid_transition",
            message=f"cannot transition GenerateTask from {current_status!r} to {next_status!r}",
            retryable=False,
            detail={"current_status": current_status, "next_status": next_status},
        )


def normalize_generate_task_execution_mode(value: str | None) -> GenerateTaskExecutionMode:
    mode = str(value or "sync").strip().lower()
    if mode not in GENERATE_TASK_EXECUTION_MODES:
        raise ValueError(f"unsupported GenerateTask execution_mode: {value}")
    return mode  # type: ignore[return-value]


def normalize_generate_task_scope(value: str | None, *, session_id: UUID | str | None = None) -> GenerateTaskScope:
    if value is None or str(value).strip() == "":
        return "session" if session_id else "user"
    scope = str(value).strip().lower()
    if scope not in GENERATE_TASK_SCOPE_VALUES:
        raise ValueError(f"unsupported GenerateTask scope: {value}")
    return scope  # type: ignore[return-value]


def normalize_generate_task_idempotency_key(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _normalize_scope_selector(selector: object) -> str | None:
    if selector is None:
        return None
    text = str(selector).strip()
    if not text:
        return None
    return quote(text, safe="._-")


def _required_scope_id(scope: str, *, user_id: UUID | str | None, session_id: UUID | str | None, ai_instance_id: UUID | str | None, execution_id: UUID | str | None) -> str | None:
    if scope == "user":
        return str(user_id) if user_id else None
    if scope == "session":
        return str(session_id) if session_id else None
    if scope == "ai":
        return str(ai_instance_id) if ai_instance_id else None
    if scope == "execution":
        return str(execution_id) if execution_id else None
    return None


def build_generate_task_scope_key(
    scope: str,
    *,
    user_id: UUID | str | None,
    session_id: UUID | str | None = None,
    ai_instance_id: UUID | str | None = None,
    execution_id: UUID | str | None = None,
    selector: object = None,
) -> str:
    normalized_scope = normalize_generate_task_scope(scope, session_id=session_id)
    scope_id = _required_scope_id(
        normalized_scope,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=execution_id,
    )
    if not scope_id:
        raise GenerateTaskStorageError(
            code="generate_task_missing_scope_binding",
            message=f"{normalized_scope}_id is required for GenerateTask scope={normalized_scope}",
            retryable=False,
            detail={"scope": normalized_scope},
        )
    base = f"{normalized_scope}:{scope_id}"
    normalized_selector = _normalize_scope_selector(selector)
    if normalized_selector:
        return f"{base}::{normalized_selector}"
    return base


def require_allowed_statuses(statuses: Iterable[str] | None) -> set[str] | None:
    if statuses is None:
        return None
    return {normalize_generate_task_status(status) for status in statuses}
