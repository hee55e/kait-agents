"""Post-processing helpers for tool execution batches."""

from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.common.tool_events import TOOL_EVENT_ERROR, TOOL_EVENT_RESULT

from kait_os_main.core.common.tool_content_authority import mark_model_projection_tool_content
from kait_os_main.schemas.message import Message
from kait_os_main.core.common.tool_turn_repair import (
    build_synthetic_tool_error_metadata,
    build_synthetic_tool_error_payload,
    normalize_tool_turn_id,
    resolve_tool_call_id,
    resolve_tool_call_name,
)
from kait_os_main.utils.json_utils import safe_json_dumps

from .tool_execution_messages import (
    finalize_batched_tool_results,
    stamp_next_recursion_occurrence_index,
)
from .tool_execution_runtime import ToolExecutionRuntime

logger = logging.getLogger(__name__)


def _make_missing_tool_result_for_call(
    tool_call: dict[str, Any],
    *,
    reason: str,
    fallback_index: int,
    details: dict[str, Any] | None = None,
    occurrence_group: str | None = None,
    messages: list[Message] | None = None,
) -> Message:
    tool_call_id = resolve_tool_call_id(tool_call, fallback_index=fallback_index)
    tool_name = resolve_tool_call_name(tool_call)
    payload = build_synthetic_tool_error_payload(
        reason=reason,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        message=(
            "The tool call did not produce a usable result event. KAIT inserted this "
            "synthetic error tool result to preserve the assistant→tool protocol and continue recursion."
        ),
        details=details,
    )
    metadata = mark_model_projection_tool_content(
        build_synthetic_tool_error_metadata(reason=reason, payload=payload)
    )
    stamp_next_recursion_occurrence_index(
        messages or [],
        metadata,
        occurrence_group,
    )
    return Message.tool(
        content=payload,
        tool_call_id=tool_call_id,
        name=tool_name,
        metadata=metadata,
        is_error=True,
    )


def _record_synthetic_missing_tool_result(
    runtime: ToolExecutionRuntime,
    tool_call: dict[str, Any],
    *,
    reason: str,
    fallback_index: int,
) -> None:
    tool_call_id = resolve_tool_call_id(tool_call, fallback_index=fallback_index)
    tool_name = resolve_tool_call_name(tool_call)
    message = _make_missing_tool_result_for_call(
        tool_call,
        reason=reason,
        fallback_index=fallback_index,
        details={
            "iteration": runtime.iteration,
            "step": runtime.step,
            "processor_name": getattr(runtime.processor, "name", None),
        },
        occurrence_group=runtime.current_group_id,
        messages=runtime.messages,
    )
    runtime.messages.append(message)
    runtime.processed_tool_call_ids.add(tool_call_id)

    result_payload = message.content
    event_data = {
        "tool_name": tool_name,
        "tool_call_id": tool_call_id,
        "result": result_payload,
        "error": result_payload,
        "is_error": True,
        "synthetic": True,
        "tool_result_repair_reason": reason,
        "step": runtime.step,
        "processor_name": getattr(runtime.processor, "name", None),
    }
    runtime.tool_logs.append(event_data)

    add_tool_call = getattr(runtime.recursion_state, "add_tool_call", None)
    if callable(add_tool_call):
        add_tool_call(
            tool_name=tool_name,
            args=tool_call.get("args") or tool_call.get("tool_args") or {},
            success=False,
            result_summary=f"Synthetic error tool result inserted: {reason}",
        )
    update_message_count = getattr(runtime.recursion_state, "update_message_count", None)
    if callable(update_message_count):
        update_message_count(len(runtime.messages))

    if runtime.segment_recorder:
        runtime.segment_recorder.record_tool_event_from_execution(
            TOOL_EVENT_ERROR,
            {**event_data, "step": runtime.step},
            processor_name=getattr(runtime.processor, "name", None),
            step=runtime.step,
            iteration=runtime.iteration,
            group_id=runtime.current_group_id,
        )
        runtime.mark_segment_updated()

    logger.warning(
        "[ToolExec] Inserted synthetic error tool_result for missing tool result: tool=%s id=%s reason=%s",
        tool_name,
        tool_call_id,
        reason,
    )


