from __future__ import annotations

import asyncio as _asyncio
import logging
from uuid import uuid4

from fastapi import BackgroundTasks

from kait_os_main.core.common.events import reset_event_trace_context, set_event_trace_context
from kait_os_main.core.common.factories import HandlerFactory
from kait_os_main.core.common.interrupted_policy import (
    is_backend_lifecycle_reason,
    is_explicit_user_action_cancel_reason,
)
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.core.execution.browser_auth_wait import BrowserAuthParkRequested
from kait_os_main.core.execution.park_wait import ParkWaitRequested
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.flow import (
    begin_turn_runtime,
    bind_turn_runtime,
    get_current_turn_runtime,
    get_matching_turn_storage_admission,
    persist_cancelled_stream_state,
    persist_failsafe_error_interaction,
    reset_turn_runtime,
    resolve_canonical_turn_request,
    terminate_request_tracking,
)
from kait_os_main.services.conversation.interaction.core.interrupted import has_renderable_interrupted_progress
from kait_os_main.services.conversation.interaction.execution.direct_personal_ingress import (
    DirectPersonalConversationIngressMixin,
)
from kait_os_main.services.conversation.interaction.execution.stream_error_flow import (
    ConversationStreamErrorMixin,
)
from kait_os_main.services.conversation.interaction.execution.stream_lifecycle import (
    append_cancelled_stream_continuity_checkpoint,
    build_cancel_flush_trace_fields,
    emit_stream_turn_cancelled_trace,
    emit_stream_turn_exception_trace,
    finish_stream_turn_lifecycle,
    start_stream_turn_lifecycle,
    terminate_current_request_tracking,
)
from kait_os_main.services.conversation.interaction.execution.stream_recovery_persistence import (
    persist_cancelled_stream_recovery,
    persist_errored_stream_recovery,
)
from kait_os_main.services.conversation.interaction.runtime.active_streams import (
    register_active_conversation_stream,
)

logger = logging.getLogger(__name__)


