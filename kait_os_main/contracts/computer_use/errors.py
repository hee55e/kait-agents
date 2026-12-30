from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping


class ComputerUseErrorCode(str, Enum):
    INVALID_ACTION = "invalid_action"
    INVALID_INPUT = "invalid_input"
    POLICY_DENIED = "policy_denied"
    # No usable per-call connector policy snapshot: nothing but a stop may run.
    POLICY_UNAVAILABLE = "policy_unavailable"
    PROTECTED_SURFACE = "protected_surface"
    PROTECTED_SURFACE_UNRESOLVED = "protected_surface_unresolved"
    STALE_OBSERVATION = "stale_observation"
    SCOPE_MISMATCH = "scope_mismatch"
    SESSION_INACTIVE = "session_inactive"
    UNSUPPORTED_PLATFORM = "unsupported_platform"
    OUTCOME_UNKNOWN = "outcome_unknown"

    OWNER_UNAVAILABLE = "owner_unavailable"
    CLEANUP_PENDING = "cleanup_pending"
    # The owner just ran an emergency stop: no new session starts for a short
    # time-bound window (stops keep working).
    OWNER_STOP_FENCE = "owner_stop_fence"
    # Another KAIT session holds this host computer; the first session keeps
    # it (no preemption) and this one may start once it ends.
    COMPUTER_BUSY = "computer_busy"
    # A request_access entry no longer matches the app measured now (the app,
    # its file or the policy changed since list_apps): nothing was granted.
    ACCESS_PROPOSAL_STALE = "access_proposal_stale"
    LAUNCH_TIMEOUT = "launch_timeout"

    LAUNCH_FAILED = "launch_failed"
    WINDOW_NOT_FOUND = "window_not_found"
    AMBIGUOUS_WINDOW = "ambiguous_window"
    STOPPED = "stopped"
    BACKEND_ERROR = "backend_error"


class ComputerUseGuardStop(str, Enum):
    """Stable causes of a per-event input-guard stop that is a policy decision.

    The host's input guard stops before an event for these; the same input
    would be refused again, so the result is a non-retryable policy refusal
    (``policy_denied``, or ``protected_surface`` for a secure field), never a
    backend failure. A guard that cannot *measure* something (no caption, no
    focus information) is a failure instead and keeps its own cause.
    """

    # The target window now shows KAIT's own control UI (Studio title marker).
    AGENT_CONTROL_TITLE = "agent_control_title"
    # The window that would receive a key is outside the exact target window.
    KEYBOARD_FOCUS_OUTSIDE_TARGET = "keyboard_focus_outside_target"
    # The keyboard focus is a console window another process put inside the target.
    KEYBOARD_FOCUS_IN_CONSOLE = "keyboard_focus_in_console"
    # The keyboard focus is a secure (password) field and sensitive input is off.
    SENSITIVE_FIELD_FOCUS = "sensitive_field_focus"


@dataclass(frozen=True, slots=True)
class ComputerUseErrorContract:
    """Normalized public error; never carries an unfiltered backend response."""

    code: ComputerUseErrorCode
    message: str
    hint: str | None = None
    retryable: bool = False
    details: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        try:
            normalized_code = (
                self.code
                if isinstance(self.code, ComputerUseErrorCode)
                else ComputerUseErrorCode(str(self.code))
            )
        except ValueError as exc:
            raise ValueError(f"Unknown Computer Use error code: {self.code!r}") from exc
        message = str(self.message or "").strip()
        if not message:
            raise ValueError("Computer Use error message must not be empty")
        if len(message) > 2_000:
            raise ValueError("Computer Use error message must be at most 2000 characters")
        hint = str(self.hint).strip() if self.hint is not None else None
        if hint == "":
            hint = None
        if hint is not None and len(hint) > 2_000:
            raise ValueError("Computer Use error hint must be at most 2000 characters")
        object.__setattr__(self, "code", normalized_code)
        object.__setattr__(self, "message", message)
        object.__setattr__(self, "hint", hint)
        object.__setattr__(self, "details", dict(self.details or {}))

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code.value,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.hint:
            payload["hint"] = self.hint
        if self.details:
            payload["details"] = dict(self.details)
        return payload


class ComputerUseContractError(ValueError):
    """Typed input/contract failure suitable for handler normalization."""

    def __init__(
        self,
        code: ComputerUseErrorCode,
        message: str,
        *,
        field_name: str | None = None,
        hint: str | None = None,
        retryable: bool = False,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        normalized_details = dict(details or {})
        if field_name:
            normalized_details.setdefault("field", field_name)
        self.error = ComputerUseErrorContract(
            code=code,
            message=message,
            hint=hint,
            retryable=retryable,
            details=normalized_details,
        )
        self.field_name = field_name
        super().__init__(self.error.message)

    def to_error(self) -> dict[str, Any]:
        return self.error.to_dict()


class ComputerUsePolicyError(PermissionError):
    """Fail-closed policy denial with the same normalized error envelope.

    ``retryable`` is True only when the same call can succeed later without any
    change by the caller (a temporarily unavailable policy store, a time-bound
    fence); a real denial stays non-retryable.
    """

    def __init__(
        self,
        code: ComputerUseErrorCode,
        message: str,
        *,
        hint: str | None = None,
        retryable: bool = False,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.error = ComputerUseErrorContract(
            code=code,
            message=message,
            hint=hint,
            retryable=bool(retryable),
            details=dict(details or {}),
        )
        super().__init__(self.error.message)

    def to_error(self) -> dict[str, Any]:
        return self.error.to_dict()
