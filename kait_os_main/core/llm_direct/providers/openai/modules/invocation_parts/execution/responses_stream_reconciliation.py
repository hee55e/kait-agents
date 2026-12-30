"""Reconcile already-surfaced Responses output with terminal snapshots.

Own native/reasoning identity signatures and dedupe, annotation preservation,
text suffix reconciliation and final native/content ordering. All state fields
are borrowed and read live; transport/retry, parsing, image persistence and
async event delivery stay in the stream owner.
"""
from __future__ import annotations

from typing import Protocol, cast

from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps, to_json_compatible


class ResponsesReconciliationState(Protocol):
    emitted_reasoning_snippets: set[str]
    surfaced_reasoning_item_keys: dict[str, str]
    surfaced_generic_tool_call_ids: set[str]
    streamed_text_parts: set[tuple[str, int]]
    streamed_text_by_part: dict[tuple[str, int], str]
    native_tool_activity_observed: bool
    surfaced_native_tool_event_signatures: dict[tuple[str, str, str], str]
    final_native_tool_event_suppress_keys: set[tuple[str, str, str]]


def _stable_payload_signature(payload: object) -> str:
    return safe_json_dumps(to_json_compatible(payload), sort_keys=True, ensure_ascii=True)


def _reasoning_content_signature(part: dict[str, object]) -> str:
    durable_payload = {
        key: part.get(key)
        for key in ("thinking", "summary", "encrypted_content")
        if part.get(key) not in (None, "", [])
    }
    return _stable_payload_signature(durable_payload)


def _native_tool_event_dedupe_key(event: dict[str, object]) -> tuple[str, str, str] | None:
    event_type = str(event.get("type") or "").strip()
    tool_name = str(event.get("tool_name") or event.get("provider_native_tool_name") or "").strip()
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    identity = ""
    for key in ("item_id", "tool_id", "tool_use_id", "call_id", "approval_request_id", "id"):
        value = data.get(key) if isinstance(data, dict) else None
        if isinstance(value, str) and value.strip():
            identity = value.strip()
            break
    if not identity:
        direct_id = event.get("tool_call_id") or event.get("call_id") or event.get("id")
        if isinstance(direct_id, str) and direct_id.strip():
            identity = direct_id.strip()
    if not event_type or not tool_name or not identity:
        return None
    return (event_type, tool_name, identity)


def _native_tool_event_payload_signature(event: dict[str, object]) -> str:
    payload = {
        "data": event.get("data"),
        "native_tool_provider": event.get("native_tool_provider"),
        "provider_native_tool_name": event.get("provider_native_tool_name"),
        "attribution_provider": event.get("attribution_provider"),
        "usage_observability": event.get("usage_observability"),
    }
    return _stable_payload_signature(payload)


def _remember_native_tool_events(events: list[dict[str, object]], state: ResponsesReconciliationState) -> None:
    for event in events:
        if not isinstance(event, dict):
            continue
        if not str(event.get("type") or "").startswith("native_tool_"):
            continue
        state.native_tool_activity_observed = True
        key = _native_tool_event_dedupe_key(event)
        if key is not None:
            state.surfaced_native_tool_event_signatures[key] = _native_tool_event_payload_signature(event)


def _remember_and_return_native_tool_events(
    events: list[dict[str, object]],
    state: ResponsesReconciliationState,
) -> list[dict[str, object]]:
    _remember_native_tool_events(events, state)
    return events


def _content_has_text_annotations(content: object) -> bool:
    if not isinstance(content, list):
        return False
    for part in content:
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "text":
            continue
        annotations = part.get("annotations")
        if isinstance(annotations, list) and annotations:
            return True
    return False


