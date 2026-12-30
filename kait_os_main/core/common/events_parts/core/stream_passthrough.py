"""SSE passthrough normalization helpers (SSOT)."""

from __future__ import annotations

import json
from collections.abc import Mapping

from kait_os_main.utils.json_utils import safe_json_dumps

from .envelope import normalize_event_envelope
from .tool_lifecycle import normalize_stream_event_contract


def _decode_event_mapping(event_data: object) -> Mapping[str, object] | None:
    if isinstance(event_data, Mapping):
        return event_data
    if not isinstance(event_data, str):
        return None
    stripped = event_data.strip()
    if not stripped.startswith("{"):
        return None
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, Mapping) else None


def to_sse_transport_event(event_data: object) -> dict[str, str] | str:
    """Convert canonical internal event envelopes to EventSourceResponse dict frames.

    Internal stream producers may emit canonical envelopes as dicts or JSON strings:
    ``{"event": name, "data": payload, "id": ...}``.

    The HTTP transport owner is ``sse-starlette``.  Therefore this adapter must
    pass a dict frame (``event``/``id``/``data``) to EventSourceResponse, not a
    pre-rendered SSE string.  This lets the transport layer generate real
    ``event:`` lines and prevents payload ``event`` fields from becoming the
    event identity fallback.
    """

    mapping = _decode_event_mapping(event_data)
    normalized = normalize_event_envelope(mapping) if mapping is not None else None
    if not isinstance(normalized, Mapping) or not normalized.get("event"):
        return event_data if isinstance(event_data, str) else safe_json_dumps(event_data, ensure_ascii=False)

    frame: dict[str, str] = {
        "event": str(normalized["event"]),
        "data": safe_json_dumps(normalized.get("data"), ensure_ascii=False),
    }
    event_id = normalized.get("id")
    if event_id is not None:
        frame["id"] = str(event_id)
    return frame


def ensure_sse_event_string(event_data: object) -> str:
    """Compatibility helper for legacy string-only SSE passthrough call sites.

    Binding and ephemeral stream paths still parse canonical envelopes from the
    ``data:`` payload before yielding the string to their response owner.  Keep
    this helper data-only so those call sites do not accidentally depend on the
    transport-level ``event:`` line contract used by ``EventSourceResponse`` dict
    frames in the conversation stream router.
    """

    mapping = _decode_event_mapping(event_data)
    normalized = normalize_event_envelope(mapping) if mapping is not None else None
    if isinstance(normalized, Mapping):
        return f"data: {safe_json_dumps(normalized, ensure_ascii=False)}\n\n"
    if isinstance(event_data, str):
        return event_data if event_data.endswith("\n\n") else f"{event_data}\n\n"
    return f"data: {safe_json_dumps(event_data, ensure_ascii=False)}\n\n"


def normalize_stream_events_for_sse_passthrough(
    event_data: object,
    *,
    tool_lifecycle_state: dict[str, set[str]],
) -> list[str]:
    normalized_stream_events = normalize_stream_event_contract(
        event_data,
        state=tool_lifecycle_state,
    )
    return [ensure_sse_event_string(event) for event in normalized_stream_events]


__all__ = [
    "ensure_sse_event_string",
    "normalize_stream_events_for_sse_passthrough",
    "to_sse_transport_event",
]
