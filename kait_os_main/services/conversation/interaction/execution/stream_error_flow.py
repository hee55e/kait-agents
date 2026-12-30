from __future__ import annotations

import asyncio as _asyncio
import logging

from kait_os_main.core.common.error_payload import normalize_raw_error_snapshot
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.flow import (
    bind_turn_runtime,
    build_error_event_payload,
    build_user_facing_error_message,
    get_current_turn_runtime,
    get_matching_turn_storage_admission,
    is_token_error_message,
    resolve_canonical_turn_request,
)
from kait_os_main.services.conversation.interaction.core.interrupted import (
    derive_interrupted_reason_from_exception,
    has_renderable_interrupted_progress,
)
from kait_os_main.services.conversation.interaction.execution.stream_error_metadata import (
    build_persisted_interrupted_error_event,
)
from kait_os_main.services.conversation.interaction.execution.stream_lifecycle import (
    emit_stream_error_flush_skip_trace,
)
from kait_os_main.utils.sse_helper import sse

logger = logging.getLogger(__name__)


class ConversationStreamErrorMixin:
    @staticmethod
    def _derive_stream_error_reason(error: Exception) -> str:
        if isinstance(error, (TimeoutError, _asyncio.TimeoutError)):
            return "timeout"
        return derive_interrupted_reason_from_exception(error, fallback="error")

    async def _flush_errored_stream_state(
        self,
        *,
        request: ConversationTurnRequest,
        interrupt_reason: str,
    ) -> bool:
        rebindable_state = self._resolve_rebindable_turn_runtime_state(request)
        if rebindable_state is not None:
            with bind_turn_runtime(rebindable_state):
                return await self._flush_errored_stream_state(
                    request=request,
                    interrupt_reason=interrupt_reason,
                )
        admission = get_matching_turn_storage_admission(
            request=request,
            user_id=self._user_uuid,
        )
        if admission is None:
            emit_execution_trace(
                "conversation.error_flush.skipped",
                skip_reason="storage_not_admitted",
                session_id=str(request.world_session_id or request.session_id or "") or None,
                ai_instance_id=str(request.ai_instance_id),
            )
            return False

        canonical_request = resolve_canonical_turn_request(request)
        if admission.storage_kind == "world":
            emit_execution_trace(
                "conversation.error_flush.skipped",
                skip_reason="world_recovery_not_supported",
                session_id=str(admission.storage_id),
                ai_instance_id=str(request.ai_instance_id),
            )
            return False
        self._target_session_id = admission.storage_id
        stream_handler = self.stream_handler
        has_renderable_progress = has_renderable_interrupted_progress(
            final_response=stream_handler.full_ai_response,
            ui_response_stream=stream_handler.ui_response_stream,
            response_metadata=(
                stream_handler.metadata
                if isinstance(stream_handler.metadata, dict)
                else None
            ),
            cognitive_segments=stream_handler.last_cognitive_segments,
        )
        has_durable_progress = getattr(self, "_current_assistant_message_id", None) is not None
        trace_fields = self._build_error_flush_trace_fields(
            request=request,
            interrupt_reason=interrupt_reason,
            has_renderable_progress=has_renderable_progress,
            has_durable_progress=has_durable_progress,
        )
        emit_execution_trace("conversation.error_flush.evaluated", **trace_fields)
        if self._has_terminal_event_emitted() and not trace_fields["terminal_persisted"]:
            logger.info(
                "[ConversationService] Terminal event emitted without durable persistence; error-flush continues"
            )
        elif self._has_terminal_event_emitted():
            return self._skip_error_flush(
                trace_fields,
                reason="terminal_event_emitted",
                message="Skip error-flush because terminal event already emitted",
            )
        if trace_fields["terminal_persisted"]:
            return self._skip_error_flush(
                trace_fields,
                reason="terminal_persisted",
                message="Skip error-flush because terminal persistence already completed",
            )
        if not has_renderable_progress and not has_durable_progress:
            return self._skip_error_flush(
                trace_fields,
                reason="no_progress",
                message="Skip error-flush because no renderable interrupted progress exists",
            )
        if not self._target_session_id:
            emit_execution_trace(
                "conversation.error_flush.skipped",
                skip_reason="missing_target_session",
                **trace_fields,
            )
            return False

        return await self._persist_errored_stream_recovery(
            owner=self,
            request=canonical_request,
            interrupt_reason=interrupt_reason,
            trace_fields=trace_fields,
            user_uuid=self._user_uuid,
            execution_id=self._current_execution_id,
            turn_id=self._current_turn_id,
            journal_source="conversation_stream_error_flush",
            persist_stream_state=self._persist_cancelled_stream_state,
        )

    @staticmethod
    def _skip_error_flush(
        trace_fields: dict[str, object],
        *,
        reason: str,
        message: str,
    ) -> bool:
        logger.info("[ConversationService] %s", message)
        emit_execution_trace(
            "conversation.error_flush.skipped",
            skip_reason=reason,
            **trace_fields,
        )
        return False

    def _build_error_flush_trace_fields(
        self,
        *,
        request: ConversationTurnRequest,
        interrupt_reason: str,
        has_renderable_progress: bool,
        has_durable_progress: bool,
    ) -> dict[str, object]:
        stream_handler = self.stream_handler
        return {
            "execution_id": self._current_execution_id,
            "turn_id": self._current_turn_id,
            "session_id": str(self._target_session_id or "") or None,
            "ai_instance_id": str(request.ai_instance_id),
            "interrupt_reason": interrupt_reason,
            "has_renderable_progress": has_renderable_progress,
            "has_durable_progress": has_durable_progress,
            "terminal_event_emitted": self._has_terminal_event_emitted(),
            "terminal_persisted": bool(getattr(self, "_terminal_persisted", False)),
            "full_ai_response_len": len(stream_handler.full_ai_response or ""),
            "ui_response_stream_len": len(stream_handler.ui_response_stream or ""),
            "cognitive_segments_count": len(stream_handler.last_cognitive_segments or []),
        }

    async def _emit_stream_error_events(
        self,
        *,
        request: ConversationTurnRequest,
        error: Exception,
    ):
        logger.error("Error in conversation turn: %s", error, exc_info=True)
        interrupted_reason = self._derive_stream_error_reason(error)
        error_message = str(error)
        error_type = type(error).__name__
        provider_raw_error = normalize_raw_error_snapshot(error)
        admission = get_matching_turn_storage_admission(
            request=request,
            user_id=self._user_uuid,
        )
        turn_runtime = get_current_turn_runtime()
        long_input_admission_failed = bool(
            turn_runtime is not None and turn_runtime.long_input_admission_failed
        )
        canonical_request = resolve_canonical_turn_request(request)
        if admission is not None:
            await self._terminate_current_request_tracking(
                status_name="FAILED",
                error=error_message,
            )

        partial_persisted = False
        if long_input_admission_failed:
            emit_execution_trace(
                "conversation.error_flush.skipped",
                skip_reason="long_input_admission_failed",
                session_id=str(request.world_session_id or request.session_id or "") or None,
                ai_instance_id=str(request.ai_instance_id),
            )
        elif admission is not None and admission.storage_kind == "personal":
            partial_persisted = await self._flush_errored_stream_state(
                request=request,
                interrupt_reason=interrupted_reason,
            )
        else:
            emit_stream_error_flush_skip_trace(
                request=request,
                admission=admission,
                emit_trace=emit_execution_trace,
            )
        if partial_persisted:
            yield self._build_persisted_interrupted_error_event(
                interrupted_reason=interrupted_reason,
                error_message=error_message,
                error_type=error_type,
                provider_raw_error=provider_raw_error,
            )
            return

        is_token_error = is_token_error_message(error_message)
        user_message = build_user_facing_error_message(
            error_message=error_message,
            is_token_error=is_token_error,
        )
        yield sse.create_event(
            "error",
            build_error_event_payload(
                user_message=user_message,
                error_message=error_message,
                error_type=error_type,
                is_token_error=is_token_error,
                provider_raw_error=provider_raw_error,
            ),
        )
        await self._persist_error_failsafe_if_admitted(
            admission=admission,
            canonical_request=canonical_request,
            turn_runtime=turn_runtime,
            long_input_admission_failed=long_input_admission_failed,
            user_message=user_message,
            error_message=error_message,
        )

    async def _persist_error_failsafe_if_admitted(
        self,
        *,
        admission,
        canonical_request: ConversationTurnRequest,
        turn_runtime,
        long_input_admission_failed: bool,
        user_message: str,
        error_message: str,
    ) -> None:
        if (
            admission is None
            or admission.storage_kind != "personal"
            or long_input_admission_failed
        ):
            return
        pending_user_message = getattr(self, "_pending_user_message", None)
        existing_user_message_id = None
        if (
            turn_runtime is not None
            and turn_runtime.canonical_request is canonical_request
            and isinstance(pending_user_message, dict)
            and pending_user_message.get("session_id") == admission.storage_id
        ):
            existing_user_message_id = pending_user_message.get("message_id")
        try:
            await self._persist_failsafe_error_interaction(
                target_session_id=admission.storage_id,
                request=canonical_request,
                user_uuid=self._user_uuid,
                user_message=user_message,
                error_message=error_message,
                existing_user_message_id=existing_user_message_id,
            )
        except Exception as save_error:
            logger.error("[FailSafe] Failed to save error state: %s", save_error)

    def _build_persisted_interrupted_error_event(
        self,
        *,
        interrupted_reason: str,
        error_message: str,
        error_type: str,
        provider_raw_error: dict[str, object],
    ):
        return build_persisted_interrupted_error_event(
            stream_handler=self.stream_handler,
            interrupted_reason=interrupted_reason,
            error_message=error_message,
            error_type=error_type,
            provider_raw_error=provider_raw_error,
        )


__all__ = ["ConversationStreamErrorMixin"]
