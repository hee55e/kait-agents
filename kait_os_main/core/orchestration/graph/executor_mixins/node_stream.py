from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

from kait_os_main.core.orchestration.graph.execution.context_keys import (
    AWAIT_READY_QUEUE,
    EXECUTED_NODES,
    VISIT_COUNT,
)
from kait_os_main.core.orchestration.graph.execution.node_execution import (
    NodeExecutionOptions,
    NodeExecutionRequest,
    NodeExecutionState,
    stream_node_with_recovery,
)


class GraphExecutorNodeStreamMixin:
    """노드 실행 스트림 책임."""

    async def _execute_node_stream(
        self,
        current_node_id: str,
        node_data: dict[str, Any],
        ctx,
        emit_visual_event,
        state,
        context_builder,
        processor_runner,
        execution_log_service,
        processor: Any | None = None,
        selective_edge_info: list[dict[str, Any]] = None,
        selective_options: list[dict[str, Any]] = None,
    ) -> AsyncGenerator[Any, None]:
        step = ctx.increment_step()
        node_state = NodeExecutionState()
        request = NodeExecutionRequest(
            node_id=current_node_id,
            node_data=node_data,
            ctx=ctx,
            step=step,
        )

        async def _local_checkpoint(c, _db, **_kwargs):
            c.set_cache(AWAIT_READY_QUEUE, list(state.await_ready_queue))
            c.set_cache(EXECUTED_NODES, list(state.executed_nodes))
            c.set_cache(VISIT_COUNT, state.visit_count)

        async def _local_record_completion(c, node_id, out):
            return await self._record_node_completion(c, node_id, out, state.await_ready_queue, state.executed_nodes)

        async def _local_handle_error(info, c):
            return await self._handle_node_error(info, c)

        async for event in stream_node_with_recovery(
            node_router=self.node_router,
            request=request,
            options=NodeExecutionOptions(state=node_state),
            emit_visual_event=emit_visual_event,
            checkpoint_fn=_local_checkpoint,
            record_completion_fn=_local_record_completion,
            handle_node_error_fn=_local_handle_error,
            processor=processor,
            selective_edge_info=selective_edge_info,
            selective_options=selective_options,
            db=self.db,

            unit_of_work=self.unit_of_work,
            user=ctx.user,
            context_builder=context_builder,
            processor_runner=processor_runner,
            execution_log_service=execution_log_service,
        ):
            if isinstance(event, dict) and "_internal_newly_ready" in event:
                state.add_ready_nodes(event["_internal_newly_ready"])
                continue
            yield event

        if node_state.interrupt_requested:
            yield {"_internal_interrupt": True}
