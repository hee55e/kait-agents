from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.flow import get_current_turn_runtime


@dataclass(slots=True)
class TerminalPersistenceRuntime:
    state: dict[str, Any]
    event_reason: str | None
    should_persist_interrupted: bool
    is_interrupted: bool
    processed_for_persistence: dict[str, Any]
    latest_cognitive_segments_for_persistence: list[dict[str, Any]] | None
    interrupted_tool_result_events: list[dict[str, Any]]
    persistence_completed: bool = False


def observe_terminal_handler_delay(*, service, processed: dict[str, Any], log) -> None:
    stream_handler = getattr(service, "stream_handler", None)
    terminal_event_monotonic = getattr(stream_handler, "last_terminal_event_monotonic", None)
    terminal_to_handler_delay_ms = (
        int((time.perf_counter() - terminal_event_monotonic) * 1000)
        if isinstance(terminal_event_monotonic, (int, float))
        else None
    )
    if terminal_to_handler_delay_ms is not None:
        log.info(
            "[ConversationService] terminal event observed by stream handler %dms before terminal orchestration (%s)",
            terminal_to_handler_delay_ms,
            processed.get("event"),
        )


async def build_terminal_persistence_runtime(
    *,
    service,
    processed: dict[str, Any],
    request: ConversationTurnRequest,
    session_id: UUID,
    interrupt_mode: str,
    latest_cognitive_segments: list[dict[str, Any]] | None,
    resolve_terminal_event_state_context,
    build_interrupted_tool_result_events_to_emit,
    build_boundary_drained_terminal_processed,
) -> TerminalPersistenceRuntime:
    state, event_reason, should_persist_interrupted = resolve_terminal_event_state_context(
        processed=processed,
        interrupt_mode=interrupt_mode,
        latest_cognitive_segments=latest_cognitive_segments,
    )
    is_interrupted = bool(state["is_interrupted"])
    processed_for_persistence = processed
    latest_cognitive_segments_for_persistence = latest_cognitive_segments
    interrupted_tool_result_events = []
    if is_interrupted:
        interrupted_tool_result_events = build_interrupted_tool_result_events_to_emit(
            processed=processed,
            latest_cognitive_segments=latest_cognitive_segments,
            event_reason=event_reason,
        )
    if is_interrupted and should_persist_interrupted and not request.world_session_id:
        persist_boundary = getattr(service, "_persist_personal_interrupted_canonical_boundary", None)
        if callable(persist_boundary):
            boundary_projection_coverage_receipts: list[dict[str, Any]] = []
            boundary_persisted = await persist_boundary(
                request=request,
                session_id=session_id,
                metadata_overrides={
                    "interrupted": True,
                    "interrupt_reason": event_reason or "cancelled",
                },
                fallback_final_response=processed.get("final_response"),
                fallback_ui_stream=processed.get("ui_stream"),
                fallback_cognitive_segments=latest_cognitive_segments,
                fallback_metadata=processed.get("metadata") if isinstance(processed.get("metadata"), dict) else None,
                projection_coverage_receipts=boundary_projection_coverage_receipts,
            )
            if boundary_persisted and boundary_projection_coverage_receipts:
                processed_for_persistence = build_boundary_drained_terminal_processed(
                    processed=processed,
                    event_reason=event_reason,
                    stream_progress_persistence_source="conversation_stream_interrupt_boundary",
                    projection_coverage_receipts=boundary_projection_coverage_receipts,
                )
                latest_cognitive_segments_for_persistence = None
    return TerminalPersistenceRuntime(
        state=state,
        event_reason=event_reason,
        should_persist_interrupted=should_persist_interrupted,
        is_interrupted=is_interrupted,
        processed_for_persistence=processed_for_persistence,
        latest_cognitive_segments_for_persistence=latest_cognitive_segments_for_persistence,
        interrupted_tool_result_events=interrupted_tool_result_events,
    )


