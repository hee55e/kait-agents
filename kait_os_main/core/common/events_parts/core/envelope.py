"""Shared helpers for execution event envelope normalization.

Single Source of Truth for mixed-shape event handling:
- Canonical envelope: {"event": str, "data": dict, ...meta}
- Backward compatibility: merges deprecated top-level payload fields into ``data``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from contextvars import ContextVar, Token
from typing import Any
from uuid import uuid4

from kait_os_main.utils.text_coercion import coerce_optional_text

_RESERVED_TOP_LEVEL_KEYS = {"event", "data", "timestamp", "id", "event_id"}
_TRACE_EXECUTION_KEY = "execution_id"
_TRACE_TURN_KEY = "turn_id"
_TRACE_ASSISTANT_BOUNDARY_KEY = "assistant_boundary_id"
_TRACE_KEYS = (
    _TRACE_EXECUTION_KEY,
    _TRACE_TURN_KEY,
    _TRACE_ASSISTANT_BOUNDARY_KEY,
)
_EVENT_ID_KEY = "event_id"

_event_trace_context: ContextVar[dict[str, str] | None] = ContextVar("kait_event_trace_context", default=None)


def _resolve_event_id(event: Mapping[str, Any], payload: Mapping[str, Any]) -> str:
    candidates = (
        event.get("id"),
        event.get(_EVENT_ID_KEY),
        payload.get(_EVENT_ID_KEY),
        payload.get("id"),
    )
    for candidate in candidates:
        normalized = coerce_optional_text(candidate)
        if normalized:
            return normalized
    return str(uuid4())


def get_event_trace_context() -> dict[str, str]:
    """Get current request-scoped execution/turn/assistant-boundary trace context."""
    current = _event_trace_context.get()
    if not isinstance(current, Mapping):
        return {}

    cleaned: dict[str, str] = {}
    for key in _TRACE_KEYS:
        normalized = coerce_optional_text(current.get(key))
        if normalized:
            cleaned[key] = normalized
    return cleaned


def set_event_trace_context(
    *,
    execution_id: Any | None = None,
    turn_id: Any | None = None,
    assistant_boundary_id: Any | None = None,
) -> Token:
    """Set request-scoped trace context for event emission."""
    context: dict[str, str] = {}
    normalized_execution_id = coerce_optional_text(execution_id)
    normalized_turn_id = coerce_optional_text(turn_id)
    normalized_assistant_boundary_id = coerce_optional_text(assistant_boundary_id)
    if normalized_execution_id:
        context[_TRACE_EXECUTION_KEY] = normalized_execution_id
    if normalized_turn_id:
        context[_TRACE_TURN_KEY] = normalized_turn_id
    if normalized_assistant_boundary_id:
        context[_TRACE_ASSISTANT_BOUNDARY_KEY] = normalized_assistant_boundary_id
    return _event_trace_context.set(context or None)


def reset_event_trace_context(token: Token) -> None:
    """Reset trace context with previously captured token."""
    try:
        _event_trace_context.reset(token)
    except ValueError:
        # async generator finalization can run on a different task context.
        # In that case token-based reset is invalid, so clear current context.
        _event_trace_context.set(None)


def resolve_event_trace_ids(
    payload: Mapping[str, Any] | None,
    *,
    default_execution_id: Any | None = None,
    default_turn_id: Any | None = None,
) -> tuple[str | None, str | None]:
    """Resolve trace IDs with precedence: payload > defaults > context."""
    payload_execution_id = (
        coerce_optional_text(payload.get(_TRACE_EXECUTION_KEY))
        if isinstance(payload, Mapping)
        else None
    )
    payload_turn_id = (
        coerce_optional_text(payload.get(_TRACE_TURN_KEY))
        if isinstance(payload, Mapping)
        else None
    )

    context = get_event_trace_context()
    context_execution_id = coerce_optional_text(context.get(_TRACE_EXECUTION_KEY))
    context_turn_id = coerce_optional_text(context.get(_TRACE_TURN_KEY))

    resolved_execution_id = (
        payload_execution_id
        or coerce_optional_text(default_execution_id)
        or context_execution_id
    )
    resolved_turn_id = payload_turn_id or coerce_optional_text(default_turn_id) or context_turn_id
    return resolved_execution_id, resolved_turn_id


def ensure_event_trace_payload(
    payload: Mapping[str, Any] | None,
    *,
    default_execution_id: Any | None = None,
    default_turn_id: Any | None = None,
) -> dict[str, Any]:
    """Ensure payload includes at least execution_id or turn_id when available."""
    normalized_payload = dict(payload) if isinstance(payload, Mapping) else {}
    execution_id, turn_id = resolve_event_trace_ids(
        normalized_payload,
        default_execution_id=default_execution_id,
        default_turn_id=default_turn_id,
    )

    current_execution_id = coerce_optional_text(normalized_payload.get(_TRACE_EXECUTION_KEY))
    current_turn_id = coerce_optional_text(normalized_payload.get(_TRACE_TURN_KEY))
    current_assistant_boundary_id = coerce_optional_text(
        normalized_payload.get(_TRACE_ASSISTANT_BOUNDARY_KEY)
    )
    context_assistant_boundary_id = coerce_optional_text(
        get_event_trace_context().get(_TRACE_ASSISTANT_BOUNDARY_KEY)
    )

    if current_execution_id:
        normalized_payload[_TRACE_EXECUTION_KEY] = current_execution_id
    elif execution_id:
        normalized_payload[_TRACE_EXECUTION_KEY] = execution_id

    if current_turn_id:
        normalized_payload[_TRACE_TURN_KEY] = current_turn_id
    elif turn_id:
        normalized_payload[_TRACE_TURN_KEY] = turn_id

    if current_assistant_boundary_id:
        normalized_payload[_TRACE_ASSISTANT_BOUNDARY_KEY] = current_assistant_boundary_id
    elif context_assistant_boundary_id:
        normalized_payload[_TRACE_ASSISTANT_BOUNDARY_KEY] = context_assistant_boundary_id

    return normalized_payload


def _decode_nested_event_data(value: Any) -> dict[str, Any]:
    """Decode canonical nested ``data`` payloads, including transport-encoded JSON.

    Some internal stream paths hand EventSourceResponse-ready dict events across a
    Python boundary before HTTP serialization.  In that shape ``data`` is already
    a JSON string containing the real payload.  Treating that string as opaque
    erases terminal diagnostics such as ``pipeline_interrupted.reason`` and
    ``metadata.stream_error``.  Only JSON objects are promoted; scalar/string
    payloads remain non-mapping data and therefore do not become fake fields.
    """
    if isinstance(value, Mapping):
        return dict(value)
    if not isinstance(value, str):
        return {}

    payload = value.strip()
    if not payload:
        return {}
    try:
        decoded = json.loads(payload)
    except json.JSONDecodeError:
        return {}
    if isinstance(decoded, Mapping):
        return dict(decoded)
    return {}


def extract_event_payload(event: Mapping[str, Any] | None) -> dict[str, Any]:
    """Extract merged payload dict from mixed event shapes.

    Priority:
    1. Nested ``data`` dict values, including JSON-object strings produced by
       terminal SSE transport encoding
    2. Legacy top-level payload keys (only when nested key is absent)
    """
    if not isinstance(event, Mapping):
        return {}

    payload = _decode_nested_event_data(event.get("data"))

    for key, value in event.items():
        if key in _RESERVED_TOP_LEVEL_KEYS:
            continue
        payload.setdefault(key, value)

    return payload


def normalize_event_envelope(
    event: Mapping[str, Any] | None,
    *,
    default_execution_id: Any | None = None,
    default_turn_id: Any | None = None,
) -> dict[str, Any] | None:
    """Normalize event into canonical envelope shape.

    Returns ``None`` for non-mapping inputs.
    If ``event`` key is missing, returns a shallow dict copy unchanged.
    """
    if not isinstance(event, Mapping):
        return None

    event_name = event.get("event")
    if not event_name:
        return dict(event)

    normalized: dict[str, Any] = {
        "event": str(event_name),
        "data": ensure_event_trace_payload(
            extract_event_payload(event),
            default_execution_id=default_execution_id,
            default_turn_id=default_turn_id,
        ),
    }
    payload = normalized["data"] if isinstance(normalized.get("data"), dict) else {}
    event_id = _resolve_event_id(event, payload if isinstance(payload, Mapping) else {})
    if isinstance(payload, dict):
        payload[_EVENT_ID_KEY] = event_id
    normalized["id"] = event_id

    if "timestamp" in event:
        normalized["timestamp"] = event["timestamp"]

    return normalized


__all__ = [
    "extract_event_payload",
    "normalize_event_envelope",
    "get_event_trace_context",
    "set_event_trace_context",
    "reset_event_trace_context",
    "resolve_event_trace_ids",
    "ensure_event_trace_payload",
]
