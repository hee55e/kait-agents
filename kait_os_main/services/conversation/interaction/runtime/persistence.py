from __future__ import annotations

import copy  # noqa: F401  # compatibility: tests monkeypatch persistence.copy.deepcopy
import logging
import time
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.core.common.content import UniversalContent
from kait_os_main.core.common.content import has_visible_content as _has_visible_content
from kait_os_main.core.common.metadata_persistence import strip_parsed_attachment_metadata
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.db_models.execution_state import ExecutionStatus
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.flow import (
    build_interrupted_fallback_terminal,
    build_pipeline_end_state,
    complete_request_tracking,
)
from kait_os_main.services.conversation.flow import (
    resolve_ai_instance_name_for_persistence as _resolve_ai_instance_name_for_persistence_impl,
)
from kait_os_main.services.conversation.flow import (
    trigger_ai_response as _trigger_ai_response_impl,
)
from kait_os_main.services.conversation.sessions.personal import (
    handle_personal_session_response as _handle_personal_session_response_impl,
)
from kait_os_main.services.conversation.sessions.personal import (
    persist_personal_terminal_processors as _persist_personal_terminal_processors_impl,
)

from .persistence_pipeline_end import handle_pipeline_end as _handle_pipeline_end_impl
from .persistence_session_ops import ConversationPersistenceSessionOpsMixin
from .persistence_stream_progress import (
    persist_personal_session_failsafe as _persist_personal_session_failsafe_impl,
)
from .persistence_stream_progress import (
    persist_personal_interrupted_canonical_boundary as _persist_personal_interrupted_canonical_boundary_impl,
)

logger = logging.getLogger(__name__)

