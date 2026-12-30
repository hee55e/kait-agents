"""Cross-layer voice observability context and receipt event helpers.

The voice pipeline spans browser, Layer 2 orchestration, and Layer 5 providers.
This module owns only the small observation carrier used to join those owners in
one append-only execution trace.  It does not own voice execution, persistence,
or provider behavior.

Clock contract
--------------
- Server events use ``time.perf_counter_ns()`` and are comparable only inside
  the same process identity (run/process/pid from ``execution_trace``).
- Client events keep their browser ``performance.now()`` value and clock origin
  as data.  Server and browser wall clocks must never be subtracted directly.
- The trace writer's UTC ``timestamp`` is for serialization/search only.

Content and credentials are deliberately excluded.  Callers may record byte
counts, provider/model identifiers, segment identifiers, and safe error codes,
but never transcript text, synthesized text, audio bytes, or secrets.
"""

from __future__ import annotations

import math
import re
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, Iterator, Mapping

from .execution_trace import emit_execution_trace

VOICE_OBSERVATION_SCHEMA = "kait.voice_observation.v1"
VOICE_OBSERVATION_PHASE = "voice.observation"
SERVER_CLOCK_DOMAIN = "server_process_monotonic"
CLIENT_CLOCK_DOMAIN = "client_performance"

_VOICE_CORRELATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

_CLIENT_NUMERIC_FIELDS = frozenset(
    {
        "chunk_bytes",
        "chunk_index",
        "decode_seq",
        "duration_ms",
        "sample_rate",
        "channel_count",
        "schedule_seq",
        "start_at_context_s",
        "current_context_s",
        "lead_ms",
        "peak",
        "elapsed_ms",
    }
)
_CLIENT_BOOLEAN_FIELDS = frozenset({"segment_is_last"})
_CLIENT_ENUM_FIELDS: dict[str, frozenset[str]] = {
    "observer_kind": frozenset({"analyser"}),
    "reason": frozenset(
        {
            "timeout",
            "interrupted",
            "context_closed",
            "context_replaced",
            "observer_unavailable",
            "no_source",
            "playback_ended",
            "unmounted",
        }
    ),
}


def sanitize_client_voice_observation_fields(fields: Mapping[str, Any] | None) -> dict[str, Any]:
    """Keep only finite content-free client observation scalars."""

    if not isinstance(fields, Mapping):
        return {}
    sanitized: dict[str, Any] = {}
    for raw_key, value in fields.items():
        key = str(raw_key)
        if key in _CLIENT_NUMERIC_FIELDS and isinstance(value, (int, float)) and not isinstance(value, bool):
            number = float(value)
            if math.isfinite(number) and number >= 0:
                sanitized[key] = value
            continue
        if key in _CLIENT_BOOLEAN_FIELDS and isinstance(value, bool):
            sanitized[key] = value
            continue
        allowed = _CLIENT_ENUM_FIELDS.get(key)
        if allowed is not None and isinstance(value, str) and value in allowed:
            sanitized[key] = value
    return sanitized


