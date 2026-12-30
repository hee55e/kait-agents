"""Text extraction and chunk boundary rules for voice TTS streaming."""

from __future__ import annotations

import json
import time
from typing import Any

from kait_os_main.core.common.content import ensure_ucf, extract_text
from kait_os_main.core.common.enums import SegmentType

SENTENCE_END_PUNCT = {".", "!", "?", "。", "！", "？", "…"}
PREEMPTIVE_MIN_CHARS = 10
PREEMPTIVE_MAX_HOLD_CHARS = 42
PREEMPTIVE_MAX_WAIT_MS = 260
SOFT_BOUNDARY_MARKERS = (",", "，", ";", ":", " ", "\n", "、", "·")
FORCE_FLUSH_EVENT_TYPES = {
    SegmentType.TOOL_CALL.value,
    SegmentType.TOOL_OUTPUT.value,
    SegmentType.NATIVE_TOOL_CALL.value,
    SegmentType.NATIVE_TOOL_RESULT.value,
    SegmentType.API_RESPONSE.value,
    SegmentType.SCRIPT_RESULT.value,
    "pipeline_end",
    "pipeline_interrupted",
    SegmentType.ERROR.value,
}


def parse_stream_event(raw_event: Any) -> dict[str, Any] | None:
    if isinstance(raw_event, str) and raw_event.startswith("data: "):
        candidate = raw_event[6:].strip()
        if candidate:
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                return None

    if isinstance(raw_event, str):
        try:
            return json.loads(raw_event)
        except json.JSONDecodeError:
            return None

    if isinstance(raw_event, dict):
        return raw_event

    return None


def split_sentences(buffer: str) -> tuple[list[str], str]:
    sentences: list[str] = []
    text = buffer

    while text:
        boundary_index = _find_sentence_boundary(text)
        if boundary_index is None:
            break

        sentence = text[: boundary_index + 1]
        text = text[boundary_index + 1 :]
        if sentence.strip():
            sentences.append(sentence)

    return sentences, text


async def emit_ready_chunks(
    *,
    text_buffer: str,
    sentence_queue: Any,
    resolved_engine: str,
    last_emit_at: float,
) -> tuple[str, bool]:
    emitted = False
    sentences, remainder = split_sentences(text_buffer)
    if sentences:
        for sentence in sentences:
            await sentence_queue.put((sentence, False))
        text_buffer = remainder
        emitted = True

    if resolved_engine == "gemini":
        return text_buffer, emitted

    if not text_buffer.strip():
        return text_buffer, emitted

    elapsed_ms = (time.perf_counter() - last_emit_at) * 1000
    by_length = len(text_buffer) >= PREEMPTIVE_MAX_HOLD_CHARS
    by_timeout = elapsed_ms >= PREEMPTIVE_MAX_WAIT_MS and len(text_buffer) >= PREEMPTIVE_MIN_CHARS
    should_preemptive = by_length or by_timeout
    if should_preemptive:
        preemptive_chunk, preemptive_remainder = extract_preemptive_chunk(
            text_buffer,
            allow_short=(by_timeout and not by_length),
        )
        if preemptive_chunk:
            await sentence_queue.put((preemptive_chunk, True))
            text_buffer = preemptive_remainder
            emitted = True

    return text_buffer, emitted


def extract_text_fragment(
    parsed_event: dict[str, Any],
    *,
    has_stream_tokens: bool,
    has_any_text_fragment: bool = False,
) -> str:
    event_type = str(parsed_event.get("event") or "")
    data = parsed_event.get("data")
    if not isinstance(data, dict):
        return ""

    if event_type == "llm_token":
        delta = data.get("delta")
        if isinstance(delta, dict) and delta.get("type") == "text":
            return str(delta.get("text") or "")
        return extract_text_from_event_data(data)

    if event_type == "final_chunk":
        if has_stream_tokens:
            return ""
        delta = data.get("delta")
        if isinstance(delta, dict) and delta.get("type") == "text":
            return str(delta.get("text") or "")
        return extract_text_from_event_data(data)

    if event_type in {"content_chunk", "content", "intermediate_token"}:
        return extract_text_from_event_data(data)

    if event_type in {"pipeline_end", "pipeline_interrupted"}:
        if has_stream_tokens or has_any_text_fragment:
            return ""
        return extract_text_from_pipeline_data(data)

    return ""


def extract_text_from_event_data(data: dict[str, Any]) -> str:
    for key in ("text", "content", "token"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return value

    delta = data.get("delta")
    if isinstance(delta, str) and delta:
        return delta

    if isinstance(delta, dict):
        delta_text = delta.get("text")
        if isinstance(delta_text, str) and delta_text:
            return delta_text

    return ""


def extract_text_from_pipeline_data(data: dict[str, Any]) -> str:
    for key in ("final_response", "ui_stream", "content", "text"):
        value = data.get(key)
        if value in (None, ""):
            continue
        if isinstance(value, str):
            return value
        try:
            extracted = extract_text(ensure_ucf(value)).strip()
            if extracted:
                return extracted
        except Exception:
            continue

    return ""


def should_force_flush(event_type: str) -> bool:
    return event_type in FORCE_FLUSH_EVENT_TYPES


def force_flush_text_buffer(buffer: str) -> tuple[str | None, str]:
    if not buffer.strip():
        return None, buffer
    return buffer, ""


def extract_preemptive_chunk(buffer: str, *, allow_short: bool = False) -> tuple[str | None, str]:
    if len(buffer) < PREEMPTIVE_MAX_HOLD_CHARS and not allow_short:
        return None, buffer

    head = buffer if allow_short else buffer[:PREEMPTIVE_MAX_HOLD_CHARS]
    split_candidates = [head.rfind(marker) for marker in SOFT_BOUNDARY_MARKERS]
    split_index = max(split_candidates)

    if split_index < PREEMPTIVE_MIN_CHARS:
        split_index = (len(head) - 1) if allow_short else (PREEMPTIVE_MAX_HOLD_CHARS - 1)

    chunk = buffer[: split_index + 1]
    remainder = buffer[split_index + 1 :]
    if not chunk.strip():
        return None, buffer
    return chunk, remainder


def _find_sentence_boundary(text: str) -> int | None:
    for idx, char in enumerate(text):
        if char == "\n":
            return idx

        if char in SENTENCE_END_PUNCT:
            next_char = text[idx + 1] if idx + 1 < len(text) else ""
            if not next_char or next_char.isspace():
                return idx

    return None


__all__ = [
    "FORCE_FLUSH_EVENT_TYPES",
    "PREEMPTIVE_MAX_HOLD_CHARS",
    "PREEMPTIVE_MAX_WAIT_MS",
    "PREEMPTIVE_MIN_CHARS",
    "SENTENCE_END_PUNCT",
    "SOFT_BOUNDARY_MARKERS",
    "emit_ready_chunks",
    "extract_preemptive_chunk",
    "extract_text_fragment",
    "extract_text_from_event_data",
    "extract_text_from_pipeline_data",
    "force_flush_text_buffer",
    "parse_stream_event",
    "should_force_flush",
    "split_sentences",
]