def apply_orphan_protection(
    runtime: ToolExecutionRuntime,
    original_tool_calls: list[dict[str, Any]] | None,
    tool_events: list[dict[str, Any]],
) -> None:
    """Close every requested tool call with a normal tool result envelope.

    This is not a fail-closed guard. It is a protocol repair step: if a handler,
    provider stream, or backend boundary fails to emit a usable result/error event,
    KAIT inserts a synthetic error tool result so recursion can continue with
    explicit evidence instead of being cut off.
    """
    if not original_tool_calls:
        return

    requested_ids = {
        resolve_tool_call_id(tool_call, fallback_index=index)
        for index, tool_call in enumerate(original_tool_calls)
    }
    if requested_ids and requested_ids.issubset(runtime.processed_tool_call_ids):
        return

    processed_names: set[Any] = set()
    rejected_foreign_id_names: set[Any] = set()
    rejected_expected_ids: set[Any] = set()
    for event in tool_events:
        if event.get("event") not in (TOOL_EVENT_RESULT, TOOL_EVENT_ERROR):
            continue
        data = event.get("data", {})
        if not isinstance(data, dict):
            continue
        tool_name = data.get("tool_name")
        if tool_name:
            processed_names.add(tool_name)
        if data.get("tool_call_id_mismatch_rejected"):
            if tool_name:
                rejected_foreign_id_names.add(tool_name)
            if data.get("expected_tool_name"):
                foreign_tool_call_id = data.get("foreign_tool_call_id")
                if foreign_tool_call_id:
                    rejected_expected_ids.add(foreign_tool_call_id)

    processed_ids = runtime.processed_tool_call_ids
    processed_normalized_ids: set[str] = set()
    for tool_call_id in processed_ids:
        normalized_id = normalize_tool_turn_id(tool_call_id)
        if normalized_id:
            processed_normalized_ids.add(normalized_id)

    for index, tool_call in enumerate(original_tool_calls):
        tool_call_id = resolve_tool_call_id(tool_call, fallback_index=index)
        if tool_call_id in processed_ids:
            continue
        normalized_tool_call_id = normalize_tool_turn_id(tool_call_id)
        if normalized_tool_call_id and normalized_tool_call_id in processed_normalized_ids:
            continue

        tool_name = resolve_tool_call_name(tool_call)
        name_matched = tool_name in processed_names
        reason = "missing_tool_result_repaired"
        if tool_name in rejected_foreign_id_names or tool_call_id in rejected_expected_ids:
            reason = "foreign_tool_call_id_rejected"
        elif name_matched:
            reason = "tool_result_id_mismatch_repaired"
        _record_synthetic_missing_tool_result(
            runtime,
            tool_call,
            reason=reason,
            fallback_index=index,
        )


def build_segments_update_event(runtime: ToolExecutionRuntime) -> str | None:
    """iteration당 1회 cognitive_segments_update 이벤트를 생성합니다."""
    if not runtime.streaming_enabled:
        logger.debug("[ToolExec] Skip segments_update: streaming disabled")
        return None
    if not runtime.segment_recorder:
        logger.debug("[ToolExec] Skip segments_update: no segment_recorder")
        return None
    if not hasattr(runtime.segment_recorder, "cognitive_segments"):
        logger.debug("[ToolExec] Skip segments_update: recorder has no cognitive_segments")
        return None

    has_changed = runtime.has_segments_changed()
    if not runtime.segment_updated_this_iteration and not has_changed:
        logger.debug("[ToolExec] Skip segments_update: no segment change detected")
        return None

    segments = runtime.segment_recorder.cognitive_segments
    logger.info(
        "[ToolExec] Emitting cognitive_segments_update (flag=%s, changed=%s, count=%s)",
        runtime.segment_updated_this_iteration,
        has_changed,
        len(segments) if isinstance(segments, list) else "unknown",
    )

    return safe_json_dumps(
        {
            "event": "cognitive_segments_update",
            "data": {"segments": segments},
        }
    )


def finalize_tool_execution_batch(runtime: ToolExecutionRuntime) -> None:
    """provider batch finalize 훅 호출(현재 no-op)."""
    finalize_batched_tool_results(
        messages=runtime.messages,
        tool_results_batch=runtime.tool_results_batch,
        provider=runtime.provider,
    )


__all__ = [
    "apply_orphan_protection",
    "build_segments_update_event",
    "finalize_tool_execution_batch",
]