def _attach_text_annotations_to_content(
    content: str | list[dict[str, object]],
    annotations: list[dict[str, object]],
) -> str | list[dict[str, object]]:
    if not annotations:
        return content

    if isinstance(content, str):
        if not content:
            return content
        return [{"type": "text", "text": content, "annotations": list(annotations)}]

    if not isinstance(content, list):
        return content

    updated_parts = cast(list[dict[str, object]], clone_json_value(content))
    for part in updated_parts:
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "text":
            continue
        text = part.get("text")
        if not isinstance(text, str) or not text:
            continue
        existing_annotations = part.get("annotations")
        if isinstance(existing_annotations, list) and existing_annotations:
            return updated_parts
        part["annotations"] = list(annotations)
        return updated_parts

    return updated_parts


def _final_response_content_part_key(part: dict[str, object]) -> tuple[str, str] | None:
    part_type = str(part.get("type") or "").strip().lower()
    for key in ("id", "call_id", "tool_call_id"):
        value = part.get(key)
        if isinstance(value, str) and value.strip():
            return (part_type or "part", f"{key}:{value.strip()}")
    if part_type == "thinking":
        encrypted_content = part.get("encrypted_content")
        if isinstance(encrypted_content, str) and encrypted_content.strip():
            return ("thinking", f"encrypted:{encrypted_content.strip()}")
        thinking = part.get("thinking")
        if isinstance(thinking, str) and thinking.strip():
            return ("thinking", f"text:{thinking.strip()}")
    return None


def _filter_final_response_content_for_stream_state(
    content: str | list[dict[str, object]],
    state: ResponsesReconciliationState,
) -> str | list[dict[str, object]]:
    if not isinstance(content, list):
        return content

    filtered: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for part in content:
        if not isinstance(part, dict):
            continue
        part_type = str(part.get("type") or "").strip().lower()
        part_id = part.get("id")
        if part_type == "thinking":
            if isinstance(part_id, str) and part_id.strip():
                streamed_signature = state.surfaced_reasoning_item_keys.get(part_id.strip())
                if streamed_signature and streamed_signature == _reasoning_content_signature(part):
                    continue
            thinking = part.get("thinking")
            if (
                isinstance(thinking, str)
                and thinking.strip() in state.emitted_reasoning_snippets
                and part.get("encrypted_content") in (None, "", [])
            ):
                continue
        elif part_type == "tool_use":
            if isinstance(part_id, str) and part_id.strip() and part_id.strip() in state.surfaced_generic_tool_call_ids:
                continue

        key = _final_response_content_part_key(part)
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        filtered.append(part)

    return filtered


def _stream_text_part_key_from_final_part(part: dict[str, object]) -> tuple[str, int] | None:
    raw_key = part.get("_stream_text_part_key")
    if not isinstance(raw_key, (list, tuple)) or len(raw_key) != 2:
        return None
    item_id, content_index = raw_key
    if not isinstance(item_id, str) or not item_id.strip():
        return None
    if not isinstance(content_index, int):
        return None
    return (item_id.strip(), content_index)


def _strip_stream_text_part_keys(content: str | list[dict[str, object]]) -> str | list[dict[str, object]]:
    if not isinstance(content, list):
        return content
    stripped: list[dict[str, object]] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        next_part = cast(dict[str, object], clone_json_value(part))
        next_part.pop("_stream_text_part_key", None)
        stripped.append(next_part)
    return stripped


