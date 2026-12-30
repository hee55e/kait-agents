from __future__ import annotations

import copy
import time
from typing import Any
from uuid import UUID

from kait_os_main.core.common.cognitive_segment import materialize_cognitive_segments_from_metadata
from kait_os_main.core.common.enums import SegmentType
from kait_os_main.core.common.events import EventType
from kait_os_main.core.common.persistable_processors import (
    resolve_persistable_processors,
    set_persistable_processors,
)
from kait_os_main.core.common.terminal_finality import (
    is_open_tool_call_segment,
    is_resolved_tool_activity_segment,
)
from kait_os_main.core.common.tool_turn_repair import normalize_tool_turn_id
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.flow import (
    derive_terminal_event_state,
    extract_terminal_event_reason,
    get_current_turn_runtime,
    persist_terminal_event_outcome,
    should_emit_session_updated,
)
from kait_os_main.services.conversation.interaction.core.interrupted import (
    has_renderable_interrupted_progress as _has_renderable_interrupted_progress,
)
from kait_os_main.services.conversation.interaction.core.interrupted import (
    resolve_interrupted_reason_policy as _resolve_interrupted_reason_policy,
)
from kait_os_main.services.conversation.interaction.core.interrupted import (
    should_persist_interrupted as _should_persist_interrupted,
)
from kait_os_main.services.conversation.interaction.flows.orchestration_stream_terminal_runtime import (
    build_terminal_persistence_runtime,
    observe_terminal_handler_delay,
    persist_terminal_runtime,
    schedule_goal_continuation,
    schedule_post_turn_governance,
)
from kait_os_main.utils.json_utils import safe_json_dumps
from kait_os_main.utils.sse_helper import sse

# Re-export canonical interrupted helpers under the public names expected by
# orchestration_stream.py runtime imports. The module intentionally binds the
# shared flow SSOT helpers through private aliases during composition, but the
# names themselves must still exist as importable module globals.
resolve_interrupted_reason_policy = _resolve_interrupted_reason_policy
should_persist_interrupted = _should_persist_interrupted
has_renderable_interrupted_progress = _has_renderable_interrupted_progress


def build_terminal_event_to_emit(
    *,
    event_data: Any,
    processed: dict[str, Any],
    is_interrupted: bool,
    event_reason: str | None,
    should_persist_interrupted: bool,
    state: dict[str, Any],
) -> Any:
    if not isinstance(processed, dict):
        return event_data

    event_name = str(processed.get("event") or (event_data.get("event") if isinstance(event_data, dict) else "")).strip()
    if not event_name:
        return event_data

    payload: dict[str, Any] = {
        key: value
        for key, value in processed.items()
        if key != "event"
    }
    # ui_stream is a volatile stream-progress snapshot, not terminal response authority.
    payload.pop("ui_stream", None)
    # pipeline_state is execution-internal/debug state. It can contain
    # original_user_input and execution_logs, and must not be re-broadcast in
    # the assistant-facing terminal SSE payload after persistence has consumed
    # it. Terminal transport should expose the ordered assistant result, not the
    # whole execution context that produced it.
    payload.pop("pipeline_state", None)
    if event_reason:
        payload.setdefault("reason", event_reason)
    if is_interrupted:
        payload["interrupted"] = True
        payload["should_persist_interrupted"] = should_persist_interrupted
        reason_category = state.get("reason_category")
        if reason_category:
            payload["reason_category"] = reason_category
        reason_policy = state.get("reason_policy")
        payload["reason_policy"] = dict(reason_policy) if isinstance(reason_policy, dict) else {}

    event_to_emit_name = event_name
    if event_name == EventType.PIPELINE_END.value:
        event_to_emit_name = EventType.PIPELINE_STATUS_UPDATE.value
        payload.setdefault("status", "idle")
        payload.setdefault("pipeline_status", "idle")

    event_to_emit: dict[str, Any] = {
        "event": event_to_emit_name,
        "data": payload,
    }
    if isinstance(event_data, dict):
        nested_event_data = event_data.get("data")
        if not isinstance(nested_event_data, dict):
            nested_event_data = {}
        for key in ("id", "event_id", "execution_id", "turn_id"):
            outer_value = event_data.get(key)
            nested_value = nested_event_data.get(key)
            if (
                outer_value not in (None, "")
                and nested_value not in (None, "")
                and str(outer_value) != str(nested_value)
            ):
                continue
            value = outer_value if outer_value not in (None, "") else nested_value
            if value not in (None, ""):
                event_to_emit[key] = value
                if key in {"execution_id", "turn_id"}:
                    payload[key] = value
    return event_to_emit


