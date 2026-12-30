from __future__ import annotations

# Contract proof: kait_os_main/tests/test_conversation_boot_profile_contract.py guards first conversation stream checkpoint emission.
import asyncio
import time
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import BackgroundTasks, HTTPException, Request
from sse_starlette.sse import EventSourceResponse

from kait_os_main.core.common.events import to_sse_transport_event
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.schemas.conversation import ConversationTurnRequest, ResumeFromCheckpointRequest
from kait_os_main.services.conversation.conversation_service import ConversationService
from kait_os_main.services.conversation.interaction import BoundedStreamDeliveryBridge
from kait_os_main.services.conversation.router.core.graph_hitl_resume_stream import (
    GraphHitlResumeEventStream,
)
from kait_os_main.services.conversation.session_seed_service import SessionSeedResolutionError, get_session_seed_service
from kait_os_main.services.conversation.voice import VoiceService
from kait_os_main.services.execution.graph_hitl_transition_barrier import (
    heartbeat_graph_hitl_resume_actor,
)
from kait_os_main.services.execution.orchestrator_manager import OrchestratorManager
from kait_os_main.services.system.rate_limiter import get_rate_limiter
from kait_os_main.startup.boot_profile import mark_boot_checkpoint
from kait_os_main.utils.sse_helper import sse