def _final_snapshot_content_parts_for_streamed_text(
    content: str | list[dict[str, object]],
    state: ResponsesReconciliationState,
) -> str | list[dict[str, object]]:
    if not isinstance(content, list):
        return content
    # A metadata-only carrier is meaningful only when it is the sole surviving text
    # part. A snapshot that also carries text-bearing parts describes more than one
    # message, and the durable assistant part cannot own two identities at once, so
    # those snapshots keep the previous drop-and-keep behaviour exactly.
    surviving_text_with_content = False
    for part in content:
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "text":
            continue
        if _content_has_text_annotations([part]):
            surviving_text_with_content = True
            break
        key = _stream_text_part_key_from_final_part(part)
        if key is not None and key in state.streamed_text_parts:
            streamed_text = state.streamed_text_by_part.get(key)
            final_text = part.get("text")
            if (
                streamed_text is None
                or not isinstance(final_text, str)
                or not final_text.startswith(streamed_text)
                or final_text == streamed_text
            ):
                continue
            surviving_text_with_content = True
            break
        if isinstance(part.get("text"), str) and part.get("text"):
            surviving_text_with_content = True
            break
    filtered: list[dict[str, object]] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        part_type = str(part.get("type") or "").strip().lower()
        if part_type != "text":
            filtered.append(part)
            continue
        if _content_has_text_annotations([part]):
            filtered.append(part)
            continue
        key = _stream_text_part_key_from_final_part(part)
        if key is not None and key in state.streamed_text_parts:
            streamed_text = state.streamed_text_by_part.get(key)
            final_text = part.get("text")
            if (
                streamed_text is None
                or not isinstance(final_text, str)
                or not final_text.startswith(streamed_text)
            ):
                continue
            if final_text == streamed_text:
                # Exact re-statement of text that is already on the wire. The text
                # must not be emitted again, but Responses replay metadata (message
                # phase/id/status) reaches us only in this terminal snapshot, so
                # dropping the whole part here is what erased phase from durable
                # assistant content. Keep a metadata-only carrier: empty text can
                # never duplicate, and the streaming handler merges the metadata
                # onto the part that already owns the streamed text.
                if not surviving_text_with_content and any(
                    replay_key in part
                    for replay_key in (
                        "openai_input_item_type",
                        "openai_message_id",
                        "openai_message_status",
                        "openai_message_phase",
                    )
                ):
                    carrier = cast(dict[str, object], clone_json_value(part))
                    carrier["text"] = ""
                    filtered.append(carrier)
                continue
            next_part = cast(dict[str, object], clone_json_value(part))
            next_part["text"] = final_text[len(streamed_text) :]
            state.streamed_text_by_part[key] = final_text
            filtered.append(next_part)
            continue
        filtered.append(part)
    return _strip_stream_text_part_keys(filtered)


def _coerce_final_native_tool_events(
    metadata: dict[str, object] | None,
    state: ResponsesReconciliationState,
) -> list[dict[str, object]]:
    if not isinstance(metadata, dict):
        return []
    native_tools = metadata.get("native_tools")
    if not isinstance(native_tools, list):
        return []
    events: list[dict[str, object]] = []
    for item in native_tools:
        if not isinstance(item, dict):
            continue
        key = _native_tool_event_dedupe_key(item)
        if key is not None:
            if key in state.final_native_tool_event_suppress_keys:
                continue
            final_signature = _native_tool_event_payload_signature(item)
            if state.surfaced_native_tool_event_signatures.get(key) == final_signature:
                continue
            state.surfaced_native_tool_event_signatures[key] = final_signature
        events.append(item)
    return events


def _split_final_content_around_native_tool_events(
    content: str | list[dict[str, object]],
    native_tool_events: list[dict[str, object]],
) -> tuple[str | list[dict[str, object]] | None, str | list[dict[str, object]] | None]:
    """Keep final-only native tool segments between leading thinking and answer text.

    Some OpenAI-compatible providers (notably Grok) report server-side tool calls
    only in the terminal response snapshot. The parsed final content is an
    aggregate list, while native tools are carried in metadata, so blindly
    emitting the aggregate content before native events makes the completed
    transcript read as thinking+answer first and tool after. Preserve the common
    final-only chronology as: leading reasoning/thinking snapshot -> native tool
    result(s) -> assistant answer/content snapshot.
    """
    if not native_tool_events or not isinstance(content, list):
        return None, content

    leading_parts: list[dict[str, object]] = []
    trailing_parts: list[dict[str, object]] = []
    seen_trailing = False
    for part in content:
        if not isinstance(part, dict):
            continue
        part_type = str(part.get("type") or "").strip().lower()
        if not seen_trailing and part_type == "thinking":
            leading_parts.append(part)
            continue
        seen_trailing = True
        trailing_parts.append(part)

    if not leading_parts:
        return None, content
    return leading_parts, trailing_parts or None
