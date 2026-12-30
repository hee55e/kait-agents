"""Stream tool lifecycle normalization helpers (SSOT).

Contracts:
- Preserve source stream shape (string in -> string out, dict in -> dict out)
- Enforce tool lifecycle order: tool_call_start -> tool_call -> tool_result/tool_end/tool_error
- Keep deterministic event identity for legacy events without explicit IDs
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from kait_os_main.core.common.events_parts.contracts.types import EventType
from kait_os_main.core.common.events_parts.core.envelope import (
    extract_event_payload,
    normalize_event_envelope,
)
from kait_os_main.utils.json_utils import safe_json_dumps
from kait_os_main.utils.text_coercion import coerce_optional_text

_TOOL_CALL_START_EVENT = EventType.TOOL_CALL_START.value
_TOOL_CALL_EVENTS = frozenset(
    {
        EventType.TOOL_CALL.value,
        "tool_use",
        "tool_start",
    }
)
_TOOL_RESULT_EVENTS = frozenset(
    {
        EventType.TOOL_RESULT.value,
        EventType.TOOL_END.value,
        "tool_error",
    }
)
_TOOL_CONTEXT_KEYS = (
    "step",
    "processor_name",
    "group_id",
    "node_id",
    "recursion_id",
    "execution_id",
    "turn_id",
    "assistant_boundary_id",
)


def build_tool_lifecycle_state() -> dict[str, set[str]]:
    return {"started": set(), "called": set()}


def normalize_stream_event_contract(
    event_data: Any,
    *,
    state: dict[str, set[str]],
) -> list[Any]:
    """Normalize lifecycle then enforce event identity."""
    if _is_identified_non_tool_event(event_data):
        return [event_data]
    normalized_lifecycle = normalize_tool_lifecycle_stream_events(event_data, state=state)
    return [ensure_stream_event_identity(event) for event in normalized_lifecycle]


def normalize_tool_lifecycle_stream_events(
    event_data: Any,
    *,
    state: dict[str, set[str]],
) -> list[Any]:
    """Backfill missing tool_call_start/tool_call by call identity."""
    parsed = _parse_raw_event(event_data)
    if not isinstance(parsed, dict):
        return [event_data]

    event_name = coerce_optional_text(parsed.get("event"))
    if not event_name:
        return [event_data]

    payload = extract_event_payload(parsed)
    call_key, tool_name, tool_call_id = _extract_tool_lifecycle_identity(payload)
    if not call_key:
        return [event_data]

    started = state.setdefault("started", set())
    called = state.setdefault("called", set())
    emitted: list[Any] = []

    if event_name == _TOOL_CALL_START_EVENT:
        started.add(call_key)
        return [event_data]

    if event_name in _TOOL_CALL_EVENTS:
        if call_key not in started:
            synthetic_start = _build_synthetic_tool_start_payload(
                payload=payload,
                tool_name=tool_name,
                tool_call_id=tool_call_id,
            )
            emitted.append(
                _encode_event_like(
                    source_event=event_data,
                    event_name=_TOOL_CALL_START_EVENT,
                    payload=synthetic_start,
                )
            )
            started.add(call_key)
        called.add(call_key)
        emitted.append(event_data)
        return emitted

    if event_name in _TOOL_RESULT_EVENTS:
        if call_key not in started:
            synthetic_start = _build_synthetic_tool_start_payload(
                payload=payload,
                tool_name=tool_name,
                tool_call_id=tool_call_id,
            )
            emitted.append(
                _encode_event_like(
                    source_event=event_data,
                    event_name=_TOOL_CALL_START_EVENT,
                    payload=synthetic_start,
                )
            )
            started.add(call_key)
        if call_key not in called:
            synthetic_call = _build_synthetic_tool_call_payload(
                payload=payload,
                tool_name=tool_name,
                tool_call_id=tool_call_id,
            )
            emitted.append(
                _encode_event_like(
                    source_event=event_data,
                    event_name=EventType.TOOL_CALL.value,
                    payload=synthetic_call,
                )
            )
            called.add(call_key)
        emitted.append(event_data)
        return emitted

    return [event_data]


def ensure_stream_event_identity(event_data: Any) -> Any:
    """Ensure `id`/`data.event_id` are always present for string SSE payloads."""
    if not isinstance(event_data, str):
        return event_data

    parsed = _parse_raw_event(event_data)
    if not isinstance(parsed, dict):
        return event_data

    event_name = coerce_optional_text(parsed.get("event"))
    if not event_name:
        return event_data

    payload = extract_event_payload(parsed)
    explicit_event_id = _resolve_explicit_event_id(parsed)
    if explicit_event_id is None:
        explicit_event_id = (
            f"legacy_{hashlib.sha1(event_data.encode('utf-8'), usedforsecurity=False).hexdigest()}"
        )

    return _encode_event_like(
        source_event=event_data,
        event_name=event_name,
        payload=payload,
        event_id=explicit_event_id,
    )


def _is_identified_non_tool_event(event_data: Any) -> bool:
    parsed = _parse_raw_event(event_data)
    if not isinstance(parsed, dict):
        return False

    event_name = coerce_optional_text(parsed.get("event"))
    if not event_name:
        return False
    if event_name == _TOOL_CALL_START_EVENT or event_name in _TOOL_CALL_EVENTS or event_name in _TOOL_RESULT_EVENTS:
        return False
    if _resolve_explicit_event_id(parsed) is None:
        return False
    return True


def _parse_raw_event(event_data: Any) -> dict[str, Any] | None:
    if isinstance(event_data, Mapping):
        return dict(event_data)

    if isinstance(event_data, bytes):
        try:
            event_data = event_data.decode("utf-8")
        except Exception:
            return None

    if not isinstance(event_data, str):
        return None

    payload = event_data.strip()
    if payload.startswith("data:"):
        payload = payload.split(":", 1)[1].strip()
    if not payload:
        return None
    try:
        parsed = json.loads(payload)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, Mapping):
        return None
    return dict(parsed)


def _resolve_explicit_event_id(parsed_event: dict[str, Any]) -> str | None:
    for key in ("id", "event_id"):
        resolved = coerce_optional_text(parsed_event.get(key))
        if resolved:
            return resolved

    nested_data = parsed_event.get("data")
    if isinstance(nested_data, Mapping):
        for key in ("id", "event_id"):
            resolved = coerce_optional_text(nested_data.get(key))
            if resolved:
                return resolved
    return None


def _extract_tool_lifecycle_identity(
    payload: dict[str, Any],
) -> tuple[str | None, str | None, str | None]:
    tool_name = coerce_optional_text(payload.get("tool_name")) or coerce_optional_text(payload.get("name"))
    tool_call_id = (
        coerce_optional_text(payload.get("tool_call_id"))
        or coerce_optional_text(payload.get("call_id"))
        or coerce_optional_text(payload.get("tool_use_id"))
        or coerce_optional_text(payload.get("id"))
    )
    if tool_call_id:
        return f"id:{tool_call_id}", tool_name, tool_call_id
    if not tool_name:
        return None, None, None

    context_parts = [tool_name]
    for key in ("recursion_id", "group_id", "node_id", "processor_name", "step"):
        context_parts.append(coerce_optional_text(payload.get(key)) or "")
    return "anon:" + "|".join(context_parts), tool_name, None


def _build_synthetic_tool_start_payload(
    *,
    payload: dict[str, Any],
    tool_name: str | None,
    tool_call_id: str | None,
) -> dict[str, Any]:
    start_payload: dict[str, Any] = {}
    if tool_name:
        start_payload["tool_name"] = tool_name
    if tool_call_id:
        start_payload["tool_call_id"] = tool_call_id
    for key in _TOOL_CONTEXT_KEYS:
        if key in payload:
            start_payload[key] = payload[key]
    return start_payload


def _build_synthetic_tool_call_payload(
    *,
    payload: dict[str, Any],
    tool_name: str | None,
    tool_call_id: str | None,
) -> dict[str, Any]:
    call_payload: dict[str, Any] = {}
    if tool_name:
        call_payload["tool_name"] = tool_name
    if tool_call_id:
        call_payload["tool_call_id"] = tool_call_id

    if "arguments" in payload:
        call_payload["arguments"] = payload.get("arguments")
    elif "tool_args" in payload:
        call_payload["tool_args"] = payload.get("tool_args")

    for key in _TOOL_CONTEXT_KEYS:
        if key in payload:
            call_payload[key] = payload[key]
    return call_payload


def _encode_event_like(
    *,
    source_event: Any,
    event_name: str,
    payload: dict[str, Any],
    event_id: str | None = None,
) -> Any:
    if isinstance(source_event, Mapping):
        output: dict[str, Any] = {"event": event_name, "data": payload}
        if event_id:
            output["id"] = event_id
        return output

    envelope_input: dict[str, Any] = {"event": event_name, "data": payload}
    if event_id:
        envelope_input["id"] = event_id
    normalized = normalize_event_envelope(envelope_input)
    if isinstance(normalized, dict):
        return safe_json_dumps(normalized, ensure_ascii=False)
    return safe_json_dumps(envelope_input, ensure_ascii=False)


__all__ = [
    "build_tool_lifecycle_state",
    "normalize_tool_lifecycle_stream_events",
    "ensure_stream_event_identity",
    "normalize_stream_event_contract",
]
