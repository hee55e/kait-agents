from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from kait_os_main.core.common.events import reset_event_trace_context, set_event_trace_context
from kait_os_main.core.common.observability import emit_execution_trace, performance_budget_trace_fields
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.flow import get_current_turn_runtime
from kait_os_main.utils.json_utils import safe_json_dumps
from kait_os_main.utils.sse_helper import sse
from kait_os_main.utils.text_coercion import coerce_optional_text

from .orchestration_stream_consumption_loop import (
    route_stream_exception,
    route_terminal_item,
)

_ASSISTANT_TEXT_EVENT_NAMES = frozenset(
    {"llm_token", "intermediate_token", "content", "content_chunk", "final_chunk"}
)
_LIVE_ASSISTANT_EVENT_NAMES = _ASSISTANT_TEXT_EVENT_NAMES | {
    "new_paragraph", "thinking", "reasoning_start", "reasoning_end",
    "tool_call_start", "tool_call_partial", "tool_call", "tool_use", "tool_start",
    "tool_result", "tool_end", "tool_error",
    "native_tool_call", "native_tool_update", "native_tool_result",
    "token_grid_update", "cognitive_segments_update",
}
_ASSISTANT_CONTENT_SEGMENT_TYPES = frozenset({"content", "thinking", "reasoning", "redacted_thinking"})


def _goal_publication_is_held() -> bool:
    runtime = get_current_turn_runtime()
    return bool(runtime is not None and runtime.goal_publication_held_at_start)


def _without_assistant_content_segments(segments: Any) -> list[dict[str, Any]]:
    if not isinstance(segments, list):
        return []
    return [
        segment
        for segment in segments
        if isinstance(segment, dict)
        and str(segment.get("type") or "").strip().lower() not in _ASSISTANT_CONTENT_SEGMENT_TYPES
    ]


def _has_foreign_stream_identity(service, parsed: dict[str, Any] | None) -> bool:
    payload = parsed.get("data") if parsed else None
    if not isinstance(payload, dict):
        return False
    for key in ("execution_id", "turn_id"):
        owner_id = coerce_optional_text(getattr(service, f"_current_{key}", None))
        source_id = coerce_optional_text(payload.get(key))
        if owner_id and source_id and owner_id != source_id:
            return True
    return False


def _normalize_live_assistant_event(
    service,
    event_data: Any,
    tool_lifecycle_state: dict[str, set[str]],
    *,
    parsed: dict[str, Any] | None = None,
) -> list[Any]:
    parsed = parsed if parsed is not None else sse.parse_event_data(event_data)
    if not parsed or parsed.get("event") not in _LIVE_ASSISTANT_EVENT_NAMES:
        return service._normalize_stream_event_contract(event_data, tool_lifecycle_state)
    if _has_foreign_stream_identity(service, parsed):
        return [event_data]

    boundary_id = coerce_optional_text(getattr(service, "_assistant_boundary_id", None))
    payload = parsed.get("data")
    if not boundary_id or not isinstance(payload, dict):
        return service._normalize_stream_event_contract(event_data, tool_lifecycle_state)

    # Producer tasks retain their copied trace context across both steering and
    # compaction. This ordered consumer owns the live boundary, not that snapshot.
    # Stamp before lifecycle normalization; its synthetic rows inherit this scope.
    if not isinstance(event_data, str) or payload.get("assistant_boundary_id") != boundary_id:
        parsed["data"] = {**payload, "assistant_boundary_id": boundary_id}
        event_data = safe_json_dumps(parsed, ensure_ascii=False) if isinstance(event_data, str) else parsed
    token = set_event_trace_context(
        execution_id=getattr(service, "_current_execution_id", None),
        turn_id=getattr(service, "_current_turn_id", None),
        assistant_boundary_id=boundary_id,
    )
    try:
        return service._normalize_stream_event_contract(event_data, tool_lifecycle_state)
    finally:
        reset_event_trace_context(token)


async def _handle_passthrough_item(
    service,
    *,
    event_data: Any,
    tool_lifecycle_state: dict[str, set[str]],
    request: ConversationTurnRequest,
    session_id: UUID,
) -> list[Any]:
    parsed = sse.parse_event_data(event_data)
    event_name = parsed.get("event") if parsed else None

    if _goal_publication_is_held() and event_name in _ASSISTANT_TEXT_EVENT_NAMES:
        return []
    if event_name == "session_compaction_summary":
        if not _has_foreign_stream_identity(service, parsed):
            split_boundary = getattr(service, "_split_personal_stream_progress_boundary", None)
            if callable(split_boundary):
                await split_boundary(request=request, session_id=session_id)
        # The summary's own snapshot identity/trace does not belong to the new assistant.
        return service._normalize_stream_event_contract(event_data, tool_lifecycle_state)
    return _normalize_live_assistant_event(service, event_data, tool_lifecycle_state, parsed=parsed)


