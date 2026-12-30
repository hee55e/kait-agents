from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from typing import Any

from kait_os_main.core.common.enums import ExecutionStatus

from ...events import event as evt
from ...execution_context import ExecutionContext
from ...internal_events import InternalEventType
from ..traversal_state import TraversalState

logger = logging.getLogger(__name__)


class GraphLoopExecutorCoreMixin:
    """Main graph traversal loop orchestration."""

    async def execute(
        self,
        ctx: ExecutionContext,
        state: TraversalState,
        nodes: dict[str, Any],
        processor_map: dict[str, Any],
        context_builder: Any,
        processor_runner: Any,
        execution_log_service: Any,
        emit_visual_event: Any,
        incoming_counts: dict[str, int],
        incoming_sources: dict[str, Any],
        graph_analyzer: Any,
    ) -> AsyncGenerator[Any, None]:
        from kait_os_main.core.orchestration.graph.signals import INTERRUPT_SIGNAL

        while not ctx.is_max_steps_reached():
            state.parallel_detected = False
            if state.current_node_id:
                ctx.current_node_id = state.current_node_id

            if not state.current_node_id and not state.await_ready_queue:
                resumed = await self._wait_for_idle_resume(
                    ctx=ctx,
                    state=state,
                    nodes=nodes,
                    processor_map=processor_map,
                    context_builder=context_builder,
                )
                if not resumed:
                    return
                continue

            if state.await_ready_queue and state.current_node_id is None:
                async for event in self._handle_await_ready_queue(
                    ctx=ctx, state=state, nodes=nodes, processor_map=processor_map,
                    context_builder=context_builder, processor_runner=processor_runner,
                    execution_log_service=execution_log_service, graph_analyzer=graph_analyzer,
                    emit_visual_event=emit_visual_event,
                ):
                    if event == InternalEventType.LOOP_BREAK:
                        return
                    if event == InternalEventType.LOOP_CONTINUE:
                        break
                    yield event
                else:
                    if state.current_node_id is None and not state.await_ready_queue:
                        return
                    if state.current_node_id is None:
                        continue

            if state.current_node_id and ctx.has_await_dependencies(state.current_node_id):
                if await self._check_await_dependencies(ctx, state):
                    continue

            if state.current_node_id == INTERRUPT_SIGNAL:
                async for event in self._handle_interrupt_signal(ctx, state):
                    yield event
                return

            visit_status = self._check_visit_count(state, nodes)
            if visit_status == "BREAK":
                yield evt.error(
                    f"Graph execution stopped: Node '{state.current_node_id}' visited {self.EMERGENCY_MAX_VISITS} times.",
                    {"node_id": state.current_node_id, "visit_count": state.get_visit_count(state.current_node_id)},
                )
                return

            if state.current_node_id is None:
                continue
            node_data = nodes.get(state.current_node_id)
            if not node_data:
                async for event in self._handle_missing_node(state, ctx):
                    yield event
                return

            visual_event = emit_visual_event(
                evt.graph_node_update(node_id=state.current_node_id, status=ExecutionStatus.RUNNING.value, step=ctx.current_step)
            )
            if visual_event:
                yield visual_event

            async for event in self._execute_single_node(
                ctx=ctx, state=state, node_data=node_data, nodes=nodes, processor_map=processor_map,
                context_builder=context_builder, processor_runner=processor_runner,
                execution_log_service=execution_log_service, emit_visual_event=emit_visual_event,
                incoming_counts=incoming_counts, incoming_sources=incoming_sources, graph_analyzer=graph_analyzer,
            ):
                if event == InternalEventType.LOOP_CONTINUE:
                    break
                if event == InternalEventType.LOOP_RETURN:
                    return
                yield event
            else:
                if not state.current_node_id and not state.await_ready_queue:
                    logger.info("[GraphExecutor] Pipeline ended. (No next node and no await ready)")
                    return

        limit_node_id = state.current_node_id or ctx.current_node_id
        yield evt.error(
            f"Graph execution stopped: maximum step limit ({ctx.max_steps}) reached.",
            {
                "node_id": limit_node_id,
                "current_step": ctx.current_step,
                "max_steps": ctx.max_steps,
            },
        )
