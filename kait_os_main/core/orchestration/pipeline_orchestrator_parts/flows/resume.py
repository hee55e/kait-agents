"""Checkpoint resume responsibilities for pipeline orchestrator."""

from __future__ import annotations

import asyncio
import logging
import traceback
from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.core.common.checkpoints import close_checkpoint_store
from kait_os_main.core.common.error_payload import extract_error_message
from kait_os_main.core.common.events import event as evt
from kait_os_main.core.common.events import (
    get_event_trace_context,
    reset_event_trace_context,
)
from kait_os_main.core.context.provider import require_context_builder_instance as _require_context_builder_instance
from kait_os_main.core.runtime.service_ports import create_graph_hitl_resume_lifecycle
from kait_os_main.utils.sse_helper import sse

logger = logging.getLogger("kait_os_main.core.orchestration.pipeline_orchestrator")


class PipelineOrchestratorResumeMixin:
    async def resume_from_checkpoint(
        self,
        db,
        checkpoint_id: str,
        user_response: dict[str, Any] | None = None,
        approved: bool | None = None,
        unit_of_work=None,
        resume_authority: Any | None = None,
        resume_lifecycle: Any | None = None,
    ) -> AsyncGenerator[str, None]:
        """
        체크포인트에서 실행 재개 (Human-in-the-loop)

        Args:
            db: 레거시 데이터베이스 세션
            unit_of_work: 체크포인트/graph load operation을 짧게 소유하는 canonical UoW
            checkpoint_id: 체크포인트 ID
            user_response: 사용자 응답 데이터 (input 타입인 경우)
            approved: 승인 여부 (approval 타입인 경우)

        Yields:
            SSE 형식의 스트리밍 응답
        """
        trace_token = self._bind_trace_context(turn_id=str(uuid4()))
        rebound_trace_token = None

        if resume_authority is not None and resume_lifecycle is None:
            if unit_of_work is None:
                raise RuntimeError(
                    "Graph HITL resume authority requires a durable terminal unit of work"
                )
            resume_lifecycle = create_graph_hitl_resume_lifecycle(
                authority=resume_authority,
                checkpoint_id=checkpoint_id,
                unit_of_work=unit_of_work,
            )

        async def _settle_pre_graph(event: Any) -> None:
            if resume_lifecycle is not None:
                await resume_lifecycle.settle(event)
        try:
            logger.info("[resume_from_checkpoint] Resuming from checkpoint: %s", checkpoint_id)

            from kait_os_main.core.common.checkpoints import get_graph_checkpoint_store

            async def _load_checkpoint(load_db):
                store = get_graph_checkpoint_store(db=load_db)
                try:
                    return await store.load(checkpoint_id)
                finally:
                    await close_checkpoint_store(store)

            if unit_of_work is None:
                checkpoint_data = await _load_checkpoint(db)
            else:
                async with unit_of_work.open("orchestration.resume_load") as resume_load_db:
                    checkpoint_data = await _load_checkpoint(resume_load_db)
            if not checkpoint_data:
                message = f"체크포인트를 찾을 수 없습니다: {checkpoint_id}"
                await _settle_pre_graph(
                    evt.error(
                        message,
                        details={
                            "reason": "graph_hitl_resume_checkpoint_missing",
                            "error_info": {
                                "reason": "graph_hitl_resume_checkpoint_missing",
                                "checkpoint_id": checkpoint_id,
                            },
                        },
                    )
                )
                yield sse.error(
                    message,
                    {"reason": "graph_hitl_resume_checkpoint_missing"},
                )
                return

            state = checkpoint_data.get("state", {})
            if not isinstance(state, dict):
                state = {}
            turn_id = get_event_trace_context().get("turn_id")
            rebound_trace_token = self._bind_trace_context(
                execution_id=state.get("execution_id"),
                turn_id=turn_id,
            )
            session_id = checkpoint_data.get("session_id")
            ai_instance_id = checkpoint_data.get("ai_instance_id")
            if not ai_instance_id:
                message = "체크포인트에 AI 인스턴스 정보가 없습니다."
                await _settle_pre_graph(
                    evt.error(
                        message,
                        details={
                            "reason": "graph_hitl_resume_ai_owner_missing",
                            "error_info": {
                                "reason": "graph_hitl_resume_ai_owner_missing",
                                "checkpoint_id": checkpoint_id,
                            },
                        },
                    )
                )
                yield sse.error(
                    message,
                    {"reason": "graph_hitl_resume_ai_owner_missing"},
                )
                return

            user_decision = self._resolve_resume_user_decision(user_response=user_response, approved=approved)
            modified_input = self._extract_modified_input(user_response=user_response)
            execution_log_service = self.execution_log_factory.create_for_request(session_id, self._user_id_str)

            async def _load_pipeline(load_db):
                return await self._load_pipeline_for_stream(
                    db=load_db,
                    ai_instance_id=UUID(ai_instance_id),
                    input_type=state.get("input_type", "text"),
                    start_node_id=state.get("start_node_id"),
                )

            if unit_of_work is None:
                load_result = await _load_pipeline(db)
            else:
                async with unit_of_work.open("orchestration.resume_graph_load") as graph_load_db:
                    load_result = await _load_pipeline(graph_load_db)
            if load_result["error_event"]:
                await _settle_pre_graph(
                    evt.error(
                        "Graph HITL resume pipeline could not be loaded",
                        details={
                            "reason": "graph_hitl_resume_pipeline_unavailable",
                            "error_info": {
                                "reason": "graph_hitl_resume_pipeline_unavailable",
                                "checkpoint_id": checkpoint_id,
                            },
                        },
                    )
                )
                yield load_result["error_event"]
                return

            pipeline_graph = load_result["pipeline_graph"]
            processor_map = load_result["processor_map"]

            context_builder = _require_context_builder_instance()
            processor_runner = self._get_processor_runner(
                None if unit_of_work is not None else db,
                execution_log_service,
                unit_of_work=unit_of_work,
            )
            graph_executor = self._create_graph_executor(
                None if unit_of_work is not None else db,
                unit_of_work=unit_of_work,
            )

            async for event in graph_executor.resume_from_checkpoint(
                checkpoint_id=checkpoint_id,
                checkpoint_state=checkpoint_data,
                user_decision=user_decision,
                modified_input=modified_input,
                pipeline_graph=pipeline_graph,
                processor_map=processor_map,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=execution_log_service,
                resume_authority=resume_authority,
                resume_lifecycle=resume_lifecycle,
            ):
                converted, _ = self._serialize_graph_event(event, yield_original_event=False)
                for output in converted:
                    if isinstance(output, str):
                        yield output

            logger.info("[resume_from_checkpoint] Execution resumed from checkpoint: %s", checkpoint_id)

        except asyncio.CancelledError as exc:
            reason = "graph_hitl_resume_cancelled"
            await _settle_pre_graph(
                evt.pipeline_interrupted(
                    final_response="",
                    terminal_processors=[],
                    pipeline_state={},
                    reason=reason,
                    error_info={
                        "reason": reason,
                        "message": str(exc) or type(exc).__name__,
                    },
                )
            )
            raise
        except Exception as e:
            error_message = extract_error_message(e)
            logger.error("체크포인트 재개 중 오류: %s", error_message)
            logger.error(traceback.format_exc())
            await _settle_pre_graph(
                evt.error(
                    error_message,
                    details={
                        "reason": "graph_hitl_resume_pre_graph_exception",
                        "error_info": {
                            "reason": "graph_hitl_resume_pre_graph_exception",
                            "message": error_message,
                            "checkpoint_id": checkpoint_id,
                        },
                    },
                )
            )
            yield sse.error(
                error_message,
                {"reason": "graph_hitl_resume_pre_graph_exception"},
            )
        finally:
            if rebound_trace_token is not None:
                reset_event_trace_context(rebound_trace_token)
            reset_event_trace_context(trace_token)

    @staticmethod
    def _resolve_resume_user_decision(
        *,
        user_response: dict[str, Any] | None,
        approved: bool | None,
    ) -> str:
        if approved is False:
            return "reject"
        if user_response and user_response.get("approved") is False:
            return "reject"
        if user_response and "modified_input" in user_response:
            return "modify"
        return "approve"

    @staticmethod
    def _extract_modified_input(*, user_response: dict[str, Any] | None) -> Any:
        if not user_response:
            return None
        return user_response.get("modified_input")
