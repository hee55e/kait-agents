from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID

from kait_os_main.core.common.events import EventType
from kait_os_main.core.common.events import event as evt
from kait_os_main.core.common.interrupted_policy import derive_interrupted_reason_from_exception
from kait_os_main.core.orchestration.graph.execution.context_keys import AWAIT_READY_QUEUE
from kait_os_main.core.orchestration.graph.execution.initializer import ExecutionInitializer
from kait_os_main.core.orchestration.graph.execution.node_router import NodeRouter
from kait_os_main.core.orchestration.graph.signals import INTERRUPT_SIGNAL

logger = logging.getLogger(__name__)


class GraphExecutorExecutionMixin:
    """execute_graph 메인 루프 책임."""

    @staticmethod
    def _resolve_execution_path_metadata(
        *,
        pipeline_graph: dict[str, Any],
        processor_map: dict[str, Any],
        input_type: str,
        start_node_id: str | None,
    ) -> dict[str, Any] | None:
        try:
            return ExecutionInitializer.resolve_execution_path_metadata(
                pipeline_graph=pipeline_graph,
                processor_map=processor_map,
                input_type=input_type,
                start_node_id=start_node_id,
            )
        except ValueError as exc:
            logger.debug("[GraphExecutor] Skipping early pipeline_start preflight: %s", exc)
            return None

    async def execute_graph(
        self,
        pipeline_graph: dict[str, Any],
        processor_map: dict[str, Any],
        initial_input: Any,
        context_builder,
        processor_runner,
        execution_log_service,
        session_id: str,
        ai_instance_id: UUID,
        input_type: str = "text",
        attachments: list = None,
        run_cache: dict = None,
        world_session_id: UUID = None,
        user_id: str | None = None,
        start_node_id: str | None = None,
        filter_params: dict = None,
        execution_id: str | None = None,
        request_input_data: dict[str, Any] | None = None,
    ) -> AsyncGenerator[str, None]:
        validation_error = self._validate_pipeline_graph(pipeline_graph, ai_instance_id)
        if validation_error:
            yield validation_error
            return

        execution_id_str = str(execution_id) if execution_id else None
        path_metadata = self._resolve_execution_path_metadata(
            pipeline_graph=pipeline_graph,
            processor_map=processor_map,
            input_type=input_type,
            start_node_id=start_node_id,
        )

        if path_metadata is not None:
            yield evt.pipeline_start(
                pipeline_id=execution_id_str or str(session_id),
                total_steps=int(path_metadata["total_steps"]),
                execution_id=execution_id_str,
            )

        user = await self._load_execution_user(user_id)
        init_result, init_error = await self._initialize_execution_context(
            pipeline_graph=pipeline_graph,
            processor_map=processor_map,
            initial_input=initial_input,
            context_builder=context_builder,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            input_type=input_type,
            attachments=attachments,
            run_cache=run_cache,
            world_session_id=world_session_id,
            user_id=user_id,
            filter_params=filter_params,
            request_input_data=request_input_data,
            start_node_id=start_node_id,
            user=user,
            execution_log_service=execution_log_service,
            execution_id=execution_id,
            path_metadata=path_metadata,
        )
        if init_error:
            yield init_error
            return

        ctx, incoming_counts, incoming_sources, current_node_id, graph_analyzer = await self._apply_initialized_context(
            init_result=init_result,
            session_id=session_id,
            execution_id=execution_id,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
        )

        nodes, emit_visual_event, state, loop_executor = self._prepare_execution_components(
            pipeline_graph=pipeline_graph,
            ctx=ctx,
            current_node_id=current_node_id,
            execution_id_str=execution_id_str,
        )
        await ctx.add_log({"type": "user_input", "content": initial_input, "step": 0, "is_user_message": True})
        ctx.record_timestamp("user")

        try:
            async for event in self._run_execution_loop(
                loop_executor=loop_executor,
                ctx=ctx,
                state=state,
                nodes=nodes,
                processor_map=processor_map,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=execution_log_service,
                emit_visual_event=emit_visual_event,
                incoming_counts=incoming_counts,
                incoming_sources=incoming_sources,
                graph_analyzer=graph_analyzer,
            ):
                yield event
        finally:
            self._cleanup_after_execution()

    def _validate_pipeline_graph(self, pipeline_graph: dict[str, Any] | None, ai_instance_id: UUID):
        if pipeline_graph is not None:
            return None

        error_msg = f"[GraphExecutor] Cannot execute graph: pipeline_graph is None for ai_instance_id={ai_instance_id}"
        logger.error(error_msg)
        return evt.error(error_msg)

    async def _initialize_execution_context(self, **kwargs):
        try:
            result = await ExecutionInitializer.initialize(**kwargs)
            return result, None
        except ValueError as exc:
            return None, evt.error(str(exc))

    async def _apply_initialized_context(
        self,
        *,
        init_result,
        session_id: str,
        execution_id: str | None,
        user_id: str | None,
        ai_instance_id: UUID,
    ):
        (
            ctx,
            self.edge_manager,
            incoming_counts,
            incoming_sources,
            current_node_id,
            graph_analyzer,
        ) = init_result

        self._current_ctx = ctx
        self._initialize_await_dependencies(ctx)
        _ = ctx.get_cache(AWAIT_READY_QUEUE, [])
        await self._set_tool_execution_context_async(
            ctx=ctx,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            session_id=session_id,
        )

        return ctx, incoming_counts, incoming_sources, current_node_id, graph_analyzer

    def _prepare_execution_components(
        self,
        *,
        pipeline_graph: dict[str, Any],
        ctx,
        current_node_id: str,
        execution_id_str: str | None,
    ):
        nodes = pipeline_graph.get("nodes", {}) or {}
        emit_visual_event = self._build_visual_emitter(execution_id_str)
        state = self._initialize_traversal_state(ctx, current_node_id)
        node_registry = self._get_node_registry_for_context(ctx)
        node_router = NodeRouter(node_registry)
        loop_executor = self._build_loop_executor(node_router=node_router)
        return nodes, emit_visual_event, state, loop_executor

    async def _run_execution_loop(
        self,
        *,
        loop_executor,
        ctx,
        state,
        nodes: dict[str, Any],
        processor_map: dict[str, Any],
        context_builder,
        processor_runner,
        execution_log_service,
        emit_visual_event,
        incoming_counts: dict[str, int],
        incoming_sources: dict[str, Any],
        graph_analyzer,
    ) -> AsyncGenerator[Any, None]:
        failure_terminal_seen = False
        try:
            async for event in loop_executor.execute(
                ctx=ctx,
                state=state,
                nodes=nodes,
                processor_map=processor_map,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=execution_log_service,
                emit_visual_event=emit_visual_event,
                incoming_counts=incoming_counts,
                incoming_sources=incoming_sources,
                graph_analyzer=graph_analyzer,
            ):
                if getattr(event, "event_type", None) in (EventType.ERROR, EventType.PIPELINE_INTERRUPTED):
                    failure_terminal_seen = True
                yield event

            if state.current_node_id == INTERRUPT_SIGNAL:
                interrupted_event = self.build_interrupted_event(reason="hitl")
                if interrupted_event:
                    yield interrupted_event
                return
        except asyncio.CancelledError:
            # asyncio task cancellation does not prove a user action. Explicit
            # cancel_requested signals are owned by ExecutionRunner; generic task
            # cancellation must remain system-attributed until that evidence exists.
            interrupted_event = self.build_interrupted_event(reason="system_cancelled")
            if interrupted_event:
                yield interrupted_event
            raise
        except Exception as exc:
            logger.error("[GraphExecutor] Execution loop failed: %s", exc, exc_info=True)
            try:
                # Preserve the latest observable state so interrupted-event persistence can recover it.
                if ctx is not None and hasattr(ctx, "update_current_input"):
                    ctx.update_current_input(
                        getattr(ctx, "current_input", ""),
                        metadata={
                            "interrupted": True,
                            "error": str(exc),
                            "error_type": type(exc).__name__,
                        },
                    )
            except Exception as metadata_exc:
                logger.debug("[GraphExecutor] Failed to annotate interruption metadata: %s", metadata_exc)

            interrupted_event = self.build_interrupted_event(reason=self._build_error_interrupt_reason(exc), error=exc)
            if interrupted_event:
                yield interrupted_event
            return
        else:
            if failure_terminal_seen:
                return
            async for final_event in self._yield_success_final_events(ctx=ctx, state=state):
                yield final_event

    @staticmethod
    def _build_error_interrupt_reason(exc: Exception) -> str:
        return derive_interrupted_reason_from_exception(exc, fallback="error")

    def _cleanup_after_execution(self) -> None:
        self._current_ctx = None
        self._current_state = None
        try:
            from kait_os_main.tools.tool_context import clear_tool_execution_context

            clear_tool_execution_context()
        except Exception as cleanup_exc:
            logger.debug("[GraphExecutor] Tool context cleanup skipped: %s", cleanup_exc)
        logger.debug("[GraphExecutor] Execution state cleaned up.")