class ConversationRouterOrchestrationService:
    """Conversation 라우터의 오케스트레이션 책임 전담."""

    def __init__(self, logger):
        from kait_os_main.core.orchestration.dependencies import get_orchestration_dependencies

        self.logger = logger
        self.unit_of_work = get_orchestration_dependencies().unit_of_work

    def _require_unit_of_work(self):
        if self.unit_of_work is None:
            raise RuntimeError("Conversation router requires the canonical orchestration unit_of_work")
        return self.unit_of_work

    @staticmethod
    def _is_checkpoint_owner(checkpoint_data: dict | None, user_id: UUID) -> bool:
        if not isinstance(checkpoint_data, dict):
            return False

        checkpoint_user_id = checkpoint_data.get("user_id")
        if checkpoint_user_id is None:
            return False

        return str(checkpoint_user_id) == str(user_id)

    async def resolve_personal_session_id_with_seed(
        self,
        *,
        owner_id: UUID,
        session_id: UUID | None,
        session_seed: UUID | None,
    ) -> UUID:
        try:
            resolved_session_id = await get_session_seed_service().resolve_session_id(
                owner_id=owner_id,
                session_id=session_id,
                session_seed=session_seed,
            )
            return UUID(str(resolved_session_id))
        except SessionSeedResolutionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    async def _resolve_stream_turn_request(
        self,
        *,
        turn_request: ConversationTurnRequest,
        current_user,
    ) -> ConversationTurnRequest:
        if turn_request.world_session_id:
            return turn_request

        resolved_session_id = await self.resolve_personal_session_id_with_seed(
            owner_id=current_user.user_id,
            session_id=turn_request.session_id,
            session_seed=turn_request.session_seed,
        )
        if turn_request.session_id == resolved_session_id and turn_request.session_seed is not None:
            return turn_request

        return turn_request.model_copy(
            update={
                "session_id": resolved_session_id,
                "session_seed": turn_request.session_seed or resolved_session_id,
            }
        )

    async def stream_turn(
        self,
        *,
        turn_request: ConversationTurnRequest,
        http_request: Request,
        background_tasks: BackgroundTasks,
        current_user,
    ) -> EventSourceResponse:
        mark_boot_checkpoint("conversation.stream.request_received", once=True)
        rate_limiter = get_rate_limiter()
        allowed, wait_time = await rate_limiter.check_rate_limit(str(current_user.user_id), cost=1)
        if not allowed:
            raise HTTPException(status_code=429, detail=f"Rate limit exceeded. Please wait {wait_time:.1f} seconds.")

        turn_request = await self._resolve_stream_turn_request(
            turn_request=turn_request,
            current_user=current_user,
        )
        interrupt_mode = http_request.headers.get("X-Interrupt-Mode", "save")
        self.logger.debug(
            "Stream request: ai_instance=%s, session=%s, session_seed=%s, interrupt_mode=%s",
            turn_request.ai_instance_id,
            turn_request.session_id,
            turn_request.session_seed,
            interrupt_mode,
        )

        mark_boot_checkpoint("conversation.stream.response_created", once=True)
        return EventSourceResponse(
            self._stream_turn_events(
                turn_request=turn_request,
                background_tasks=background_tasks,
                current_user=current_user,
                interrupt_mode=interrupt_mode,
            ),
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )

    async def _stream_turn_events(
        self,
        *,
        turn_request: ConversationTurnRequest,
        background_tasks: BackgroundTasks,
        current_user,
        interrupt_mode: str,
    ) -> AsyncIterator[object]:
        mark_boot_checkpoint("conversation.stream.generator_started", once=True)
        unit_of_work = self._require_unit_of_work()

        generator_started = time.perf_counter()
        emitted_count = 0
        transport_resume_wait_ms_total = 0.0
        transport_resume_wait_ms_max = 0.0
        transport_resume_slow_count = 0
        terminal_status = "completed"
        emit_execution_trace(
            "conversation.sse.generator_started",
            ai_instance_id=str(turn_request.ai_instance_id),
            session_id=str(turn_request.session_id or turn_request.world_session_id or "") or None,
            user_id=str(current_user.user_id),
            interrupt_mode=interrupt_mode,
        )
        try:
            service = ConversationService(db=None, user=current_user, unit_of_work=unit_of_work)
            bridge = BoundedStreamDeliveryBridge(
                service.stream_turn(turn_request, background_tasks, interrupt_mode=interrupt_mode),
                operation="conversation_sse",
                trace_context={
                    "ai_instance_id": str(turn_request.ai_instance_id),
                    "session_id": str(turn_request.session_id or turn_request.world_session_id or "") or None,
                    "user_id": str(current_user.user_id),
                    "interrupt_mode": interrupt_mode,
                },
            )
            try:
                async for event in bridge:
                    mark_boot_checkpoint("conversation.stream.first_event", once=True)
                    emitted_count += 1
                    parsed_event = sse.parse_event_data(event) if isinstance(event, str) else event
                    event_type = parsed_event.get("event") if isinstance(parsed_event, dict) else type(event).__name__
                    emit_execution_trace(
                        "conversation.sse.event_yielded",
                        event_index=emitted_count,
                        event_type=event_type,
                        raw_length=len(event) if isinstance(event, str) else None,
                    )
                    before_yield = time.perf_counter()
                    yield to_sse_transport_event(event)
                    resume_wait_ms = max(0.0, (time.perf_counter() - before_yield) * 1000)
                    bridge.observe_transport_send_wait(resume_wait_ms)
                    transport_resume_wait_ms_total += resume_wait_ms
                    transport_resume_wait_ms_max = max(transport_resume_wait_ms_max, resume_wait_ms)
                    if resume_wait_ms >= 1000.0:
                        transport_resume_slow_count += 1
            finally:
                await bridge.aclose()
        except asyncio.CancelledError:
            terminal_status = "cancelled"
            emit_execution_trace(
                "conversation.sse.generator_cancelled",
                status="warning",
                emitted_event_count=emitted_count,
                duration_ms=int((time.perf_counter() - generator_started) * 1000),
            )
            raise
        except Exception as exc:
            terminal_status = "error"
            emit_execution_trace(
                "conversation.sse.generator_exception",
                status="error",
                emitted_event_count=emitted_count,
                duration_ms=int((time.perf_counter() - generator_started) * 1000),
                error_type=type(exc).__name__,
                error_message=str(exc),
            )
            raise
        finally:
            emit_execution_trace(
                "conversation.sse.generator_finished",
                status=terminal_status,
                emitted_event_count=emitted_count,
                transport_send_wait_ms_total=round(transport_resume_wait_ms_total, 3),
                transport_send_wait_ms_max=round(transport_resume_wait_ms_max, 3),
                transport_send_slow_count=transport_resume_slow_count,
                duration_ms=int((time.perf_counter() - generator_started) * 1000),
            )

    async def stream_voice_input(
        self,
        *,
        ai_instance_id: UUID,
        session_id: UUID | None,
        session_seed: UUID | None,
        audio_bytes: bytes,
        audio_format: str | None,
        background_tasks: BackgroundTasks,
        current_user,
    ) -> EventSourceResponse:
        unit_of_work = self._require_unit_of_work()

        resolved_session_id = await self.resolve_personal_session_id_with_seed(
            owner_id=current_user.user_id,
            session_id=session_id,
            session_seed=session_seed,
        )

        async def event_generator() -> AsyncIterator[object]:
            voice_service = VoiceService(db=None, user=current_user, unit_of_work=unit_of_work)
            async for event in voice_service.stream_transcribed_turn_events(
                ai_instance_id=ai_instance_id,
                session_id=resolved_session_id,
                session_seed=session_seed or resolved_session_id,
                audio_bytes=audio_bytes,
                audio_format=audio_format,
                background_tasks=background_tasks,
                interrupt_mode="save",
            ):
                yield to_sse_transport_event(event)

        return EventSourceResponse(
            event_generator(),
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )

    async def resume_from_checkpoint(
        self,
        *,
        resume_request: ResumeFromCheckpointRequest,
        current_user,
    ) -> EventSourceResponse:
        rate_limiter = get_rate_limiter()
        allowed, wait_time = await rate_limiter.check_rate_limit(str(current_user.user_id), cost=1)
        if not allowed:
            raise HTTPException(status_code=429, detail=f"Rate limit exceeded. Please wait {wait_time:.1f} seconds.")

        self.logger.info(
            "Resume request: checkpoint_id=%s, approved=%s",
            resume_request.checkpoint_id,
            resume_request.approved,
        )

        from kait_os_main.core.common.checkpoints import close_checkpoint_store, get_graph_checkpoint_store

        unit_of_work = self._require_unit_of_work()
        async with unit_of_work.open("conversation.resume_load") as db:
            checkpoint_store = get_graph_checkpoint_store(db=db)
            try:
                checkpoint_data = await checkpoint_store.load(resume_request.checkpoint_id)
                if not checkpoint_data:
                    raise HTTPException(status_code=404, detail=f"체크포인트를 찾을 수 없습니다: {resume_request.checkpoint_id}")
                if not self._is_checkpoint_owner(checkpoint_data, current_user.user_id):
                    raise HTTPException(status_code=403, detail="해당 체크포인트에 접근 권한이 없습니다.")

                ai_instance_id = checkpoint_data.get("ai_instance_id")
                if not ai_instance_id:
                    raise HTTPException(status_code=500, detail="체크포인트에 ai_instance_id가 없습니다.")
            finally:
                await close_checkpoint_store(checkpoint_store)

        event_stream = GraphHitlResumeEventStream(
            checkpoint_data=checkpoint_data,
            checkpoint_ai_instance_id=ai_instance_id,
            resume_request=resume_request,
            current_user=current_user,
            unit_of_work=unit_of_work,
            logger=self.logger,
            orchestrator_manager=OrchestratorManager,
            heartbeat_actor=heartbeat_graph_hitl_resume_actor,
        )
        return EventSourceResponse(
            event_stream.events(),
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )
