from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from kait_os_main.core.common.enums import RuntimeTransitionReason, runtime_transition_reason_value
from kait_os_main.core.orchestration.graph.execution.context_keys import METABOLIC_IDLE_TIMEOUT_SEC

RUNTIME_YIELD_STATE_KEY = "_runtime_yield"
RUNTIME_YIELD_REASON_KEY = "reason"
RUNTIME_YIELD_WAKE_ON_KEY = "wake_on"
RUNTIME_YIELD_VISIBILITY_KEY = "visibility"
RUNTIME_YIELD_NOTE_KEY = "note"
RUNTIME_YIELD_MIN_SLEEP_MS_KEY = "min_sleep_ms"
RUNTIME_YIELD_MAX_SLEEP_MS_KEY = "max_sleep_ms"

_ALLOWED_VISIBILITY = {"silent", "runtime_status"}


@dataclass(frozen=True)
class RuntimeYieldDecision:
    """Internal Layer 2 runtime-yield decision.

    The decision is runtime control data. It must not be materialized as a
    canonical_turn_transcript row, completed chat message, or durable tool-result
    row merely because an idle wait was requested.
    """

    reason: str
    min_sleep_ms: int | None = None
    max_sleep_ms: int | None = None
    wake_on: tuple[str, ...] = field(default_factory=tuple)
    visibility: str = "silent"
    note: str | None = None

    def to_runtime_state(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            RUNTIME_YIELD_REASON_KEY: self.reason,
            RUNTIME_YIELD_WAKE_ON_KEY: list(self.wake_on),
            RUNTIME_YIELD_VISIBILITY_KEY: self.visibility,
        }
        if self.min_sleep_ms is not None:
            payload[RUNTIME_YIELD_MIN_SLEEP_MS_KEY] = self.min_sleep_ms
        if self.max_sleep_ms is not None:
            payload[RUNTIME_YIELD_MAX_SLEEP_MS_KEY] = self.max_sleep_ms
        if self.note:
            payload[RUNTIME_YIELD_NOTE_KEY] = self.note
        return payload


def _normalize_optional_milliseconds(value: Any) -> int | None:
    if value is None:
        return None
    if not isinstance(value, (int, float)):
        return None
    return max(0, int(value))


def build_runtime_yield_decision(
    *,
    reason: str,
    min_sleep_ms: Any = None,
    max_sleep_ms: Any = None,
    wake_on: Any = None,
    visibility: str = "silent",
    note: str | None = None,
) -> RuntimeYieldDecision:
    normalized_reason = runtime_transition_reason_value(reason) or RuntimeTransitionReason.YIELD_NO_USEFUL_WORK.value
    normalized_visibility = str(visibility or "").strip() or "silent"
    if normalized_visibility not in _ALLOWED_VISIBILITY:
        normalized_visibility = "silent"

    normalized_wake_on: tuple[str, ...]
    if isinstance(wake_on, (list, tuple, set)):
        normalized_wake_on = tuple(item for item in (str(value or "").strip() for value in wake_on) if item)
    else:
        normalized_wake_on = ()

    return RuntimeYieldDecision(
        reason=normalized_reason,
        min_sleep_ms=_normalize_optional_milliseconds(min_sleep_ms),
        max_sleep_ms=_normalize_optional_milliseconds(max_sleep_ms),
        wake_on=normalized_wake_on,
        visibility=normalized_visibility,
        note=str(note).strip() if note not in (None, "") else None,
    )


def _ctx_cache_dict(ctx: object) -> dict[str, Any]:
    cache_dict = getattr(ctx, "cache_dict", None)
    if callable(cache_dict):
        try:
            value = cache_dict()
            if isinstance(value, dict):
                return value
        except Exception:
            pass
    run_cache = getattr(ctx, "run_cache", None)
    if isinstance(run_cache, dict):
        return run_cache
    ctx.run_cache = {}
    return ctx.run_cache


def apply_runtime_yield_decision(ctx: object, decision: RuntimeYieldDecision) -> dict[str, Any]:
    """Store runtime-yield policy on execution context without creating history.

    The graph idle-resume path already reads `METABOLIC_IDLE_TIMEOUT_SEC`; this
    helper reuses that seam for max sleep while preserving yield-specific state
    under a separate run-cache key for observability/policy.
    """

    run_cache = _ctx_cache_dict(ctx)
    state = decision.to_runtime_state()
    run_cache[RUNTIME_YIELD_STATE_KEY] = state
    if decision.max_sleep_ms is not None and decision.max_sleep_ms > 0:
        run_cache[METABOLIC_IDLE_TIMEOUT_SEC] = max(decision.max_sleep_ms / 1000.0, 0.1)
    return state


def request_runtime_yield(
    ctx: object,
    *,
    reason: str,
    min_sleep_ms: Any = None,
    max_sleep_ms: Any = None,
    wake_on: Any = None,
    visibility: str = "silent",
    note: str | None = None,
) -> RuntimeYieldDecision:
    decision = build_runtime_yield_decision(
        reason=reason,
        min_sleep_ms=min_sleep_ms,
        max_sleep_ms=max_sleep_ms,
        wake_on=wake_on,
        visibility=visibility,
        note=note,
    )
    apply_runtime_yield_decision(ctx, decision)
    return decision


__all__ = [
    "RUNTIME_YIELD_MAX_SLEEP_MS_KEY",
    "RUNTIME_YIELD_MIN_SLEEP_MS_KEY",
    "RUNTIME_YIELD_NOTE_KEY",
    "RUNTIME_YIELD_REASON_KEY",
    "RUNTIME_YIELD_STATE_KEY",
    "RUNTIME_YIELD_VISIBILITY_KEY",
    "RUNTIME_YIELD_WAKE_ON_KEY",
    "RuntimeYieldDecision",
    "apply_runtime_yield_decision",
    "build_runtime_yield_decision",
    "request_runtime_yield",
]