class ConversationPersistenceMixin(ConversationPersistenceSessionOpsMixin):
    def _rotate_assistant_boundary_id(self) -> UUID:
        """Issue the canonical identity for one assistant output generation."""

        boundary_id = uuid4()
        self._assistant_boundary_id = boundary_id
        return boundary_id

    def _ensure_assistant_boundary_id(self) -> UUID:
        boundary_id = getattr(self, "_assistant_boundary_id", None)
        if isinstance(boundary_id, UUID):
            return boundary_id
        return self._rotate_assistant_boundary_id()

    def _apply_personal_input_consumed_boundary(
        self,
        *,
        journal_seq: Any = None,
        journal_execution_id: Any = None,
    ) -> None:
        """Observe committed steering order and clear only the durable assistant anchor.

        ``StreamHandler.process_event(input_consumed)`` already resets the live
        accumulator in upstream event order. Re-resetting it in the downstream
        consumer could erase prefetched post-steering tokens, so this boundary
        owns only chat-row identity and checkpoint counters. ``journal_seq`` is
        the durable input boundary cursor sealed into later checkpoints.
        """
        try:
            normalized_journal_seq = max(0, int(journal_seq or 0))
        except (TypeError, ValueError):
            normalized_journal_seq = 0
        normalized_boundary_execution_id = str(journal_execution_id or "").strip()
        current_execution_id = str(getattr(self, "_current_execution_id", None) or "").strip()
        if (
            normalized_journal_seq
            and normalized_boundary_execution_id
            and normalized_boundary_execution_id == current_execution_id
        ):
            previous_execution_id = str(
                getattr(self, "_observed_input_boundary_execution_id", None) or ""
            ).strip()
            previous_seq = int(getattr(self, "_observed_input_boundary_seq", 0) or 0)
            if not previous_execution_id or previous_execution_id == current_execution_id:
                self._observed_input_boundary_execution_id = current_execution_id
                self._observed_input_boundary_seq = max(previous_seq, normalized_journal_seq)
        self._current_assistant_message_id = None
        self._rotate_assistant_boundary_id()
        self._assistant_durable_boundary_reset_applied = True

    def _reset_personal_stream_progress_boundary(self) -> None:
        self._current_assistant_message_id = None
        self._rotate_assistant_boundary_id()
        self._assistant_durable_boundary_reset_applied = True
        stream_handler = getattr(self, "stream_handler", None)
        reset_boundary = getattr(stream_handler, "start_new_assistant_boundary", None)
        if callable(reset_boundary):
            reset_boundary()
            return
        if stream_handler is not None:
            for attr, value in (
                ("ui_response_stream", ""),
                ("full_ai_response", ""),
                ("metadata", {}),
                ("collected_attachments", []),
                ("last_cognitive_segments", None),
                ("cognitive_segments_log", []),
                ("has_stream_tokens", False),
                ("has_primary_stream_tokens", False),
                ("parallel_streams", {}),
                ("primary_stream_node", None),
            ):
                if hasattr(stream_handler, attr):
                    setattr(stream_handler, attr, value)

    async def _split_personal_stream_progress_boundary(
        self,
        *,
        request: ConversationTurnRequest,
        session_id: UUID,
    ) -> None:
        """Reset local stream state after the compaction producer committed the boundary."""

        del request, session_id
        self._reset_personal_stream_progress_boundary()

    async def _persist_personal_interrupted_canonical_boundary(
        self,
        *,
        request: ConversationTurnRequest,
        session_id: UUID,
        metadata_overrides: dict[str, Any] | None = None,
        fallback_final_response: Any = None,
        fallback_ui_stream: Any = None,
        fallback_cognitive_segments: list[dict[str, Any]] | None = None,
        fallback_metadata: dict[str, Any] | None = None,
        projection_coverage_receipts: list[dict[str, Any]] | None = None,
    ) -> bool:
        return await _persist_personal_interrupted_canonical_boundary_impl(
            self,
            session_id=session_id,
            request=request,
            metadata_overrides=metadata_overrides,
            fallback_final_response=fallback_final_response,
            fallback_ui_stream=fallback_ui_stream,
            fallback_cognitive_segments=fallback_cognitive_segments,
            fallback_metadata=fallback_metadata,
            projection_coverage_receipts=projection_coverage_receipts,
        )

    async def _persist_personal_session_failsafe(
        self,
        *,
        session_id: UUID,
        request: ConversationTurnRequest,
        full_ai_response: UniversalContent,
        response_metadata: dict[str, Any] | None,
        override_cognitive_segments: list[dict[str, Any]] | None,
        processing_time_ms: int,
        interrupt_reason: str | None,
        error: Exception,
    ) -> bool:
        return await _persist_personal_session_failsafe_impl(
            self,
            session_id=session_id,
            request=request,
            full_ai_response=full_ai_response,
            response_metadata=response_metadata,
            override_cognitive_segments=override_cognitive_segments,
            processing_time_ms=processing_time_ms,
            interrupt_reason=interrupt_reason,
            error=error,
            logger=logger,
        )

    def _attach_current_trace_identity(
        self,
        *,
        response_metadata: dict[str, Any] | None,
    ) -> dict[str, Any]:
        metadata_payload = copy.deepcopy(response_metadata) if isinstance(response_metadata, dict) else {}
        normalized_execution_id = str(getattr(self, "_current_execution_id", None) or "").strip()
        normalized_turn_id = str(getattr(self, "_current_turn_id", None) or "").strip()
        if normalized_execution_id:
            metadata_payload.setdefault("execution_id", normalized_execution_id)
        if normalized_turn_id:
            metadata_payload.setdefault("turn_id", normalized_turn_id)
        metadata_payload["assistant_boundary_id"] = str(
            self._ensure_assistant_boundary_id()
        )
        return metadata_payload

    async def _handle_pipeline_end(
        self,
        request,
        ai_instance,
        session_id,
        processed,
        processing_time_ms,
        background_tasks,
        request_info,
    ) -> bool:
        """파이프라인 종료 처리"""
        return await _handle_pipeline_end_impl(
            self,
            request=request,
            ai_instance=ai_instance,
            session_id=session_id,
            processed=processed,
            processing_time_ms=processing_time_ms,
            background_tasks=background_tasks,
            request_info=request_info,
            build_pipeline_end_state=build_pipeline_end_state,
            strip_parsed_attachment_metadata=strip_parsed_attachment_metadata,
            complete_request_tracking=complete_request_tracking,
            get_execution_state=crud_execution_state.get_execution_state,
            suppressed_statuses=(
                ExecutionStatus.INTERRUPTED,
                ExecutionStatus.TIMEOUT,
                ExecutionStatus.FAILED,
            ),
            resolve_ai_instance_name_for_persistence=_resolve_ai_instance_name_for_persistence_impl,
            log=logger,
        )

    async def _handle_personal_session_response(
        self,
        request,
        ai_instance,
        session_id,
        full_ai_response: UniversalContent,
        persistable_processors: list[dict],
        processing_time_ms,
        ai_attachments,
        background_tasks,
        response_metadata: dict[str, Any],
        pipeline_state: dict[str, Any] | None = None,
        override_cognitive_segments: list[dict[str, Any]] | None = None,
        is_interrupted: bool = False,
        interrupt_reason: str | None = None,
        worker_wait_terminal_authority: dict[str, Any] | None = None,
    ) -> bool:
        _ = (ai_attachments, background_tasks)
        personal_started = time.perf_counter()
        response_metadata = self._attach_current_trace_identity(
            response_metadata=response_metadata,
        )
        persisted = await _handle_personal_session_response_impl(
            owner=self,
            request=request,
            ai_instance=ai_instance,
            session_id=session_id,
            full_ai_response=full_ai_response,
            persistable_processors=list(persistable_processors or []),
            processing_time_ms=processing_time_ms,
            response_metadata=response_metadata,
            pipeline_state=pipeline_state,
            override_cognitive_segments=override_cognitive_segments,
            is_interrupted=is_interrupted,
            interrupt_reason=interrupt_reason,
            worker_wait_terminal_authority=worker_wait_terminal_authority,
            build_interrupted_fallback_terminal=build_interrupted_fallback_terminal,
            has_visible_content=_has_visible_content,
            persist_terminal_processors=_persist_personal_terminal_processors_impl,
            log=logger,
        )
        logger.info(
            "[ConversationService] _handle_personal_session_response duration_ms=%d interrupted=%s",
            int((time.perf_counter() - personal_started) * 1000),
            is_interrupted,
        )
        return bool(persisted)

    async def _trigger_ai_response(
        self,
        world_session_id: UUID,
        target_ai_id: UUID,
        caller_ai_id: UUID,
        caller_name: str,
        message: UniversalContent,
        call_depth: int = 0,
    ):
        """
        AI-to-AI 호출 처리
        타겟 AI를 호출하여 응답을 생성하게 함

        Args:
            call_depth: 호출 깊이 (추적용, 사용자가 중단 가능)
        """
        preview_length = await self._get_message_preview_length()
        max_self_invokes = await self._get_max_self_invokes()
        await _trigger_ai_response_impl(
            db=self.db,
            stream_turn=self.stream_turn,
            world_session_id=world_session_id,
            target_ai_id=target_ai_id,
            caller_ai_id=caller_ai_id,
            caller_name=caller_name,
            message=message,
            call_depth=call_depth,
            max_self_invokes=max_self_invokes,
            preview_length=preview_length,
            user_uuid=self._user_uuid,
            log=logger,
        )
