from __future__ import annotations

import time
from typing import Any
from uuid import UUID

from kait_os_main.core.common.observability import emit_execution_trace, performance_budget_trace_fields
from kait_os_main.schemas.conversation import ConversationTurnRequest


async def route_terminal_item(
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
    handle_terminal_stream_event,
    emit_execution_trace_fn=emit_execution_trace,
    performance_budget_trace_fields_fn=performance_budget_trace_fields,
):
    terminal_started_at = time.perf_counter()
    terminal_routed_count = 0
    terminal_status = "completed"
    try:
        async for routed_event in handle_terminal_stream_event(
            event_data=event_data,
            processed=processed,
            request=request,
            ai_instance=ai_instance,
            session_id=session_id,
            background_tasks=background_tasks,
            request_info=request_info,
            interrupt_mode=interrupt_mode,
            latest_cognitive_segments=latest_cognitive_segments,
            start_time=start_time,
        ):
            terminal_routed_count += 1
            yield routed_event
    except Exception:
        terminal_status = "error"
        raise
    finally:
        emit_execution_trace_fn(
            "conversation.orchestrator_event.terminal_reconciliation",
            **performance_budget_trace_fields_fn("streaming_delivery_efficiency"),
            status=terminal_status,
            operation="terminal_reconciliation",
            terminal_event_type=processed.get("event"),
            terminal_routed_event_count=terminal_routed_count,
            duration_ms=round(max(0.0, (time.perf_counter() - terminal_started_at) * 1000), 3),
        )


async def route_stream_exception(
    service,
    *,
    error: Exception,
    request: ConversationTurnRequest,
    ai_instance,
    session_id: UUID,
    background_tasks,
    request_info,
    interrupt_mode: str,
    latest_cognitive_segments: list[dict[str, Any]] | None,
    start_time: float,
    attachment_handler,
):
    async for routed_event in service._emit_stream_exception_events(
        error=error,
        request=request,
        ai_instance=ai_instance,
        session_id=session_id,
        background_tasks=background_tasks,
        request_info=request_info,
        interrupt_mode=interrupt_mode,
        latest_cognitive_segments=latest_cognitive_segments,
        start_time=start_time,
        attachment_handler=attachment_handler,
    ):
        yield routed_event
