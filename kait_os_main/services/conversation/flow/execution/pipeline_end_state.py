"""Pipeline-end state normalization helpers."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from kait_os_main.core.common.cognitive_segment import (
    materialize_stream_text_from_metadata,
    with_materialized_cognitive_segments,
)
from kait_os_main.core.common.content import UniversalContent, ensure_ucf, extract_text
from kait_os_main.core.common.persistable_processors import (
    resolve_persistable_processors,
    set_persistable_processors,
)
from kait_os_main.core.common.terminal_finality import (
    WORKER_WAIT_TERMINAL_AUTHORITY_RECEIPT_KEY,
    is_post_tool_final_missing_reason,
    is_post_tool_final_missing_stream_error,
    resolve_graph_authorized_worker_wait_terminal_authority,
)


def _has_text_content(content: UniversalContent) -> bool:
    return bool(extract_text(ensure_ucf(content)).strip())


def _is_post_tool_final_missing_response(
    *,
    processed: dict[str, Any],
    response_metadata: dict[str, Any] | None,
) -> bool:
    reason_candidates: list[Any] = [
        processed.get("reason"),
        processed.get("interrupt_reason"),
    ]
    if isinstance(response_metadata, dict):
        reason_candidates.append(response_metadata.get("interrupt_reason"))
        stream_error = response_metadata.get("stream_error")
        if is_post_tool_final_missing_stream_error(stream_error if isinstance(stream_error, dict) else None):
            return True
    return any(is_post_tool_final_missing_reason(reason) for reason in reason_candidates)


def build_pipeline_end_state(
    *,
    processed: dict[str, Any],
    strip_parsed_attachment_metadata,
    log: Any,
) -> dict[str, Any]:
    full_ai_response: UniversalContent = ensure_ucf(processed.get("final_response", ""))
    persistable_processors = resolve_persistable_processors(processed)
    terminal_processors = processed.get("terminal_processors", [])
    processor_pipeline = processed.get("processor_pipeline", [])
    ai_attachments = processed.get("attachments", [])
    response_metadata = strip_parsed_attachment_metadata(processed.get("metadata"))
    pipeline_state = processed.get("pipeline_state", {})
    override_cognitive_segments = processed.get("latest_cognitive_segments")
    is_interrupted = bool(processed.get("event") == "pipeline_interrupted" or processed.get("interrupted"))
    interrupt_reason = processed.get("reason")
    worker_wait_terminal_authority = resolve_graph_authorized_worker_wait_terminal_authority(
        processed.get("event"),
        processed,
    )

    response_metadata = with_materialized_cognitive_segments(
        response_metadata,
        fallback_segments=override_cognitive_segments,
    )
    materialized_stream_text = materialize_stream_text_from_metadata(response_metadata)
    suppress_stream_text_revival = _is_post_tool_final_missing_response(
        processed=processed,
        response_metadata=response_metadata,
    )
    if (
        materialized_stream_text.strip()
        and not suppress_stream_text_revival
        and worker_wait_terminal_authority is None
        and not _has_text_content(full_ai_response)
    ):
        full_ai_response = ensure_ucf(materialized_stream_text)

    if is_interrupted:
        response_metadata = response_metadata or {}
        response_metadata.setdefault("interrupted", True)
        if interrupt_reason:
            normalized_reason = str(interrupt_reason)
            response_metadata.setdefault("interrupt_reason", normalized_reason)

    debug_log = getattr(log, "debug", None) or getattr(log, "info", None)
    if callable(debug_log):
        debug_log(f"[ConversationService] persistable_processors count: {len(persistable_processors)}")
        debug_log(
            f"[ConversationService] pipeline_state keys: {list(pipeline_state.keys()) if isinstance(pipeline_state, dict) else None}"
        )

    payload = {
        "full_ai_response": full_ai_response,
        "terminal_processors": terminal_processors,
        "processor_pipeline": deepcopy(processor_pipeline) if isinstance(processor_pipeline, list) else [],
        "ai_attachments": ai_attachments,
        "response_metadata": response_metadata,
        "pipeline_state": pipeline_state,
        "override_cognitive_segments": override_cognitive_segments,
        "is_interrupted": is_interrupted,
        "interrupt_reason": interrupt_reason,
    }
    payload[WORKER_WAIT_TERMINAL_AUTHORITY_RECEIPT_KEY] = worker_wait_terminal_authority
    set_persistable_processors(payload, persistable_processors)
    return payload