def encode_terminal_event_for_sse(event_to_emit: Any) -> Any:
    """Encode terminal dict events into JSON data before EventSourceResponse sees them.

    sse-starlette treats a yielded dict as a native ServerSentEvent and applies
    ``str(data)`` to non-string ``data`` values. That emits Python repr (single
    quotes) instead of JSON. Most KAIT stream events are already JSON strings;
    terminal dict events need this explicit final transport encoding.
    """
    if not isinstance(event_to_emit, dict):
        return event_to_emit
    if not isinstance(event_to_emit.get("data"), dict):
        return event_to_emit
    encoded = dict(event_to_emit)
    encoded["data"] = safe_json_dumps(event_to_emit["data"], ensure_ascii=False)
    return encoded


def _build_boundary_drained_terminal_processed(
    *,
    processed: dict[str, Any],
    event_reason: str | None,
    stream_progress_persistence_source: str = "conversation_stream_interrupt_boundary",
    projection_coverage_receipts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    drained = copy.deepcopy(processed) if isinstance(processed, dict) else {}
    pipeline_state = drained.get("pipeline_state")
    drained["final_response"] = ""
    drained["ui_stream"] = ""
    drained["attachments"] = []
    drained["pipeline_state"] = pipeline_state if isinstance(pipeline_state, dict) else {}
    metadata = drained.get("metadata")
    existing_metadata = metadata if isinstance(metadata, dict) else {}
    drained_metadata: dict[str, Any] = {}
    for key in ("execution_id", "turn_id", "trace_key", "trace_key_source"):
        value = existing_metadata.get(key)
        if value in (None, ""):
            continue
        drained_metadata[key] = value
    drained_metadata["interrupted"] = True
    drained_metadata["stream_progress_already_persisted"] = True
    drained_metadata["stream_progress_persistence_source"] = stream_progress_persistence_source
    drained_metadata["terminal_persistence_drained"] = True
    if isinstance(projection_coverage_receipts, list) and projection_coverage_receipts:
        drained_metadata["projection_coverage_receipt"] = copy.deepcopy(
            projection_coverage_receipts[-1]
        )
        drained_metadata["projection_coverage_receipts"] = copy.deepcopy(
            projection_coverage_receipts
        )
    if event_reason not in (None, ""):
        drained_metadata["interrupt_reason"] = event_reason
    drained["metadata"] = drained_metadata
    drained["stream_progress_already_persisted"] = True
    drained["stream_progress_persistence_source"] = stream_progress_persistence_source
    drained["terminal_persistence_drained"] = True
    set_persistable_processors(drained, [])
    return drained


def _segment_tool_turn_id(segment: dict[str, Any]) -> str:
    return normalize_tool_turn_id(segment.get("tool_call_id") or segment.get("tool_use_id") or segment.get("id"))


def _collect_resolved_tool_turn_ids_from_segments(segments: list[dict[str, Any]]) -> set[str]:
    resolved_ids: set[str] = set()
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        if is_resolved_tool_activity_segment(segment):
            tool_turn_id = _segment_tool_turn_id(segment)
            if tool_turn_id:
                resolved_ids.add(tool_turn_id)
    return resolved_ids


def _build_interrupted_tool_result_events_to_emit(
    *,
    processed: dict[str, Any],
    latest_cognitive_segments: list[dict[str, Any]] | None,
    event_reason: str | None,
) -> list[dict[str, Any]]:
    segments = (
        copy.deepcopy(latest_cognitive_segments)
        if isinstance(latest_cognitive_segments, list)
        else materialize_cognitive_segments_from_metadata(processed.get("metadata"))
        if isinstance(processed.get("metadata"), dict)
        else []
    )
    if not isinstance(segments, list) or not segments:
        return []

    interrupted_events: list[dict[str, Any]] = []
    seen_tool_call_ids: set[str] = set()
    resolved_tool_turn_ids = _collect_resolved_tool_turn_ids_from_segments(segments)
    interrupted_reason = str(event_reason or "cancelled").strip() or "cancelled"
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        segment_type = str(segment.get("type") or "").strip().lower()
        if segment_type not in {
            SegmentType.TOOL_CALL.value,
            SegmentType.NATIVE_TOOL_CALL.value,
        }:
            continue
        tool_turn_id = _segment_tool_turn_id(segment)
        tool_call_id = str(segment.get("tool_call_id") or segment.get("tool_use_id") or segment.get("id") or "").strip()
        tool_name = str(segment.get("tool_name") or segment.get("name") or "").strip()
        if not tool_turn_id or not tool_call_id or not tool_name or tool_turn_id in seen_tool_call_ids:
            continue
        if tool_turn_id in resolved_tool_turn_ids or not is_open_tool_call_segment(segment):
            continue
        seen_tool_call_ids.add(tool_turn_id)
        event_name = (
            "native_tool_result"
            if segment_type == SegmentType.NATIVE_TOOL_CALL.value
            else "tool_result"
        )
        interrupted_events.append(
            {
                "event": event_name,
                "data": {
                    "tool_call_id": tool_call_id,
                    "tool_name": tool_name,
                    "tool_args": copy.deepcopy(segment.get("tool_args") or {}),
                    "result": {"status": "interrupted"},
                    "status": "interrupted",
                    "completed": True,
                    "interrupted": True,
                    "interrupted_reason": interrupted_reason,
                    "message": "Interrupted before the tool returned a final result.",
                },
            }
        )
    return interrupted_events


def _resolve_terminal_event_state_context(
    *,
    processed: dict[str, Any],
    interrupt_mode: str,
    latest_cognitive_segments: list[dict[str, Any]] | None,
) -> tuple[dict[str, Any], str | None, bool]:
    state = derive_terminal_event_state(
        processed=processed,
        interrupt_mode=interrupt_mode,
        latest_cognitive_segments=latest_cognitive_segments,
        extract_terminal_event_reason=extract_terminal_event_reason,
        should_persist_interrupted=_should_persist_interrupted,
        resolve_interrupted_reason_policy=_resolve_interrupted_reason_policy,
        has_renderable_interrupted_progress=_has_renderable_interrupted_progress,
    )
    event_reason = state.get("event_reason")
    is_interrupted = bool(state["is_interrupted"])
    if is_interrupted:
        should_persist_interrupted = bool(state.get("should_persist_interrupted", True))
    else:
        should_persist_interrupted = True
        state["should_persist_interrupted"] = True
    return state, event_reason, should_persist_interrupted


def _extract_intentional_goal_silent_close_marker(processed: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(processed, dict):
        return None

    metadata_candidates: list[dict[str, Any]] = []
    event_metadata = processed.get("metadata")
    if isinstance(event_metadata, dict):
        metadata_candidates.append(event_metadata)
    for processor in resolve_persistable_processors(processed, dict_only=True):
        processor_metadata = processor.get("metadata")
        if isinstance(processor_metadata, dict):
            metadata_candidates.append(processor_metadata)

    for metadata in metadata_candidates:
        marker = metadata.get("goal_silent_close")
        if isinstance(marker, dict) and marker.get("intentional") is True:
            return copy.deepcopy(marker)
    return None


async def _emit_session_updated_if_needed(
    service,
    *,
    request: ConversationTurnRequest,
    session_id: UUID,
    is_interrupted: bool,
    should_persist_interrupted: bool,
    persistence_completed: bool,
    processed: dict[str, Any],
):
    if service._is_delegated_turn_request(request) or not should_emit_session_updated(
        is_interrupted=is_interrupted,
        should_persist_interrupted=should_persist_interrupted,
    ):
        return None

    session_payload = await service._build_session_update_payload(session_id)
    if not session_payload:
        return None

    session_payload = service._annotate_session_update_payload(payload=session_payload, request=request)

    turn_runtime = get_current_turn_runtime()
    if turn_runtime is not None and turn_runtime.source_request_identity == id(request):
        for key, value in (
            ("execution_id", turn_runtime.execution_id),
            ("turn_id", turn_runtime.turn_id),
        ):
            normalized_value = str(value or "").strip()
            if normalized_value:
                session_payload.setdefault(key, normalized_value)
    if persistence_completed:
        session_payload["delivery_status"] = "persisted"
        goal_silent_close = _extract_intentional_goal_silent_close_marker(processed)
        if goal_silent_close is not None:
            session_payload["goal_silent_close"] = goal_silent_close
    return session_payload


def _goal_publication_is_held_after_terminal() -> bool:
    runtime = get_current_turn_runtime()
    receipt = runtime.goal_publication_receipt if runtime is not None else None
    return isinstance(receipt, dict) and receipt.get("status") == "held"


async def handle_terminal_stream_event(
    service,
    *,
    event_data: Any,
    processed: dict[str, Any],
    request: ConversationTurnRequest,
    ai_instance,
    session_id: UUID,
    background_tasks,
    request_info,
    interrupt_mode: str,
    latest_cognitive_segments: list[dict[str, Any]] | None,
    start_time: float,
    log,
):
    processing_time_ms = int((time.time() - start_time) * 1000)
    observe_terminal_handler_delay(service=service, processed=processed, log=log)
    runtime = await build_terminal_persistence_runtime(
        service=service,
        processed=processed,
        request=request,
        session_id=session_id,
        interrupt_mode=interrupt_mode,
        latest_cognitive_segments=latest_cognitive_segments,
        resolve_terminal_event_state_context=_resolve_terminal_event_state_context,
        build_interrupted_tool_result_events_to_emit=_build_interrupted_tool_result_events_to_emit,
        build_boundary_drained_terminal_processed=_build_boundary_drained_terminal_processed,
    )
    await persist_terminal_runtime(
        service=service,
        runtime=runtime,
        request=request,
        ai_instance=ai_instance,
        session_id=session_id,
        processing_time_ms=processing_time_ms,
        background_tasks=background_tasks,
        request_info=request_info,
        interrupt_mode=interrupt_mode,
        persist_terminal_event_outcome=persist_terminal_event_outcome,
        log=log,
    )
    schedule_post_turn_governance(service=service, request=request, session_id=session_id, runtime=runtime, log=log)
    clear_pending_input_injections = getattr(service, "_clear_pending_input_injections", None)
    if runtime.is_interrupted and callable(clear_pending_input_injections):
        clear_pending_input_injections()
    for interrupted_tool_result_event in runtime.interrupted_tool_result_events:
        yield interrupted_tool_result_event
    if getattr(service, "unit_of_work", None) is None:
        session_payload = await _emit_session_updated_if_needed(
            service,
            request=request,
            session_id=session_id,
            is_interrupted=runtime.is_interrupted,
            should_persist_interrupted=runtime.should_persist_interrupted,
            persistence_completed=runtime.persistence_completed,
            processed=processed,
        )
    else:
        async with service._require_unit_of_work().open("conversation.terminal_session_update") as session_update_db:
            previous_db = service.db
            service.db = session_update_db
            try:
                session_payload = await _emit_session_updated_if_needed(
                    service,
                    request=request,
                    session_id=session_id,
                    is_interrupted=runtime.is_interrupted,
                    should_persist_interrupted=runtime.should_persist_interrupted,
                    persistence_completed=runtime.persistence_completed,
                    processed=processed,
                )
            finally:
                service.db = previous_db
    if session_payload:
        yield sse.create_event(EventType.SESSION_UPDATED, session_payload)
        await service._publish_session_updated_global(session_payload)
    if _goal_publication_is_held_after_terminal():
        return
    terminal_sse_event = encode_terminal_event_for_sse(
        build_terminal_event_to_emit(
            event_data=event_data,
            processed=processed,
            is_interrupted=runtime.is_interrupted,
            event_reason=runtime.event_reason,
            should_persist_interrupted=runtime.should_persist_interrupted,
            state=runtime.state,
        )
    )
    yield terminal_sse_event
    # Crossing the yield is the Owner-facing publication boundary. Automatic
    # same-session work may be considered only after the terminal event has been
    # handed to the transport consumer; admission still applies the durable active-
    # execution single-flight fence before queue publication.
    schedule_goal_continuation(service=service, request=request, session_id=session_id, runtime=runtime, log=log)
    if runtime.is_interrupted:
        return
