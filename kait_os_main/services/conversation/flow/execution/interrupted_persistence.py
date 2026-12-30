"""Interrupted stream persistence helpers for ConversationService."""

from __future__ import annotations

import copy
from typing import Any

from kait_os_main.core.common.cognitive_segment import (
    is_non_tool_render_signal_segment_type,
    is_tool_call_segment_type,
    is_tool_result_segment_type,
    materialize_cognitive_segments_from_metadata,
    with_materialized_cognitive_segments,
)
from kait_os_main.core.common.content import (
    UniversalContent,
    ensure_ucf,
    extract_provider_preserved_assistant_content_from_metadata,
    extract_text,
    has_visible_content,
    to_content_parts,
)
from kait_os_main.core.common.interrupted_policy import (
    should_persist_interrupted_reason,
)
from kait_os_main.services.conversation.flow.execution.interrupted_truth import (
    build_interrupted_truth_canonical_turn_transcript,
)
from kait_os_main.services.conversation.flow.terminal.terminal_processors import (
    normalize_canonical_turn_transcript,
    resolve_assistant_content_from_canonical_turn_transcript,
)


def extract_terminal_event_reason(processed: dict[str, Any]) -> str | None:
    """terminal 이벤트의 reason 값을 정규화 추출."""
    event_reason = processed.get("reason")
    if event_reason:
        return event_reason
    data_payload = processed.get("data")
    if isinstance(data_payload, dict):
        return data_payload.get("reason")
    return None


def should_persist_interrupted(
    interrupt_mode: str,
    event_reason: str | None,
    *,
    has_renderable_progress: bool = False,
) -> bool:
    """
    Determine whether backend must persist pipeline_interrupted result.

    Contract:
    - reason category still defines UX/trigger semantics.
    - once any renderable progress exists, backend retention becomes the owner.
    - without renderable progress, legacy reason/interrupt_mode policy remains in effect.
    """
    return should_persist_interrupted_reason(
        interrupt_mode=interrupt_mode,
        event_reason=event_reason,
        has_renderable_progress=has_renderable_progress,
    )

def _has_non_text_parts(content: UniversalContent | str | None) -> bool:
    if content in (None, "", []):
        return False
    normalized = ensure_ucf(content)
    if isinstance(normalized, str):
        return False
    return any(
        str(part.get("type") or "").strip().lower() != "text"
        for part in to_content_parts(normalized)
    )


def resolve_more_complete_stream_output(
    *,
    full_ai_response: UniversalContent | str | None,
    ui_response_stream: UniversalContent | str | None,
) -> UniversalContent | None:
    """
    Prefer the most complete live assistant snapshot.

    `final_chunk`/provider snapshots may leave `full_ai_response` non-empty but
    shorter than the actual streamed UI buffer. In those cases interrupted/save
    persistence must keep the longer live stream instead of truncating the turn.
    """

    normalized_full = (
        ensure_ucf(full_ai_response)
        if full_ai_response not in (None, "", [])
        else None
    )
    normalized_ui = (
        ensure_ucf(ui_response_stream)
        if ui_response_stream not in (None, "", [])
        else None
    )

    full_visible = has_visible_content(normalized_full)
    ui_visible = has_visible_content(normalized_ui)

    if not full_visible:
        return normalized_ui if ui_visible else None
    if not ui_visible:
        return normalized_full

    if _has_non_text_parts(normalized_full):
        return normalized_full
    if _has_non_text_parts(normalized_ui):
        return normalized_ui

    full_text = extract_text(normalized_full).strip()
    ui_text = extract_text(normalized_ui).strip()
    if len(ui_text) > len(full_text):
        return normalized_ui
    return normalized_full


def _has_visible_or_structured_payload(value: Any) -> bool:
    if has_visible_content(value):
        return True
    if isinstance(value, dict) and bool(value):
        return True
    return False


def _segment_payload_candidates(segment: dict[str, Any]) -> list[Any]:
    return [
        segment.get("content"),
        segment.get("text"),
        segment.get("output"),
        segment.get("result"),
        segment.get("message"),
        segment.get("data"),
    ]


def _has_renderable_canonical_turn_transcript(
    canonical_turn_transcript: Any,
) -> bool:
    if not isinstance(canonical_turn_transcript, list):
        return False

    for item in canonical_turn_transcript:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        if role == "assistant":
            if _has_visible_or_structured_payload(item.get("content")):
                return True
            tool_calls = item.get("tool_calls")
            if isinstance(tool_calls, list) and tool_calls:
                return True
            continue
        if role == "tool":
            if _has_visible_or_structured_payload(item.get("content")):
                return True
            tool_call_id = item.get("tool_call_id")
            if isinstance(tool_call_id, str) and tool_call_id.strip():
                return True
    return False


