from __future__ import annotations

from typing import Any

from kait_os_main.services.conversation.flow import resolve_more_complete_stream_output
from kait_os_main.services.conversation.interaction.core.interrupted import (
    build_interrupted_truth_canonical_turn_transcript,
)
from kait_os_main.services.execution.pipeline_interrupted_contract import build_pipeline_interrupted_payload
from kait_os_main.utils.sse_helper import sse

from kait_os_main.core.common.cognitive_segment import (
    COGNITIVE_SEGMENTS_LOG_KEY,
    materialize_cognitive_segments_from_metadata,
    with_materialized_cognitive_segments,
)


def materialize_stream_error_metadata(stream_handler: Any) -> dict[str, Any]:
    metadata_payload: dict[str, Any] = {}
    stream_metadata = getattr(stream_handler, "metadata", None)
    if isinstance(stream_metadata, dict):
        metadata_payload = dict(stream_metadata)
    stream_segments_log = getattr(stream_handler, "cognitive_segments_log", None)
    if isinstance(stream_segments_log, list) and stream_segments_log and not isinstance(
        metadata_payload.get(COGNITIVE_SEGMENTS_LOG_KEY), list
    ):
        metadata_payload = with_materialized_cognitive_segments(
            metadata_payload,
            log_entries=stream_segments_log,
            fallback_segments=stream_handler.last_cognitive_segments,
        )
    if stream_handler.last_cognitive_segments and not materialize_cognitive_segments_from_metadata(
        metadata_payload
    ):
        metadata_payload = with_materialized_cognitive_segments(
            metadata_payload,
            fallback_segments=stream_handler.last_cognitive_segments,
        )
    # This fallback also becomes a terminal transport payload. The materialized
    # latest segments are sufficient; the cumulative raw log must stay local.
    metadata_payload.pop(COGNITIVE_SEGMENTS_LOG_KEY, None)
    metadata_payload.setdefault("synthetic_interrupted", True)
    metadata_payload.setdefault("synthetic_interrupted_source", "stream_mixin_error_fallback")
    return metadata_payload


def build_persisted_interrupted_error_event(
    *,
    stream_handler: Any,
    interrupted_reason: str,
    error_message: str,
    error_type: str,
    provider_raw_error: dict[str, object],
):
    metadata_payload = materialize_stream_error_metadata(stream_handler)
    interrupted_output = resolve_more_complete_stream_output(
        full_ai_response=stream_handler.full_ai_response,
        ui_response_stream=stream_handler.ui_response_stream,
    )
    canonical_turn_transcript = build_interrupted_truth_canonical_turn_transcript(
        metadata_payload=metadata_payload,
        assistant_output=interrupted_output,
        interrupt_reason=interrupted_reason,
    )
    if canonical_turn_transcript:
        metadata_payload["canonical_turn_transcript"] = canonical_turn_transcript
    payload = build_pipeline_interrupted_payload(
        status=None,
        final_response=interrupted_output,
        error_info={
            "message": error_message,
            "type": error_type,
            "raw_error": error_message,
            "provider_raw_error": provider_raw_error,
        },
        metadata=metadata_payload,
        interrupt_mode="cancel",
        reason=interrupted_reason,
        has_renderable_progress=True,
    )
    if canonical_turn_transcript:
        payload["canonical_turn_transcript"] = canonical_turn_transcript
    return sse.create_event("pipeline_interrupted", payload)