class ConversationStreamMixin(
    DirectPersonalConversationIngressMixin,
    ConversationStreamErrorMixin,
):
    """Coordinate admitted conversation turns and their streamed terminal outcomes."""

    def _has_terminal_event_emitted(self) -> bool:
        terminal_event_name = getattr(self.stream_handler, "last_terminal_event_name", None)
        return terminal_event_name in {"pipeline_end", "pipeline_interrupted"}

    @staticmethod
    def _resolve_execution_id(request: ConversationTurnRequest, explicit_execution_id: str | None = None) -> str | None:
        for candidate in (
            explicit_execution_id,
            getattr(request, "execution_id", None),
            (request.metadata or {}).get("execution_id") if isinstance(request.metadata, dict) else None,
        ):
            if candidate is None:
                continue
            normalized = str(candidate).strip()
            if normalized:
                return normalized
        return None

    async def stream_turn(
        self,
        request: ConversationTurnRequest,
        background_tasks: BackgroundTasks,
        interrupt_mode: str = "cancel",
        execution_id: str | None = None,
    ):
        resolved_turn_id = self._resolve_turn_id(request)
        resolved_execution_id = self._resolve_execution_id(request, execution_id)
        ingress = await self._prepare_direct_personal_ingress_entry(
            request=request,
            resolved_execution_id=resolved_execution_id,
        )
        request = ingress.request
        resolved_execution_id = ingress.execution_id
        if ingress.kind == "outer_admission":
            async for event in self._stream_direct_personal_outer_execution(
                request=request,
                interrupt_mode=interrupt_mode,
                turn_id=resolved_turn_id,
            ):
                yield event
            return

        trace_token, lifecycle, previous_turn_runtime_state = self._initialize_stream_turn_lifecycle(
            request=request,
            interrupt_mode=interrupt_mode,
            resolved_execution_id=resolved_execution_id,
            resolved_turn_id=resolved_turn_id,
        )
        emitted_event_count = 0
        terminal_status = "completed"
        try:
            event_iterator = self._run_stream_turn(
                request=request,
                background_tasks=background_tasks,
                interrupt_mode=interrupt_mode,
                execution_id=resolved_execution_id,
            ).__aiter__()
            while True:
                advance_trace_token = self._bind_stream_turn_trace_context(
                    execution_id=resolved_execution_id,
                    turn_id=resolved_turn_id,
                )
                try:
                    event = await event_iterator.__anext__()
                except StopAsyncIteration:
                    break
                else:
                    emitted_event_count += 1
                    yield event
                finally:
                    reset_event_trace_context(advance_trace_token)
        except (BrowserAuthParkRequested, ParkWaitRequested):
            # L2 still owns committing the park; do not flush or project a terminal turn.
            terminal_status = "parking_requested"
            raise
        except _asyncio.CancelledError:
            terminal_status = "cancelled"
            emit_stream_turn_cancelled_trace(
                lifecycle=lifecycle,
                emitted_event_count=emitted_event_count,
                emit_trace=emit_execution_trace,
            )
            preservation_receipt = await self._flush_cancelled_stream_state(
                request=request,
                interrupt_mode=interrupt_mode,
            )
            if isinstance(preservation_receipt, dict):
                lifecycle.turn_runtime.preservation_receipt = preservation_receipt
                self.record_preservation_receipt(
                    execution_id=resolved_execution_id,
                    turn_id=resolved_turn_id,
                    receipt=preservation_receipt,
                )
            raise
        except Exception as e:
            terminal_status = "error"
            emit_stream_turn_exception_trace(
                lifecycle=lifecycle,
                emitted_event_count=emitted_event_count,
                error=e,
                emit_trace=emit_execution_trace,
            )
            async for event in self._emit_stream_error_events(request=request, error=e):
                emitted_event_count += 1
                yield event
        finally:
            try:
                finish_stream_turn_lifecycle(
                    owner=self,
                    lifecycle=lifecycle,
                    trace_token=trace_token,
                    terminal_status=terminal_status,
                    emitted_event_count=emitted_event_count,
                    terminal_event_emitted=self._has_terminal_event_emitted(),
                    log=logger,
                )
            finally:
                self._current_turn_runtime_state = previous_turn_runtime_state
                reset_turn_runtime(lifecycle.turn_runtime_token)

    def _bind_stream_turn_trace_context(
        self,
        *,
        execution_id: str | None,
        turn_id: str,
    ):
        """Rebind owner-retained identity in each async-generator driver task."""

        return set_event_trace_context(
            execution_id=execution_id,
            turn_id=turn_id,
            assistant_boundary_id=getattr(self, "_assistant_boundary_id", None),
        )

    def _initialize_stream_turn_lifecycle(
        self,
        *,
        request: ConversationTurnRequest,
        interrupt_mode: str,
        resolved_execution_id: str | None,
        resolved_turn_id: str,
    ):
        self._current_execution_id = resolved_execution_id
        self._current_turn_id = resolved_turn_id
        if getattr(self, "_assistant_boundary_id", None) is None:
            rotate_assistant_boundary = getattr(self, "_rotate_assistant_boundary_id", None)
            if callable(rotate_assistant_boundary):
                rotate_assistant_boundary()
        assistant_boundary_id = getattr(self, "_assistant_boundary_id", None)
        trace_token = set_event_trace_context(
            execution_id=resolved_execution_id,
            turn_id=resolved_turn_id,
            assistant_boundary_id=assistant_boundary_id,
        )
        self._cancel_flush_attempted = False
        turn_runtime, turn_runtime_token = begin_turn_runtime(
            request=request,
            user_id=self._user_uuid,
            execution_id=resolved_execution_id,
            turn_id=resolved_turn_id,
        )
        previous_turn_runtime_state = getattr(self, "_current_turn_runtime_state", None)
        self._current_turn_runtime_state = turn_runtime
        active_stream_id = register_active_conversation_stream(
            owner=self,
            request=request,
            interrupt_mode=interrupt_mode,
            execution_id=resolved_execution_id,
            turn_id=resolved_turn_id,
            task=_asyncio.current_task(),
            turn_runtime=turn_runtime,
        )
        lifecycle = start_stream_turn_lifecycle(
            request=request,
            interrupt_mode=interrupt_mode,
            execution_id=resolved_execution_id,
            turn_id=resolved_turn_id,
            turn_runtime=turn_runtime,
            turn_runtime_token=turn_runtime_token,
            active_stream_id=active_stream_id,
            emit_trace=emit_execution_trace,
        )
        return trace_token, lifecycle, previous_turn_runtime_state

    @staticmethod
    def _resolve_turn_id(request: ConversationTurnRequest) -> str:
        metadata = request.metadata if isinstance(request.metadata, dict) else {}
        candidate = metadata.get("turn_id")
        if candidate is None:
            return str(uuid4())
        normalized = str(candidate).strip()
        return normalized or str(uuid4())

    async def _run_stream_turn(
        self,
        *,
        request: ConversationTurnRequest,
        background_tasks: BackgroundTasks,
        interrupt_mode: str,
        execution_id: str | None,
    ):
        self._target_session_id = request.world_session_id or request.session_id
        async with HandlerFactory.create_attachment_handler(user_id=self._user_id) as attachment_handler:
            async for event in self._process_turn(
                request=request,
                background_tasks=background_tasks,
                attachment_handler=attachment_handler,
                interrupt_mode=interrupt_mode,
                execution_id=execution_id,
            ):
                yield event

    def _resolve_rebindable_turn_runtime_state(self, request: ConversationTurnRequest):
        """Owner-retained turn runtime for flushes running outside the admitting context.

        Cancel/error flushes may execute in a task whose context never saw
        ``begin_turn_runtime`` (per-``__anext__`` driver tasks, runner fallback).
        Only the state proven to belong to this exact request object may be
        re-bound; anything else must keep failing closed.
        """
        ambient = get_current_turn_runtime()
        if ambient is not None and ambient.source_request_identity == id(request):
            return None
        retained = getattr(self, "_current_turn_runtime_state", None)
        if retained is not None and retained.source_request_identity == id(request):
            return retained
        return None

    async def _flush_cancelled_stream_state(
        self,
        *,
        request: ConversationTurnRequest,
        interrupt_mode: str,
    ) -> dict[str, object] | None:
        rebindable_state = self._resolve_rebindable_turn_runtime_state(request)
        if rebindable_state is not None:
            with bind_turn_runtime(rebindable_state):
                return await self._flush_cancelled_stream_state(
                    request=request,
                    interrupt_mode=interrupt_mode,
                )
        self._cancel_flush_attempted = True
        turn_runtime = get_current_turn_runtime()
        if turn_runtime is not None:
            turn_runtime.cancel_flush_attempted = True
        admission = get_matching_turn_storage_admission(request=request, user_id=self._user_uuid)
        if admission is None:
            emit_execution_trace(
                "conversation.cancel_flush.skipped",
                skip_reason="storage_not_admitted",
                session_id=str(request.world_session_id or request.session_id or "") or None,
                ai_instance_id=str(request.ai_instance_id),
            )
            return None

        canonical_request = resolve_canonical_turn_request(request)
        await self._terminate_current_request_tracking(status_name="CANCELLED")
        self._target_session_id = admission.storage_id
        cancel_reason = str(getattr(self, "_current_cancel_reason", None) or "system_cancelled")
        cancel_message = getattr(self, "_current_cancel_message", None)
        has_renderable_progress = has_renderable_interrupted_progress(
            final_response=self.stream_handler.full_ai_response,
            ui_response_stream=self.stream_handler.ui_response_stream,
            response_metadata=self.stream_handler.metadata if isinstance(self.stream_handler.metadata, dict) else None,
            cognitive_segments=self.stream_handler.last_cognitive_segments,
        )
        has_durable_progress = getattr(self, "_current_assistant_message_id", None) is not None
        trace_fields = build_cancel_flush_trace_fields(
            owner=self, request=canonical_request, interrupt_mode=interrupt_mode,
            cancel_reason=cancel_reason, cancel_message=cancel_message,
            has_renderable_progress=has_renderable_progress, has_durable_progress=has_durable_progress,
        )
        emit_execution_trace("conversation.cancel_flush.evaluated", **trace_fields)
        if admission.storage_kind == "world":
            emit_execution_trace(
                "conversation.cancel_flush.world_history_skipped",
                skip_reason="world_history_recovery_not_supported",
                **trace_fields,
            )
            return await append_cancelled_stream_continuity_checkpoint(
                owner=self,
                request=canonical_request,
                cancel_reason=cancel_reason,
                interrupt_mode=interrupt_mode,
                trace_fields=trace_fields,
            )
        return await self._flush_personal_cancelled_stream_state(
            request=canonical_request,
            interrupt_mode=interrupt_mode,
            cancel_reason=cancel_reason,
            trace_fields=trace_fields,
            has_renderable_progress=has_renderable_progress,
            has_durable_progress=has_durable_progress,
        )

    async def _flush_personal_cancelled_stream_state(
        self,
        *,
        request: ConversationTurnRequest,
        interrupt_mode: str,
        cancel_reason: str,
        trace_fields: dict[str, object],
        has_renderable_progress: bool,
        has_durable_progress: bool,
    ) -> dict[str, object] | None:
        if self._has_terminal_event_emitted() and not bool(getattr(self, "_terminal_persisted", False)):
            logger.info(
                "[ConversationService] Terminal event emitted without durable "
                "persistence; cancel-flush continues"
            )
        elif self._has_terminal_event_emitted():
            logger.info("[ConversationService] Skip cancel-flush because terminal event already emitted")
            emit_execution_trace(
                "conversation.cancel_flush.skipped",
                skip_reason="terminal_event_emitted",
                **trace_fields,
            )
            return None
        if bool(getattr(self, "_terminal_persisted", False)):
            logger.info("[ConversationService] Skip cancel-flush because terminal persistence already completed")
            emit_execution_trace("conversation.cancel_flush.skipped", skip_reason="terminal_persisted", **trace_fields)
            return None
        if not has_renderable_progress and not has_durable_progress:
            # A managed restart checkpoint is a transition-barrier receipt, not
            # merely a partial-response snapshot.  Even a turn interrupted
            # before its first renderable token must durably bind the committed
            # restart request so the runner can ACK the exact operation.
            if is_explicit_user_action_cancel_reason(
                cancel_reason
            ) or is_backend_lifecycle_reason(cancel_reason):
                receipt = await append_cancelled_stream_continuity_checkpoint(
                    owner=self,
                    request=request,
                    cancel_reason=cancel_reason,
                    interrupt_mode=interrupt_mode,
                    trace_fields=trace_fields,
                )
                if receipt is not None:
                    return {**receipt, "stop_preservation": "no_progress_to_save"}
                return None
            logger.info("[ConversationService] Skip cancel-flush because no renderable interrupted progress exists")
            emit_execution_trace("conversation.cancel_flush.skipped", skip_reason="no_progress", **trace_fields)
            return None
        if not self._target_session_id:
            emit_execution_trace(
                "conversation.cancel_flush.skipped",
                skip_reason="missing_target_session",
                **trace_fields,
            )
            return None
        return await persist_cancelled_stream_recovery(
            owner=self,
            request=request,
            cancel_reason=cancel_reason,
            interrupt_mode=interrupt_mode,
            trace_fields=trace_fields,
            user_uuid=self._user_uuid,
            execution_id=self._current_execution_id,
            turn_id=self._current_turn_id,
            journal_source="conversation_stream_cancel_flush",
            persist_stream_state=persist_cancelled_stream_state,
            append_continuity_checkpoint=append_cancelled_stream_continuity_checkpoint,
        )

    async def _terminate_current_request_tracking(
        self,
        *,
        status_name: str,
        error: str | None = None,
    ) -> None:
        await terminate_current_request_tracking(
            status_name=status_name,
            error=error,
            terminate_request_tracking=terminate_request_tracking,
            log=logger,
        )

    async def _persist_cancelled_stream_state(self, **kwargs):
        return await persist_cancelled_stream_state(**kwargs)

    async def _persist_errored_stream_recovery(self, **kwargs):
        return await persist_errored_stream_recovery(**kwargs)

    async def _persist_failsafe_error_interaction(self, **kwargs) -> None:
        await persist_failsafe_error_interaction(**kwargs)
