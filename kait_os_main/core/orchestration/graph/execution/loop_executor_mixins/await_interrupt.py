from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from typing import Any

from kait_os_main.core.common.enums import CheckpointType
from kait_os_main.core.common.interrupts import apply_interrupt_defaults

from ...events import event as evt
from ...execution_context import ExecutionContext
from ..checkpoint_manager import CheckpointPersistenceError
from ..context_keys import (
    INTERRUPT_REQUESTED,
    LAST_ERROR,
    LAST_PROCESSED_NODE,
    MERGE_NODE_FALLBACK,
    PARALLEL_EXECUTION_EDGES,
    PARALLEL_MERGE_TARGET,
)
from ..errors import NodeErrorInfo
from ..traversal_state import TraversalState

logger = logging.getLogger(__name__)


class GraphLoopExecutorAwaitInterruptMixin:
    """Await/interrupt/safety helpers for graph traversal loop."""

    async def _handle_await_ready_queue(
        self,
        ctx: ExecutionContext,
        state: TraversalState,
        nodes: dict[str, Any],
        processor_map: dict[str, Any],
        context_builder: Any,
        processor_runner: Any,
        execution_log_service: Any,
        graph_analyzer: Any,
        emit_visual_event: Any,
    ) -> AsyncGenerator[Any, None]:
        """Handle await-ready queue nodes (single or parallel execution)."""
        ready_to_execute: list[str] = []
        seen: set[str] = set()
        for node_id in state.await_ready_queue:
            if node_id in state.executed_nodes or node_id in seen:
                continue
            ready_to_execute.append(node_id)
            seen.add(node_id)

        if len(ready_to_execute) > 1:
            logger.info(
                "🔀 [GraphExecutor] Await-Parallel: %d nodes ready for parallel execution: %s",
                len(ready_to_execute),
                ready_to_execute,
            )
            self._remove_nodes_from_ready_queue(state=state, node_ids=ready_to_execute)

            parallel_edge_context = {
                PARALLEL_EXECUTION_EDGES: [
                    {"target": node_id, "id": f"auto_parallel_{node_id}"}
                    for node_id in ready_to_execute
                ],
                PARALLEL_MERGE_TARGET: None,
                MERGE_NODE_FALLBACK: None,
            }
            async for event in self._process_parallel_block(
                ctx=ctx,
                edge_context=parallel_edge_context,
                next_nodes=ready_to_execute,
                state=state,
                nodes=nodes,
                processor_map=processor_map,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=execution_log_service,
                incoming_counts={},
                incoming_sources={},
                graph_analyzer=graph_analyzer,
                emit_visual_event=emit_visual_event,
            ):
                yield event

            state.current_node_id = None
            if state.await_ready_queue:
                from ...internal_events import InternalEventType

                yield InternalEventType.LOOP_CONTINUE
            return

        if len(ready_to_execute) == 1:
            node_id = ready_to_execute[0]
            self._remove_nodes_from_ready_queue(state=state, node_ids=[node_id])
            state.current_node_id = node_id
            ctx.current_node_id = node_id
            logger.info("[GraphExecutor] Await: Picked ready node '%s' from await queue", node_id)
            return

        if state.current_node_id is None:
            return

    @staticmethod
    def _remove_nodes_from_ready_queue(*, state: TraversalState, node_ids: list[str]) -> None:
        for node_id in node_ids:
            try:
                state.await_ready_queue.remove(node_id)
            except ValueError:
                continue

    async def _check_await_dependencies(
        self,
        ctx: ExecutionContext,
        state: TraversalState,
    ) -> bool:
        """Return True when current iteration should skip due to unsatisfied await deps."""
        satisfied = ctx.are_await_dependencies_satisfied(state.current_node_id)
        if satisfied:
            merged_input = ctx.get_await_merged_input(state.current_node_id)
            ctx.update_current_input(merged_input)
            logger.info("[GraphExecutor] Await: Merged inputs for node '%s'", state.current_node_id)
            return False

        unmet = ctx.get_unmet_dependencies(state.current_node_id)
        logger.warning(
            "[GraphExecutor] ⏳ Await: Node '%s' has unsatisfied dependencies: %s. Suspending.",
            state.current_node_id,
            unmet,
        )
        state.suspend_node(state.current_node_id)
        logger.debug("[GraphExecutor] Suspended '%s' (removed from executed_nodes)", state.current_node_id)
        state.current_node_id = None
        return True

    async def _handle_interrupt_signal(
        self,
        ctx: ExecutionContext,
        state: TraversalState,
    ) -> AsyncGenerator[Any, None]:
        """Emit checkpointed interrupt event and stop the loop."""
        interrupt_info = ctx.get_interrupt_request()
        last_processed_node = ctx.get_cache(LAST_PROCESSED_NODE)
        apply_interrupt_defaults(
            interrupt_info,
            continue_node_id=last_processed_node,
            source_node_id=last_processed_node,
        )
        checkpoint_id = await self._save_checkpoint(
            ctx,
            checkpoint_type=CheckpointType.INTERRUPT.value,
            interrupt_info=interrupt_info,
        )
        checkpoint_id = self._require_interrupt_checkpoint_id(checkpoint_id)
        source_node_id = interrupt_info.get("source_node_id") or interrupt_info.get("node_id", "unknown")
        yield self._emit_interrupt_event(ctx, checkpoint_id, interrupt_info, source_node_id)
        logger.info("[GraphExecutor] Interrupt signal handled, checkpoint=%s", checkpoint_id)

    def _check_visit_count(
        self,
        state: TraversalState,
        nodes: dict[str, Any],
    ) -> str | None:
        """Check visit count safety guard. Returns BREAK/WARNING/None."""
        visit_count = state.mark_visited(state.current_node_id)
        if visit_count == 2:
            node_label = nodes.get(state.current_node_id, {}).get("label", state.current_node_id)
            logger.warning(
                "⚠️ [GraphExecutor] DUPLICATE EXECUTION DETECTED: node_id='%s' (label='%s') is being executed for the 2nd time. "
                "in_executed_nodes=%s. This may indicate a bug in edge routing or await handling.",
                state.current_node_id,
                node_label,
                state.current_node_id in state.executed_nodes,
            )
            return "WARNING"

        if visit_count > self.EMERGENCY_MAX_VISITS:
            logger.error(
                "[GraphExecutor] 비상 종료: '%s' 노드가 %s회 방문됨.",
                state.current_node_id,
                self.EMERGENCY_MAX_VISITS,
            )
            return "BREAK"

        return None

    async def _handle_missing_node(
        self,
        state: TraversalState,
        ctx: ExecutionContext,
    ) -> AsyncGenerator[Any, None]:
        """Handle missing node payload as runtime error."""
        message = f"Node data missing for {state.current_node_id}"
        logger.error("[GraphExecutor] %s", message)
        error_info = NodeErrorInfo.from_message(
            state.current_node_id,
            ctx.current_step,
            message,
            error_type="MissingNodeError",
        )
        await self._handle_node_error(error_info, ctx)
        yield evt.error(message)
        raise ValueError(message)

    async def _handle_interrupt_after_routing(
        self,
        *,
        ctx: ExecutionContext,
        state: TraversalState,
        edge_context: dict[str, Any] | None,
    ) -> tuple[list[Any], bool]:
        """Handle terminal interrupt signal after routing resolution."""
        from kait_os_main.core.orchestration.graph.signals import INTERRUPT_SIGNAL

        next_node = state.current_node_id
        if next_node != INTERRUPT_SIGNAL:
            return [], False

        interrupt_info = edge_context.get(INTERRUPT_REQUESTED, {}) if edge_context else {}
        last_processed_node = ctx.get_cache(LAST_PROCESSED_NODE)
        normalized_source_node = (
            interrupt_info.get("source_node_id")
            or interrupt_info.get("node_id")
            or last_processed_node
        )
        apply_interrupt_defaults(
            interrupt_info,
            continue_node_id=last_processed_node,
            source_node_id=normalized_source_node,
        )
        checkpoint_id = await self._save_checkpoint(
            ctx,
            checkpoint_type=CheckpointType.INTERRUPT.value,
            interrupt_info=interrupt_info,
        )
        checkpoint_id = self._require_interrupt_checkpoint_id(checkpoint_id)
        source_node_id = (
            interrupt_info.get("source_node_id")
            or interrupt_info.get("node_id")
            or last_processed_node
            or "unknown"
        )
        interrupt_event = self._emit_interrupt_event(
            ctx,
            checkpoint_id,
            interrupt_info,
            source_node_id,
        )
        logger.info(
            "[GraphExecutor] Interrupt requested at node '%s', checkpoint=%s",
            source_node_id,
            checkpoint_id,
        )
        state.current_node_id = INTERRUPT_SIGNAL
        from ...internal_events import InternalEventType

        return [interrupt_event, InternalEventType.LOOP_RETURN], True

    @staticmethod
    def _require_interrupt_checkpoint_id(checkpoint_id: str | None) -> str:
        """Require durable resume identity before exposing an interrupt request."""
        if not isinstance(checkpoint_id, str) or not checkpoint_id.strip():
            raise CheckpointPersistenceError(
                "Cannot emit interrupt_requested without a persisted checkpoint"
            )
        return checkpoint_id.strip()

    def _mark_last_error(self, *, ctx: ExecutionContext, error_info: NodeErrorInfo) -> None:
        ctx.set_cache(LAST_ERROR, error_info.to_dict())