async def _handle_cognitive_segments_item(
    service,
    *,
    processed: dict[str, Any],
    event_data: Any,
    request: ConversationTurnRequest,
    session_id: UUID,
    tool_lifecycle_state: dict[str, set[str]],
    capture_cognitive_segments_update,
    latest_cognitive_segments: list[dict[str, Any]] | None,
) -> tuple[list[Any], list[dict[str, Any]] | None]:
    source = sse.parse_event_data(event_data)
    if _has_foreign_stream_identity(service, source):
        # Do not rebuild (and claim) a foreign snapshot, or bypass the goal hold.
        return ([] if _goal_publication_is_held() else [event_data]), latest_cognitive_segments
    internal_segments = capture_cognitive_segments_update(processed)
    event_to_emit = event_data
    emit_segments = processed.get("segments")
    typed_tool_event = processed.get("typed_tool_event")
    if internal_segments is not None:
        if _goal_publication_is_held():
            internal_segments = _without_assistant_content_segments(internal_segments)
            emit_segments = _without_assistant_content_segments(emit_segments)
            if isinstance(processed.get("internal_segments"), list):
                processed["internal_segments"] = internal_segments
            if isinstance(processed.get("segments"), list):
                processed["segments"] = emit_segments
        latest_cognitive_segments = internal_segments or None
        if internal_segments:
            await service._push_owner_scoped_viewport_segments(
                request=request,
                session_id=session_id,
                segments=internal_segments,
            )
        # Live tool events are emitted *typed* (tool_call/tool_result/native_*) so
        # Studio reduces them directly instead of reconstructing tools by merging
        # snapshots. The `segments` live-snapshot emit remains only for genuine
        # cognitive_segments_update snapshots (build_segments_update_event).
        if isinstance(typed_tool_event, dict) and typed_tool_event.get("event"):
            name = typed_tool_event["event"]
            event_to_emit = sse.create_event(
                name, typed_tool_event.get("data") or {},
                event_id=source.get("id") if source and source.get("event") == name else None,
            )
        elif isinstance(emit_segments, list) and emit_segments:
            event_to_emit = sse.create_event(
                "cognitive_segments_update", {"segments": emit_segments},
                event_id=source.get("id") if source else None,
            )
        else:
            event_to_emit = None
    normalized_events = (
        _normalize_live_assistant_event(service, event_to_emit, tool_lifecycle_state)
        if event_to_emit is not None
        else []
    )
    return normalized_events, latest_cognitive_segments


def _apply_non_terminal_durable_boundary(service, *, processed: dict[str, Any]) -> None:
    boundary_event = str(processed.get("event") or "").strip()
    if boundary_event not in {"input_consumed", "input_injection_turn_start"}:
        return
    apply_boundary = getattr(service, "_apply_personal_input_consumed_boundary", None)
    if not callable(apply_boundary):
        raise RuntimeError(
            f"Conversation stream {boundary_event} requires a durable assistant boundary owner"
        )
    boundary_data = processed.get("data") if isinstance(processed.get("data"), dict) else {}
    journal_seq = boundary_data.get("journal_seq", processed.get("journal_seq"))
    journal_execution_id = boundary_data.get(
        "journal_execution_id",
        processed.get("journal_execution_id"),
    )
    apply_boundary(
        journal_seq=journal_seq,
        journal_execution_id=journal_execution_id,
    )


async def _handle_non_terminal_item(
    service,
    *,
    processed: dict[str, Any],
    event_data: Any,
    request: ConversationTurnRequest,
    session_id: UUID,
    tool_lifecycle_state: dict[str, set[str]],
    route_non_terminal_processed_event,
) -> list[Any]:
    route_type, routed_event = route_non_terminal_processed_event(processed=processed, request=request)
    if route_type == "emit":
        return _normalize_live_assistant_event(service, routed_event, tool_lifecycle_state)
    if route_type == "raw_passthrough":
        return _normalize_live_assistant_event(service, event_data, tool_lifecycle_state)
    return []


async def _route_consumption_exception(
    service,
    *,
    stream_exc: Exception,
    request,
    ai_instance,
    session_id,
    background_tasks,
    request_info,
    interrupt_mode,
    latest_cognitive_segments,
    start_time,
    attachment_handler,
):
    async for routed_event in route_stream_exception(
        service, error=stream_exc, request=request, ai_instance=ai_instance,
        session_id=session_id, background_tasks=background_tasks, request_info=request_info,
        interrupt_mode=interrupt_mode, latest_cognitive_segments=latest_cognitive_segments,
        start_time=start_time, attachment_handler=attachment_handler,
    ):
        yield routed_event

@dataclass(frozen=True)
class _ConsumptionContext:
    service: Any
    request: ConversationTurnRequest
    ai_instance: Any
    session_id: UUID
    background_tasks: Any
    request_info: Any
    interrupt_mode: str
    attachment_handler: Any
    tool_lifecycle_state: dict[str, set[str]]
    capture_cognitive_segments_update: Any
    handle_terminal_stream_event: Any
    route_non_terminal_processed_event: Any


