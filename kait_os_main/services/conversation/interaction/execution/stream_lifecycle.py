from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.events import reset_event_trace_context
from kait_os_main.core.common.interrupted_policy import is_backend_restart_reason
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.flow import (
    TurnRuntimeState,
    cleanup_request_context,
    get_current_turn_runtime,
)
from kait_os_main.services.conversation.interaction.runtime.active_streams import (
    unregister_active_conversation_stream,
)
from kait_os_main.services.execution.runtime_continuity import append_runtime_continuity_checkpoint


@dataclass(frozen=True, slots=True)
class StreamTurnLifecycle:
    turn_runtime: TurnRuntimeState
    turn_runtime_token: Any
    active_stream_id: str
    stream_started: float
    execution_id: str | None
    turn_id: str


def start_stream_turn_lifecycle(
    *,
    request: ConversationTurnRequest,
    interrupt_mode: str,
    execution_id: str | None,
    turn_id: str,
    turn_runtime: TurnRuntimeState,
    turn_runtime_token: Any,
    active_stream_id: str,
    emit_trace: Any,
) -> StreamTurnLifecycle:
    stream_started = time.perf_counter()
    emit_trace(
        "conversation.stream_turn.started",
        execution_id=execution_id,
        turn_id=turn_id,
        session_id=str(request.session_id or request.world_session_id or "") or None,
        ai_instance_id=str(request.ai_instance_id),
        input_type=getattr(request, "input_type", None),
        interrupt_mode=interrupt_mode,
        attachment_count=len(request.attachments or []),
    )
    return StreamTurnLifecycle(
        turn_runtime=turn_runtime,
        turn_runtime_token=turn_runtime_token,
        active_stream_id=active_stream_id,
        stream_started=stream_started,
        execution_id=execution_id,
        turn_id=turn_id,
    )


def emit_stream_turn_cancelled_trace(
    *,
    lifecycle: StreamTurnLifecycle,
    emitted_event_count: int,
    emit_trace: Any,
) -> None:
    emit_trace(
        "conversation.stream_turn.cancelled",
        status="warning",
        execution_id=lifecycle.execution_id,
        turn_id=lifecycle.turn_id,
        emitted_event_count=emitted_event_count,
        duration_ms=int((time.perf_counter() - lifecycle.stream_started) * 1000),
    )


def emit_stream_turn_exception_trace(
    *,
    lifecycle: StreamTurnLifecycle,
    emitted_event_count: int,
    error: Exception,
    emit_trace: Any,
) -> None:
    emit_trace(
        "conversation.stream_turn.exception",
        status="error",
        execution_id=lifecycle.execution_id,
        turn_id=lifecycle.turn_id,
        error_type=type(error).__name__,
        error_message=str(error),
        emitted_event_count=emitted_event_count,
        duration_ms=int((time.perf_counter() - lifecycle.stream_started) * 1000),
    )


def emit_stream_error_flush_skip_trace(
    *,
    request: ConversationTurnRequest,
    admission: Any,
    emit_trace: Any,
) -> None:
    if admission is None:
        skip_reason = "storage_not_admitted"
        session_id = str(request.world_session_id or request.session_id or "") or None
    else:
        skip_reason = "world_recovery_not_supported"
        session_id = str(admission.storage_id)
    emit_trace(
        "conversation.error_flush.skipped",
        skip_reason=skip_reason,
        session_id=session_id,
        ai_instance_id=str(request.ai_instance_id),
    )


async def terminate_current_request_tracking(
    *,
    status_name: str,
    error: str | None,
    terminate_request_tracking: Any,
    log: Any,
) -> None:
    turn_runtime = get_current_turn_runtime()
    if turn_runtime is None or turn_runtime.request_info is None:
        return
    try:
        await terminate_request_tracking(
            request_info=turn_runtime.request_info,
            status_name=status_name,
            error=error,
        )
    except Exception as tracking_exc:  # pragma: no cover - telemetry cleanup must not mask turn outcome
        log.warning(
            "[ConversationService] Failed to close world request tracking status=%s: %s",
            status_name,
            tracking_exc,
        )


