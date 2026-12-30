"""Incremental textual-channel assembly and message phase/agent projection.

The caller retains stream lifetime, retry/reset, payload accounting and final
response authority. Always read the original state at call time: its attribution
maps and pending fragments may be replaced between events. No field snapshots.
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, Protocol, overload


class ResponsesTextProvider(Protocol):
    """Existing provider-owned attribute/annotation interpretation capabilities."""

    @overload
    def _get_attr_or_item(self, payload: object, key: Literal["content"], default: object = None) -> Sequence[object] | None: ...
    @overload
    def _get_attr_or_item(self, payload: object, key: str, default: object = None) -> object: ...
    def _get_attr_or_item(self, payload: object, key: str, default: object = None) -> object: ...

    def _resolve_item_agent_name(self, item: object) -> str | None: ...

    def _normalize_output_text_annotations(self, annotations: list[object]) -> list[dict[str, object]]: ...


class Utf16StreamState(Protocol):
    """Live UTF16 fragment field shared by textual and function argument channels."""

    pending_utf16_high_surrogate_by_channel: dict[str, str]


class ResponsesTextState(Utf16StreamState, Protocol):
    """Live fields used by text projection; not a replacement stream state."""

    streamed_text: bool
    streamed_text_parts: set[tuple[str, int]]
    streamed_text_by_part: dict[tuple[str, int], str]
    streamed_refusal_parts: set[tuple[str, int]]
    streamed_annotations: list[dict[str, object]]
    pending_subagent_text_by_part: dict[tuple[str, int], str]
    agent_name_by_output_index: dict[int, str]
    agent_name_by_item_id: dict[str, str]
    message_phase_by_output_index: dict[int, str]
    message_phase_by_item_id: dict[str, str]


def _normalize_complete_utf16_surrogates(text: str) -> str:
    """Combine adjacent UTF-16 surrogate units without accepting lone units."""

    normalized: list[str] = []
    index = 0
    while index < len(text):
        codepoint = ord(text[index])
        if 0xD800 <= codepoint <= 0xDBFF:
            if index + 1 >= len(text):
                raise UnicodeError("stream text ended with an unpaired UTF-16 high surrogate")
            low = ord(text[index + 1])
            if not 0xDC00 <= low <= 0xDFFF:
                raise UnicodeError("stream text contained an unpaired UTF-16 high surrogate")
            normalized.append(chr(0x10000 + ((codepoint - 0xD800) << 10) + (low - 0xDC00)))
            index += 2
            continue
        if 0xDC00 <= codepoint <= 0xDFFF:
            raise UnicodeError("stream text contained an unpaired UTF-16 low surrogate")
        normalized.append(text[index])
        index += 1
    return "".join(normalized)


def _coalesce_utf16_stream_fragment(
    state: Utf16StreamState,
    *,
    channel: str,
    fragment: str,
) -> str:
    """Hold a trailing high surrogate until the next delta completes the scalar."""

    pending = state.pending_utf16_high_surrogate_by_channel.pop(channel, "")
    combined = f"{pending}{fragment}"
    if combined and 0xD800 <= ord(combined[-1]) <= 0xDBFF:
        state.pending_utf16_high_surrogate_by_channel[channel] = combined[-1]
        combined = combined[:-1]
    if not combined:
        return ""
    return _normalize_complete_utf16_surrogates(combined)


def _clear_pending_utf16_stream_fragment(state: Utf16StreamState, *, channel: str) -> None:
    state.pending_utf16_high_surrogate_by_channel.pop(channel, None)


def _content_part_key(provider: ResponsesTextProvider, event: object) -> tuple[str, int] | None:
    item_id = provider._get_attr_or_item(event, "item_id")
    content_index = provider._get_attr_or_item(event, "content_index")
    if not isinstance(item_id, str) or not item_id.strip():
        return None
    if not isinstance(content_index, int):
        return None
    return (item_id.strip(), content_index)


def _remember_emitted_text_part(
    state: ResponsesTextState,
    key: tuple[str, int] | None,
    text: str,
    *,
    replace: bool = False,
) -> None:
    if key is None:
        return
    state.streamed_text_parts.add(key)
    if replace:
        state.streamed_text_by_part[key] = text
        return
    state.streamed_text_by_part[key] = state.streamed_text_by_part.get(key, "") + text


def _build_routed_text_event(
    *,
    agent_name: str | None,
    message_phase: str | None,
    text: str,
    state: ResponsesTextState,
) -> dict[str, object]:
    if agent_name and agent_name != "/root" and message_phase != "commentary":
        return _build_subagent_text_event(agent_name, text)
    state.streamed_text = True
    return {"type": "content", "content": text}


def _release_pending_subagent_text_for_item(
    provider: ResponsesTextProvider,
    event: object,
    item: object,
    state: ResponsesTextState,
) -> list[dict[str, object]]:
    item_id = provider._get_attr_or_item(item, "id") or provider._get_attr_or_item(event, "item_id")
    if not isinstance(item_id, str) or not item_id.strip():
        return []
    normalized_item_id = item_id.strip()
    pending_keys = sorted(
        key for key in state.pending_subagent_text_by_part if key[0] == normalized_item_id
    )
    if not pending_keys:
        return []

    completed_text_by_index: dict[int, str] = {}
    for content_index, part in enumerate(provider._get_attr_or_item(item, "content", []) or []):
        if provider._get_attr_or_item(part, "type") != "output_text":
            continue
        text = provider._get_attr_or_item(part, "text")
        if isinstance(text, str) and text:
            completed_text_by_index[content_index] = text

    agent_name = _resolve_event_agent_name(provider, event, state)
    message_phase = _resolve_event_message_phase(provider, event, state)
    released_events: list[dict[str, object]] = []
    for key in pending_keys:
        pending_text = state.pending_subagent_text_by_part.pop(key)
        text = completed_text_by_index.get(key[1], pending_text)
        if not text:
            continue
        _remember_emitted_text_part(state, key, text, replace=True)
        released_events.append(
            _build_routed_text_event(
                agent_name=agent_name,
                message_phase=message_phase,
                text=text,
                state=state,
            )
        )
    return released_events


def _build_subagent_text_event(agent_name: str, text_chunk: str) -> dict[str, object]:
    """Multi-agent: subagent 작업 텍스트는 content가 아니라 thinking 채널로 투영한다."""
    return {
        "type": "thinking",
        "content": text_chunk,
        "provider": "openai",
        "agent_name": agent_name,
    }


def _events_from_text_delta(
    provider: ResponsesTextProvider,
    event: object,
    state: ResponsesTextState,
) -> list[dict[str, object]]:
    text_chunk = provider._get_attr_or_item(event, "delta.text") or provider._get_attr_or_item(event, "delta")
    if not isinstance(text_chunk, str) or not text_chunk:
        return []

    key = _content_part_key(provider, event)
    text_channel = f"output_text:{key[0]}:{key[1]}" if key is not None else "output_text:default"
    text_chunk = _coalesce_utf16_stream_fragment(
        state,
        channel=text_channel,
        fragment=text_chunk,
    )
    if not text_chunk:
        return []
    agent_name = _resolve_event_agent_name(provider, event, state)
    message_phase = _resolve_event_message_phase(provider, event, state)

    if agent_name and agent_name != "/root" and message_phase is None and key is not None:
        state.pending_subagent_text_by_part[key] = (
            state.pending_subagent_text_by_part.get(key, "") + text_chunk
        )
        return []

    if key is not None and key in state.pending_subagent_text_by_part:
        text_chunk = state.pending_subagent_text_by_part.pop(key) + text_chunk

    _remember_emitted_text_part(state, key, text_chunk)
    return [
        _build_routed_text_event(
            agent_name=agent_name,
            message_phase=message_phase,
            text=text_chunk,
            state=state,
        )
    ]


def _events_from_text_done(
    provider: ResponsesTextProvider,
    event: object,
    state: ResponsesTextState,
) -> list[dict[str, object]]:
    text = provider._get_attr_or_item(event, "text")
    if not isinstance(text, str) or not text:
        return []

    key = _content_part_key(provider, event)
    text_channel = f"output_text:{key[0]}:{key[1]}" if key is not None else "output_text:default"
    _clear_pending_utf16_stream_fragment(state, channel=text_channel)
    text = _normalize_complete_utf16_surrogates(text)
    agent_name = _resolve_event_agent_name(provider, event, state)
    message_phase = _resolve_event_message_phase(provider, event, state)

    if key is not None and key in state.pending_subagent_text_by_part:
        pending_text = state.pending_subagent_text_by_part[key]
        if text.startswith(pending_text):
            state.pending_subagent_text_by_part[key] = text
        elif not pending_text.startswith(text):
            state.pending_subagent_text_by_part[key] = text
        if agent_name and agent_name != "/root" and message_phase is None:
            return []
        text = state.pending_subagent_text_by_part.pop(key)
        _remember_emitted_text_part(state, key, text, replace=True)
        return [
            _build_routed_text_event(
                agent_name=agent_name,
                message_phase=message_phase,
                text=text,
                state=state,
            )
        ]

    if agent_name and agent_name != "/root" and message_phase is None and key is not None:
        state.pending_subagent_text_by_part[key] = text
        return []

    if key is not None and key in state.streamed_text_parts:
        streamed_text = state.streamed_text_by_part.get(key)
        if streamed_text is None or not text.startswith(streamed_text):
            return []
        if text == streamed_text:
            return []
        text = text[len(streamed_text) :]
        state.streamed_text_by_part[key] = streamed_text + text

    if key is not None and key not in state.streamed_text_parts:
        _remember_emitted_text_part(state, key, text, replace=True)

    return [
        _build_routed_text_event(
            agent_name=agent_name,
            message_phase=message_phase,
            text=text,
            state=state,
        )
    ]


def _events_from_output_text_annotation_added(
    provider: ResponsesTextProvider,
    event: object,
    state: ResponsesTextState,
) -> list[dict[str, object]]:
    normalized_annotations = provider._normalize_output_text_annotations(
        [provider._get_attr_or_item(event, "annotation")]
    )
    if not normalized_annotations:
        return []

    annotation = normalized_annotations[0]
    if annotation not in state.streamed_annotations:
        state.streamed_annotations.append(annotation)

    metadata_event: dict[str, object] = {
        "type": "response_metadata",
        "annotations": [annotation],
    }

    for source_key, target_key in (
        ("item_id", "annotation_item_id"),
        ("annotation_index", "annotation_index"),
        ("content_index", "content_index"),
        ("output_index", "output_index"),
    ):
        value = provider._get_attr_or_item(event, source_key)
        if isinstance(value, (int, float, str)):
            metadata_event[target_key] = value

    return [metadata_event]


def _events_from_refusal_delta(
    provider: ResponsesTextProvider,
    event: object,
    state: ResponsesTextState,
) -> list[dict[str, object]]:
    refusal_delta = provider._get_attr_or_item(event, "delta")
    if not isinstance(refusal_delta, str) or not refusal_delta:
        return []

    key = _content_part_key(provider, event)
    refusal_channel = f"refusal:{key[0]}:{key[1]}" if key is not None else "refusal:default"
    refusal_delta = _coalesce_utf16_stream_fragment(
        state,
        channel=refusal_channel,
        fragment=refusal_delta,
    )
    if not refusal_delta:
        return []
    if key is not None:
        state.streamed_refusal_parts.add(key)
    state.streamed_text = True
    return [{"type": "content", "content": refusal_delta}]


def _events_from_refusal_done(
    provider: ResponsesTextProvider,
    event: object,
    state: ResponsesTextState,
) -> list[dict[str, object]]:
    refusal_text = provider._get_attr_or_item(event, "refusal")
    if not isinstance(refusal_text, str) or not refusal_text:
        return []

    key = _content_part_key(provider, event)
    refusal_channel = f"refusal:{key[0]}:{key[1]}" if key is not None else "refusal:default"
    _clear_pending_utf16_stream_fragment(state, channel=refusal_channel)
    refusal_text = _normalize_complete_utf16_surrogates(refusal_text)
    if key is not None and key in state.streamed_refusal_parts:
        return []

    if key is not None:
        state.streamed_refusal_parts.add(key)
    state.streamed_text = True
    return [{"type": "content", "content": refusal_text}]


def _remember_item_agent_attribution(
    provider: ResponsesTextProvider,
    event: object,
    item: object,
    state: ResponsesTextState,
) -> None:
    """Multi-agent(beta): output_index/item_id별 agent 귀속과 message phase를 기록한다."""
    output_index = provider._get_attr_or_item(event, "output_index")
    item_id = provider._get_attr_or_item(item, "id") or provider._get_attr_or_item(event, "item_id")
    normalized_item_id = item_id.strip() if isinstance(item_id, str) and item_id.strip() else None

    agent_name = provider._resolve_item_agent_name(item)
    if agent_name:
        if isinstance(output_index, int):
            state.agent_name_by_output_index[output_index] = agent_name
        if normalized_item_id:
            state.agent_name_by_item_id[normalized_item_id] = agent_name

    message_phase = provider._get_attr_or_item(item, "phase")
    if isinstance(message_phase, str) and message_phase.strip():
        normalized_phase = message_phase.strip().lower()
        if isinstance(output_index, int):
            state.message_phase_by_output_index[output_index] = normalized_phase
        if normalized_item_id:
            state.message_phase_by_item_id[normalized_item_id] = normalized_phase


def _resolve_event_agent_name(
    provider: ResponsesTextProvider,
    event: object,
    state: ResponsesTextState,
) -> str | None:
    agent = provider._get_attr_or_item(event, "agent")
    if agent is not None:
        agent_name = provider._get_attr_or_item(agent, "agent_name")
        if isinstance(agent_name, str) and agent_name.strip():
            return agent_name.strip()
    item_id = provider._get_attr_or_item(event, "item_id")
    if isinstance(item_id, str) and item_id.strip():
        agent_name = state.agent_name_by_item_id.get(item_id.strip())
        if agent_name:
            return agent_name
    output_index = provider._get_attr_or_item(event, "output_index")
    if isinstance(output_index, int):
        return state.agent_name_by_output_index.get(output_index)
    return None


def _resolve_event_message_phase(
    provider: ResponsesTextProvider,
    event: object,
    state: ResponsesTextState,
) -> str | None:
    message_phase = provider._get_attr_or_item(event, "phase")
    if isinstance(message_phase, str) and message_phase.strip():
        return message_phase.strip().lower()
    item_id = provider._get_attr_or_item(event, "item_id")
    if isinstance(item_id, str) and item_id.strip():
        message_phase = state.message_phase_by_item_id.get(item_id.strip())
        if message_phase:
            return message_phase
    output_index = provider._get_attr_or_item(event, "output_index")
    if isinstance(output_index, int):
        return state.message_phase_by_output_index.get(output_index)
    return None


def _is_subagent_event(provider: ResponsesTextProvider, event: object, state: ResponsesTextState) -> bool:
    agent_name = _resolve_event_agent_name(provider, event, state)
    return bool(agent_name) and agent_name != "/root"