@dataclass
class _ConsumptionState:
    start_time: float
    latest_cognitive_segments: list[dict[str, Any]] | None = None


async def _route_terminal_consumption_item(
    context: _ConsumptionContext,
    state: _ConsumptionState,
    *,
    event_data: Any,
    processed: dict[str, Any],
):
    async for routed_event in route_terminal_item(
        event_data=event_data,
        processed=processed,
        request=context.request,
        ai_instance=context.ai_instance,
        session_id=context.session_id,
        background_tasks=context.background_tasks,
        request_info=context.request_info,
        interrupt_mode=context.interrupt_mode,
        latest_cognitive_segments=state.latest_cognitive_segments,
        start_time=state.start_time,
        handle_terminal_stream_event=context.handle_terminal_stream_event,
        emit_execution_trace_fn=emit_execution_trace,
        performance_budget_trace_fields_fn=performance_budget_trace_fields,
    ):
        yield routed_event


async def _consume_orchestrator_item(
    context: _ConsumptionContext,
    state: _ConsumptionState,
    *,
    item: dict[str, Any],
):
    service = context.service
    kind, event_data = item["kind"], item["event_data"]
    processed = item.get("processed")
    if kind == "non_terminal" and isinstance(processed, dict):
        _apply_non_terminal_durable_boundary(service, processed=processed)
    typed_tool_event = (
        processed.get("typed_tool_event")
        if kind == "cognitive_segments_update" and isinstance(processed, dict)
        else None
    )
    if isinstance(typed_tool_event, dict) and typed_tool_event.get("event"):
        normalized, state.latest_cognitive_segments = await _handle_cognitive_segments_item(
            service,
            processed=processed,
            event_data=event_data,
            request=context.request,
            session_id=context.session_id,
            tool_lifecycle_state=context.tool_lifecycle_state,
            capture_cognitive_segments_update=context.capture_cognitive_segments_update,
            latest_cognitive_segments=state.latest_cognitive_segments,
        )
        for event in normalized:
            yield event
        return
    if kind == "passthrough":
        for event in await _handle_passthrough_item(
            service,
            event_data=event_data,
            tool_lifecycle_state=context.tool_lifecycle_state,
            request=context.request,
            session_id=context.session_id,
        ):
            yield event
        return
    if not isinstance(processed, dict):
        return
    if kind == "cognitive_segments_update":
        normalized, state.latest_cognitive_segments = await _handle_cognitive_segments_item(
            service,
            processed=processed,
            event_data=event_data,
            request=context.request,
            session_id=context.session_id,
            tool_lifecycle_state=context.tool_lifecycle_state,
            capture_cognitive_segments_update=context.capture_cognitive_segments_update,
            latest_cognitive_segments=state.latest_cognitive_segments,
        )
        for event in normalized:
            yield event
        return
    if kind == "terminal":
        async for event in _route_terminal_consumption_item(
            context,
            state,
            event_data=event_data,
            processed=processed,
        ):
            yield event
        return
    for event in await _handle_non_terminal_item(
        service,
        processed=processed,
        event_data=event_data,
        request=context.request,
        session_id=context.session_id,
        tool_lifecycle_state=context.tool_lifecycle_state,
        route_non_terminal_processed_event=context.route_non_terminal_processed_event,
    ):
        yield event


async def consume_orchestrator_stream_items(
    service,
    *,
    item_iterator,
    request: ConversationTurnRequest,
    ai_instance,
    session_id: UUID,
    background_tasks,
    request_info,
    interrupt_mode: str,
    attachment_handler,
    tool_lifecycle_state: dict[str, set[str]],
    capture_cognitive_segments_update,
    handle_terminal_stream_event,
    route_non_terminal_processed_event,
):
    context = _ConsumptionContext(
        service=service,
        request=request,
        ai_instance=ai_instance,
        session_id=session_id,
        background_tasks=background_tasks,
        request_info=request_info,
        interrupt_mode=interrupt_mode,
        attachment_handler=attachment_handler,
        tool_lifecycle_state=tool_lifecycle_state,
        capture_cognitive_segments_update=capture_cognitive_segments_update,
        handle_terminal_stream_event=handle_terminal_stream_event,
        route_non_terminal_processed_event=route_non_terminal_processed_event,
    )
    state = _ConsumptionState(start_time=time.time())
    while True:
        try:
            item = await item_iterator.__anext__()
        except StopAsyncIteration:
            return
        except Exception as stream_exc:
            async for event in _route_consumption_exception(
                service,
                stream_exc=stream_exc,
                request=request,
                ai_instance=ai_instance,
                session_id=session_id,
                background_tasks=background_tasks,
                request_info=request_info,
                interrupt_mode=interrupt_mode,
                latest_cognitive_segments=state.latest_cognitive_segments,
                start_time=state.start_time,
                attachment_handler=attachment_handler,
            ):
                yield event
            return
        item_events = _consume_orchestrator_item(context, state, item=item)
        try:
            async for event in item_events:
                yield event
        finally:
            await item_events.aclose()