def build_cancel_flush_trace_fields(
    *,
    owner: Any,
    request: ConversationTurnRequest,
    interrupt_mode: str,
    cancel_reason: str,
    cancel_message: Any,
    has_renderable_progress: bool,
    has_durable_progress: bool,
) -> dict[str, Any]:
    stream_handler = owner.stream_handler
    turn_runtime = get_current_turn_runtime()
    admission = turn_runtime.admission if turn_runtime is not None else None
    return {
        "execution_id": (turn_runtime.execution_id if turn_runtime is not None else None)
        or owner._current_execution_id,
        "turn_id": (turn_runtime.turn_id if turn_runtime is not None else None) or owner._current_turn_id,
        "session_id": str((admission.storage_id if admission is not None else None) or owner._target_session_id or "")
        or None,
        "ai_instance_id": str(request.ai_instance_id),
        "interrupt_mode": interrupt_mode,
        "interrupt_reason": cancel_reason,
        "interrupt_message": str(cancel_message) if cancel_message else None,
        "has_renderable_progress": has_renderable_progress,
        "has_durable_progress": has_durable_progress,
        "terminal_event_emitted": owner._has_terminal_event_emitted(),
        "terminal_persisted": bool(getattr(owner, "_terminal_persisted", False)),
        "full_ai_response_len": len(stream_handler.full_ai_response or ""),
        "ui_response_stream_len": len(stream_handler.ui_response_stream or ""),
        "cognitive_segments_count": len(stream_handler.last_cognitive_segments or []),
    }


async def append_cancelled_stream_continuity_checkpoint(
    *,
    owner: Any,
    request: ConversationTurnRequest,
    cancel_reason: str,
    interrupt_mode: str,
    trace_fields: dict[str, Any],
) -> dict[str, object] | None:
    turn_runtime = get_current_turn_runtime()
    admission = turn_runtime.admission if turn_runtime is not None else None
    execution_id = (turn_runtime.execution_id if turn_runtime is not None else None) or owner._current_execution_id
    turn_id = (turn_runtime.turn_id if turn_runtime is not None else None) or owner._current_turn_id
    session_id = (admission.storage_id if admission is not None else None) or owner._target_session_id
    checkpoint_kind = (
        "restart_precommit"
        if is_backend_restart_reason(cancel_reason)
        else "shutdown_precommit"
    )
    if not str(execution_id or "").strip():
        emit_execution_trace(
            "conversation.cancel_flush.runtime_continuity_skipped",
            skip_reason="missing_execution_id",
            checkpoint_kind=checkpoint_kind,
            **trace_fields,
        )
        return None
    managed_restart_binding = (
        getattr(owner, "_current_managed_restart_request", None)
        if checkpoint_kind == "restart_precommit"
        else None
    )
    receipt = await append_runtime_continuity_checkpoint(
        execution_id=execution_id,
        kind=checkpoint_kind,
        session_id=session_id,
        ai_instance_id=request.ai_instance_id,
        user_id=owner._user_uuid,
        turn_id=turn_id,
        message_id=owner._current_assistant_message_id,
        reason=cancel_reason,
        interrupt_mode=interrupt_mode,
        managed_restart=(
            managed_restart_binding
            if isinstance(managed_restart_binding, dict)
            else None
        ),
    )
    emit_execution_trace(
        "conversation.cancel_flush.runtime_continuity_checkpoint",
        checkpoint_kind=checkpoint_kind,
        checkpoint_event_id=receipt["durable_checkpoint_event"].get("journal_id"),
        **trace_fields,
    )
    return receipt


def finish_stream_turn_lifecycle(
    *,
    owner: Any,
    lifecycle: StreamTurnLifecycle,
    trace_token: Any,
    terminal_status: str,
    emitted_event_count: int,
    terminal_event_emitted: bool,
    log,
) -> None:
    emit_execution_trace(
        "conversation.stream_turn.finished",
        status=terminal_status,
        execution_id=lifecycle.execution_id,
        turn_id=lifecycle.turn_id,
        emitted_event_count=emitted_event_count,
        duration_ms=int((time.perf_counter() - lifecycle.stream_started) * 1000),
        terminal_event_emitted=terminal_event_emitted,
    )
    unregister_active_conversation_stream(lifecycle.active_stream_id)
    owner._current_execution_id = None
    owner._current_turn_id = None

    owner._assistant_boundary_id = None
    owner._current_cancel_reason = None
    owner._current_cancel_message = None
    # Keep the flush-attempt marker for the runner; the next turn resets it.
    reset_event_trace_context(trace_token)
    cleanup_request_context(log=log)
