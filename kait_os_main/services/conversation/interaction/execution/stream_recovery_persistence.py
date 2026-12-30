from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.schemas.conversation import ConversationTurnRequest

logger = logging.getLogger(__name__)

PersistStreamState = Callable[..., Awaitable[Any]]
AppendContinuityCheckpoint = Callable[..., Awaitable[dict[str, object] | None]]


async def _rollback_live_db(owner: Any, *, phase: str) -> None:
    if owner.db is None:
        return
    try:
        await owner.db.rollback()
    except Exception as rollback_exc:
        logger.debug(
            "[ConversationService] rollback %s skipped: %s",
            phase,
            rollback_exc,
        )


async def persist_cancelled_stream_recovery(
    *,
    owner: Any,
    request: ConversationTurnRequest,
    cancel_reason: str,
    interrupt_mode: str,
    trace_fields: dict[str, Any],
    user_uuid: Any,
    execution_id: str | None,
    turn_id: str | None,
    journal_source: str,
    persist_stream_state: PersistStreamState,
    append_continuity_checkpoint: AppendContinuityCheckpoint,
) -> dict[str, object] | None:
    try:
        await _rollback_live_db(owner, phase="before cancel-flush")
        task = asyncio.current_task()
        if task is not None and hasattr(task, "uncancel"):
            task.uncancel()
        # The projection and the continuity checkpoint are separate obligations. A turn
        # interrupted mid-tool has unresolved tool calls by definition, so the canonical
        # coverage gate rejects its transcript; that rejection used to abort this whole
        # function, which meant the restart_precommit checkpoint was never written. The
        # managed-restart coordinator then found no checkpoint and refused to dispatch,
        # leaving the turn dead and the process unrestarted (2026-12-02). The checkpoint
        # only claims "a live boundary existed here", so it must be recorded even when
        # the message projection is refused.
        saved_id = None
        projection_error: Exception | None = None
        try:
            saved_id = await asyncio.shield(
                persist_stream_state(
                    session_id=owner._target_session_id,
                    user_uuid=user_uuid,
                    ai_instance_id=request.ai_instance_id,
                    message_id=owner._current_assistant_message_id,
                    full_ai_response=owner.stream_handler.full_ai_response,
                    ui_response_stream=owner.stream_handler.ui_response_stream,
                    last_cognitive_segments=owner.stream_handler.last_cognitive_segments,
                    cognitive_segments_log=owner.stream_handler.cognitive_segments_log,
                    response_metadata=(
                        owner.stream_handler.metadata
                        if isinstance(owner.stream_handler.metadata, dict)
                        else None
                    ),
                    reason=cancel_reason,
                    execution_id=execution_id,
                    turn_id=turn_id,
                    journal_source=journal_source,
                    is_personal_session=True,
                )
            )
        except Exception as exc:
            projection_error = exc
            await _rollback_live_db(owner, phase="after cancel-flush projection failure")
            logger.error(
                "[ConversationService] Stop projection refused; continuing to the continuity "
                "checkpoint execution=%s turn=%s reason=%s error_type=%s",
                execution_id, turn_id, cancel_reason, type(exc).__name__,
            )
            emit_execution_trace(
                "conversation.cancel_flush.projection_refused",
                status="error",
                error_type=type(exc).__name__,
                error_message=str(exc),
                **trace_fields,
            )
        if saved_id:
            owner._current_assistant_message_id = saved_id
            emit_execution_trace("conversation.cancel_flush.persisted", message_id=str(saved_id), **trace_fields)
        elif projection_error is None:
            logger.info("ℹ️ Cancelled stream had no persistable assistant content; skip final flush")
            emit_execution_trace("conversation.cancel_flush.no_persistable_content", **trace_fields)

        receipt = await append_continuity_checkpoint(
            owner=owner,
            request=request,
            cancel_reason=cancel_reason,
            interrupt_mode=interrupt_mode,
            trace_fields=trace_fields,
        )
        if saved_id and receipt is not None:
            return {**receipt, "stop_preservation": "progress_saved"}
        return receipt
    except Exception as exc:
        await _rollback_live_db(owner, phase="after cancel-flush failure")
        logger.error(
            "[ConversationService] Stop preservation failed execution=%s turn=%s reason=%s",
            execution_id, turn_id, cancel_reason, exc_info=True,
        )
        emit_execution_trace(
            "conversation.cancel_flush.exception",
            status="error",
            error_type=type(exc).__name__,
            error_message=str(exc),
            **trace_fields,
        )
        return None


async def persist_errored_stream_recovery(
    *,
    owner: Any,
    request: ConversationTurnRequest,
    interrupt_reason: str,
    trace_fields: dict[str, Any],
    user_uuid: Any,
    execution_id: str | None,
    turn_id: str | None,
    journal_source: str,
    persist_stream_state: PersistStreamState,
) -> bool:
    try:
        await _rollback_live_db(owner, phase="before error-flush")
        saved_id = await persist_stream_state(
            session_id=owner._target_session_id,
            user_uuid=user_uuid,
            ai_instance_id=request.ai_instance_id,
            message_id=owner._current_assistant_message_id,
            full_ai_response=owner.stream_handler.full_ai_response,
            ui_response_stream=owner.stream_handler.ui_response_stream,
            last_cognitive_segments=owner.stream_handler.last_cognitive_segments,
            cognitive_segments_log=owner.stream_handler.cognitive_segments_log,
            response_metadata=(
                owner.stream_handler.metadata
                if isinstance(owner.stream_handler.metadata, dict)
                else None
            ),
            reason=interrupt_reason,
            execution_id=execution_id,
            turn_id=turn_id,
            journal_source=journal_source,
            is_personal_session=True,
        )
        if not saved_id:
            logger.info("ℹ️ Error stream had no persistable assistant content; skip interrupted upsert")
            emit_execution_trace("conversation.error_flush.no_persistable_content", **trace_fields)
            return False

        owner._current_assistant_message_id = saved_id
        logger.info(
            "✅ Error flush completed for assistant message %s (reason=%s)",
            saved_id,
            interrupt_reason,
        )
        emit_execution_trace("conversation.error_flush.persisted", message_id=str(saved_id), **trace_fields)
        return True
    except Exception as exc:
        await _rollback_live_db(owner, phase="after error-flush failure")
        logger.warning("Failed to final-flush assistant message on error: %s", exc)
        emit_execution_trace(
            "conversation.error_flush.exception",
            status="error",
            error_type=type(exc).__name__,
            error_message=str(exc),
            **trace_fields,
        )
        return False