async def persist_terminal_runtime(
    *,
    service,
    runtime: TerminalPersistenceRuntime,
    request: ConversationTurnRequest,
    ai_instance,
    session_id: UUID,
    processing_time_ms: int,
    background_tasks,
    request_info,
    interrupt_mode: str,
    persist_terminal_event_outcome,
    log,
) -> None:
    async def _invoke_pipeline_end(*, processed: dict[str, Any]) -> bool:
        return await service._handle_pipeline_end(
            request=request,
            ai_instance=ai_instance,
            session_id=session_id,
            processed=processed,
            processing_time_ms=processing_time_ms,
            background_tasks=background_tasks,
            request_info=request_info,
        )

    persistence_start_monotonic = time.perf_counter()
    if getattr(service, "unit_of_work", None) is None:
        runtime.persistence_completed = await persist_terminal_event_outcome(
            state=runtime.state,
            processed=runtime.processed_for_persistence,
            latest_cognitive_segments=runtime.latest_cognitive_segments_for_persistence,
            interrupt_mode=interrupt_mode,
            log=log,
            handle_pipeline_end=_invoke_pipeline_end,
            handle_pipeline_end_kwargs={},
        )
    else:
        async with service._require_unit_of_work().open("conversation.terminal") as terminal_db:
            previous_db = service.db
            service.db = terminal_db
            try:
                runtime.persistence_completed = await persist_terminal_event_outcome(
                    state=runtime.state,
                    processed=runtime.processed_for_persistence,
                    latest_cognitive_segments=runtime.latest_cognitive_segments_for_persistence,
                    interrupt_mode=interrupt_mode,
                    log=log,
                    handle_pipeline_end=_invoke_pipeline_end,
                    handle_pipeline_end_kwargs={},
                )
            finally:
                service.db = previous_db
    persistence_duration_ms = int((time.perf_counter() - persistence_start_monotonic) * 1000)
    log.info(
        "[ConversationService] terminal persistence completed=%s duration_ms=%d event=%s interrupted=%s",
        runtime.persistence_completed,
        persistence_duration_ms,
        runtime.processed_for_persistence.get("event"),
        runtime.is_interrupted,
    )
    runtime.state["persistence_completed"] = runtime.persistence_completed


def schedule_post_turn_governance(*, service, request: ConversationTurnRequest, session_id: UUID, runtime: TerminalPersistenceRuntime, log) -> None:
    if runtime.is_interrupted:
        return
    try:
        from kait_os_main.services.governance.terminal_scheduler import (
            schedule_post_turn_governance_after_terminal_persistence,
        )

        schedule_post_turn_governance_after_terminal_persistence(
            persistence_completed=bool(runtime.persistence_completed),
            is_interrupted=bool(runtime.is_interrupted),
            world_session_id=request.world_session_id,
            user_id=getattr(service, "_user_uuid", None),
            session_id=session_id,
            target_ai_instance_id=request.ai_instance_id,
            reviewed_turn_id=getattr(service, "_current_turn_id", None),
            reviewed_execution_id=getattr(service, "_current_execution_id", None),
            request_metadata=request.metadata if isinstance(request.metadata, dict) else None,
            source="conversation_terminal_persistence",
            commit_after_inactive_cycle=True,
        )
    except Exception as governance_exc:
        log.debug("[ConversationService] post-turn governance scheduling skipped: %s", governance_exc)


def _goal_publication_is_held_for_request(*, service, request: ConversationTurnRequest) -> bool:
    turn_runtime = get_current_turn_runtime()
    if turn_runtime is None or turn_runtime.source_request_identity != id(request):
        retained = getattr(service, "_current_turn_runtime_state", None)
        turn_runtime = (
            retained
            if retained is not None and retained.source_request_identity == id(request)
            else None
        )
    receipt = getattr(turn_runtime, "goal_publication_receipt", None)
    return isinstance(receipt, dict) and receipt.get("status") == "held"


def schedule_goal_continuation(*, service, request: ConversationTurnRequest, session_id: UUID, runtime: TerminalPersistenceRuntime, log) -> None:
    if runtime.is_interrupted or _goal_publication_is_held_for_request(service=service, request=request):
        return
    try:
        from kait_os_main.services.execution.goal_continuation_scheduler import (
            schedule_goal_continuation_after_terminal_persistence,
        )

        schedule_goal_continuation_after_terminal_persistence(
            persistence_completed=bool(runtime.persistence_completed),
            is_interrupted=bool(runtime.is_interrupted),
            world_session_id=request.world_session_id,
            user_id=getattr(service, "_user_uuid", None),
            session_id=session_id,
            target_ai_instance_id=request.ai_instance_id,
            reviewed_turn_id=getattr(service, "_current_turn_id", None),
            reviewed_execution_id=getattr(service, "_current_execution_id", None),
            request_metadata=request.metadata if isinstance(request.metadata, dict) else None,
            terminal_status="completed",
            source="conversation_terminal_after_terminal_event_built",
        )
    except Exception as goal_exc:
        log.debug("[ConversationService] goal continuation scheduling skipped: %s", goal_exc)