@dataclass(slots=True)
class VoiceObservationContext:
    """Request-scoped correlation fields plus thread-safe first-event guards."""

    fields: dict[str, Any]
    attempt_started_monotonic_ns: int
    _seen_keys: set[str] = field(default_factory=set, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def child(self, **fields: Any) -> "VoiceObservationContext":
        merged = dict(self.fields)
        merged.update({key: value for key, value in fields.items() if value is not None})
        return VoiceObservationContext(
            fields=merged,
            attempt_started_monotonic_ns=self.attempt_started_monotonic_ns,
            _seen_keys=self._seen_keys,
            _lock=self._lock,
        )

    def emit(
        self,
        event: str,
        *,
        status: str = "info",
        once_key: str | None = None,
        clock_domain: str = SERVER_CLOCK_DOMAIN,
        monotonic_ns: int | None = None,
        **fields: Any,
    ) -> bool:
        """Emit one safe observation fact; return False when a once-key repeats."""

        normalized_event = str(event or "").strip()
        if not normalized_event:
            return False

        if once_key:
            normalized_once_key = str(once_key).strip()
            if normalized_once_key:
                with self._lock:
                    if normalized_once_key in self._seen_keys:
                        return False
                    self._seen_keys.add(normalized_once_key)

        observed_monotonic_ns = int(monotonic_ns or time.perf_counter_ns())
        payload = dict(self.fields)
        payload.update({key: value for key, value in fields.items() if value is not None})
        payload.update(
            {
                "schema_version": VOICE_OBSERVATION_SCHEMA,
                "event": normalized_event,
                "clock_domain": str(clock_domain or SERVER_CLOCK_DOMAIN),
                "monotonic_ns": observed_monotonic_ns,
                "attempt_elapsed_ms": max(
                    0.0,
                    (observed_monotonic_ns - self.attempt_started_monotonic_ns) / 1_000_000,
                ),
            }
        )
        emit_execution_trace(VOICE_OBSERVATION_PHASE, status=status, **payload)
        return True


_CURRENT_VOICE_OBSERVATION: ContextVar[VoiceObservationContext | None] = ContextVar(
    "kait_voice_observation_context",
    default=None,
)


def normalize_voice_correlation_id(value: Any, *, field_name: str) -> str | None:
    """Normalize one public correlation identifier without granting authority.

    Correlation identifiers are opaque trace join keys.  They must never be
    interpreted as execution/session authority, and public adapters must inject
    them into server-owned metadata only after this validation step.
    """

    if value is None:
        return None
    normalized = str(value).strip()
    if not normalized:
        return None
    if not _VOICE_CORRELATION_ID_RE.fullmatch(normalized):
        raise ValueError(f"{field_name} must be 1-128 safe correlation characters")
    return normalized


def get_voice_observation_context() -> VoiceObservationContext | None:
    return _CURRENT_VOICE_OBSERVATION.get()


def bind_voice_observation_context(
    *,
    capture_id: str | None = None,
    turn_id: str | None = None,
    playback_id: str | None = None,
    transport: str | None = None,
    user_id: str | None = None,
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    attempt_started_monotonic_ns: int | None = None,
    fields: Mapping[str, Any] | None = None,
) -> Token[VoiceObservationContext | None]:
    """Bind/extend one voice attempt context and return its reset token."""

    parent = get_voice_observation_context()
    merged = dict(parent.fields) if parent is not None else {}
    candidates = {
        "capture_id": capture_id,
        "turn_id": turn_id,
        "playback_id": playback_id,
        "transport": transport,
        "user_id": user_id,
        "session_id": session_id,
        "ai_instance_id": ai_instance_id,
    }
    merged.update({key: value for key, value in candidates.items() if value is not None})
    if isinstance(fields, Mapping):
        merged.update({str(key): value for key, value in fields.items() if value is not None})

    origin = (
        int(attempt_started_monotonic_ns)
        if attempt_started_monotonic_ns is not None
        else (parent.attempt_started_monotonic_ns if parent is not None else time.perf_counter_ns())
    )
    if parent is not None:
        context = parent.child(**merged)
    else:
        context = VoiceObservationContext(fields=merged, attempt_started_monotonic_ns=origin)
    return _CURRENT_VOICE_OBSERVATION.set(context)


def reset_voice_observation_context(token: Token[VoiceObservationContext | None]) -> None:
    _CURRENT_VOICE_OBSERVATION.reset(token)


@contextmanager
def voice_observation_scope(**kwargs: Any) -> Iterator[VoiceObservationContext]:
    token = bind_voice_observation_context(**kwargs)
    try:
        context = get_voice_observation_context()
        if context is None:  # pragma: no cover - ContextVar set is deterministic
            raise RuntimeError("voice observation context was not bound")
        yield context
    finally:
        reset_voice_observation_context(token)


def emit_voice_observation(
    event: str,
    *,
    status: str = "info",
    once_key: str | None = None,
    clock_domain: str = SERVER_CLOCK_DOMAIN,
    monotonic_ns: int | None = None,
    **fields: Any,
) -> bool:
    """Emit through the current request context when one is bound."""

    context = get_voice_observation_context()
    if context is None:
        return False
    return context.emit(
        event,
        status=status,
        once_key=once_key,
        clock_domain=clock_domain,
        monotonic_ns=monotonic_ns,
        **fields,
    )


def emit_client_voice_observation(
    *,
    event: str,
    capture_id: str | None,
    turn_id: str | None,
    playback_id: str | None,
    transport: str | None,
    client_monotonic_ms: float | None,
    client_time_origin_ms: float | None,
    user_id: str | None = None,
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    fields: Mapping[str, Any] | None = None,
    status: str = "info",
) -> None:
    """Persist a browser-clock fact without pretending it shares the server clock."""

    payload: dict[str, Any] = {
        "schema_version": VOICE_OBSERVATION_SCHEMA,
        "event": str(event or "unknown"),
        "clock_domain": CLIENT_CLOCK_DOMAIN,
        "capture_id": capture_id,
        "turn_id": turn_id,
        "playback_id": playback_id,
        "transport": transport,
        "user_id": user_id,
        "session_id": session_id,
        "ai_instance_id": ai_instance_id,
        "client_monotonic_ms": client_monotonic_ms,
        "client_time_origin_ms": client_time_origin_ms,
        "server_received_monotonic_ns": time.perf_counter_ns(),
    }
    payload.update(sanitize_client_voice_observation_fields(fields))
    emit_execution_trace(VOICE_OBSERVATION_PHASE, status=status, **payload)


def build_voice_failure_fields(
    *,
    stage: str,
    category: str,
    safe_code: str,
    retryable: bool,
    error: BaseException | None = None,
) -> dict[str, Any]:
    """Build the content-free failure projection shared by backend owners."""

    return {
        "failure_stage": str(stage or "unknown"),
        "failure_category": str(category or "internal"),
        "failure_safe_code": str(safe_code or "voice_internal_error"),
        "failure_retryable": bool(retryable),
        "error_type": type(error).__name__ if error is not None else None,
    }


__all__ = [
    "CLIENT_CLOCK_DOMAIN",
    "SERVER_CLOCK_DOMAIN",
    "VOICE_OBSERVATION_PHASE",
    "VOICE_OBSERVATION_SCHEMA",
    "VoiceObservationContext",
    "bind_voice_observation_context",
    "build_voice_failure_fields",
    "emit_client_voice_observation",
    "emit_voice_observation",
    "get_voice_observation_context",
    "normalize_voice_correlation_id",
    "sanitize_client_voice_observation_fields",
    "reset_voice_observation_context",
    "voice_observation_scope",
]