def has_renderable_segments(segments: Any) -> bool:
    if not isinstance(segments, list) or not segments:
        return False
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        if any(_has_visible_or_structured_payload(value) for value in _segment_payload_candidates(seg)):
            return True
        seg_type = seg.get("type")
        if is_non_tool_render_signal_segment_type(seg_type):
            return True
        if is_tool_call_segment_type(seg_type):
            return True
        if is_tool_result_segment_type(seg_type):
            if _has_visible_or_structured_payload(seg.get("result")):
                return True
            if _has_visible_or_structured_payload(seg.get("output")):
                return True
    return False


def has_renderable_response_metadata(response_metadata: dict[str, Any] | None) -> bool:
    if not isinstance(response_metadata, dict):
        return False

    canonical_turn_transcript = response_metadata.get("canonical_turn_transcript")
    has_canonical_transcript_field = "canonical_turn_transcript" in response_metadata
    if _has_renderable_canonical_turn_transcript(canonical_turn_transcript):
        return True
    if has_canonical_transcript_field:
        preserved_content = extract_provider_preserved_assistant_content_from_metadata(response_metadata)
        if _has_visible_or_structured_payload(preserved_content):
            return True
        error_text = response_metadata.get("error")
        if isinstance(error_text, str) and error_text.strip():
            return True
        return False

    preserved_content = extract_provider_preserved_assistant_content_from_metadata(response_metadata)
    if _has_visible_or_structured_payload(preserved_content):
        return True

    error_text = response_metadata.get("error")
    if isinstance(error_text, str) and error_text.strip():
        return True

    segments = materialize_cognitive_segments_from_metadata(response_metadata)
    if has_renderable_segments(segments):
        return True

    return False


def has_renderable_interrupted_progress(
    *,
    final_response: UniversalContent | str | None,
    ui_response_stream: UniversalContent | str | None = None,
    response_metadata: dict[str, Any] | None = None,
    cognitive_segments: list[dict[str, Any]] | None = None,
) -> bool:
    if has_visible_content(final_response):
        return True
    if has_visible_content(ui_response_stream):
        return True
    if has_renderable_segments(cognitive_segments):
        return True
    return has_renderable_response_metadata(response_metadata)


def build_interrupted_fallback_terminal(
    *,
    full_ai_response: UniversalContent,
    response_metadata: dict[str, Any] | None,
    override_cognitive_segments: list[dict[str, Any]] | None,
    interrupt_reason: str | None,
) -> dict[str, Any] | None:
    """
    Build a synthetic terminal processor when interrupted stream has no terminal processor.

    This mirrors save-interrupted semantics: preserve up-to-interrupt content + cognitive segments.
    """

    metadata_payload = response_metadata if isinstance(response_metadata, dict) else {}
    has_response_content = has_visible_content(full_ai_response)
    has_segments = isinstance(override_cognitive_segments, list) and len(override_cognitive_segments) > 0
    preserved_content = extract_provider_preserved_assistant_content_from_metadata(metadata_payload)
    has_preserved_content = has_visible_content(preserved_content)
    fallback_output: UniversalContent | str | None = (
        preserved_content
        if has_preserved_content
        else full_ai_response if has_response_content else None
    )
    fallback_metadata: dict[str, Any] = copy.deepcopy(metadata_payload)
    fallback_metadata.pop("tool_logs", None)
    fallback_metadata["interrupted"] = True
    if interrupt_reason:
        fallback_metadata["interrupt_reason"] = str(interrupt_reason)
    if isinstance(override_cognitive_segments, list) and override_cognitive_segments:
        fallback_metadata = with_materialized_cognitive_segments(
            fallback_metadata,
            fallback_segments=copy.deepcopy(override_cognitive_segments),
        )
    canonical_turn_transcript = build_interrupted_truth_canonical_turn_transcript(
        metadata_payload={
            **metadata_payload,
            **fallback_metadata,
        },
        assistant_output=fallback_output,
        interrupt_reason=interrupt_reason,
    )
    if not has_response_content and not has_preserved_content and not has_segments and not canonical_turn_transcript:
        return None
    if canonical_turn_transcript:
        fallback_metadata["canonical_turn_transcript"] = copy.deepcopy(canonical_turn_transcript)
    fallback_output = resolve_assistant_content_from_canonical_turn_transcript(
        canonical_turn_transcript=canonical_turn_transcript,
        fallback_content=fallback_output,
    )

    return {
        "processor_name": "__interrupted_fallback__",
        "processor_id": "__interrupted_fallback__",
        "step": -1,
        "output": fallback_output,
        "metadata": fallback_metadata,
        "config": {},
    }
