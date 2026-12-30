from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from typing import Any

from kait_os_main.core.common.enums import EdgeType

from ...execution_context import ExecutionContext
from ...internal_events import InternalEventType
from ..context_keys import (
    ERROR,
    INTERRUPT_REQUESTED,
    LAST_ERROR,
    LAST_PROCESSED_NODE,
    MERGE_NODE_FALLBACK,
    PARALLEL_EXECUTION_EDGES,
    PARALLEL_MERGE_TARGET,
)
from ..edge_traversal import resolve_next_nodes
from ..errors import NodeErrorInfo
from ..traversal_state import TraversalState

logger = logging.getLogger(__name__)


class GraphLoopExecutorRoutingMixin:
    """Routing helpers after node execution."""

    @staticmethod
    def _consume_node_stream_event(event: Any) -> tuple[str, Any]:
        """Route internal control events and forward regular stream events."""
        if isinstance(event, dict) and InternalEventType.REDIRECT.value in event:
            return "redirect", event[InternalEventType.REDIRECT.value]
        if isinstance(event, dict) and InternalEventType.INTERRUPT.value in event:
            return EdgeType.INTERRUPT.value, True
        return "forward", event

    async def _resolve_post_execution_routing(
        self,
        *,
        ctx: ExecutionContext,
        state: TraversalState,
        processor: Any | None,
        interrupt_req: bool,
        execution_error: Exception | None,
    ) -> tuple[list[str] | None, dict[str, Any] | None, Any | None, list[Any]]:
        """Resolve post-node routing with fixed priority: error -> interrupt -> success."""
        if execution_error is not None:
            next_nodes, edge_context = await self._resolve_error_recovery_routing(
                ctx=ctx,
                state=state,
                processor=processor,
                error=execution_error,
            )
            state.parallel_detected = False
            return next_nodes, edge_context, None, []

        if interrupt_req:
            next_nodes, edge_context = self._build_interrupt_routing(
                ctx=ctx,
                state=state,
                processor=processor,
            )
            return next_nodes, edge_context, None, []

        return await self._resolve_success_routing(
            ctx=ctx,
            state=state,
            processor=processor,
        )

    def _build_interrupt_routing(
        self,
        *,
        ctx: ExecutionContext,
        state: TraversalState,
        processor: Any | None,
    ) -> tuple[list[str], dict[str, Any]]:
        """Build forced interrupt routing context and next node."""
        from kait_os_main.core.orchestration.graph.signals import INTERRUPT_SIGNAL

        interrupt_info = ctx.get_interrupt_request()
        edge_context = self._build_edge_context(
            ctx,
            state.current_node_id,
            ctx.current_step,
            processor=processor,
        )
        edge_context[INTERRUPT_REQUESTED] = interrupt_info
        ctx.set_cache(LAST_PROCESSED_NODE, state.current_node_id)

        state.current_node_id = INTERRUPT_SIGNAL
        state.parallel_detected = False
        return [INTERRUPT_SIGNAL], edge_context

    async def _resolve_success_routing(
        self,
        *,
        ctx: ExecutionContext,
        state: TraversalState,
        processor: Any | None,
    ) -> tuple[list[str] | None, dict[str, Any], Any, list[Any]]:
        """Resolve success path routing."""
        # Completion recording is owned by stream_node_with_recovery().
        # Re-recording here caused duplicate record_node_completion calls.
        edge_context = self._build_edge_context(
            ctx,
            state.current_node_id,
            ctx.current_step,
            processor=processor,
        )
        traversal = await resolve_next_nodes(
            edge_manager=self.edge_manager,
            current_node_id=state.current_node_id,
            edge_context=edge_context,
            mark_parallel=True,
        )
        next_nodes = traversal.next_nodes
        edge_context.update(traversal.edge_context)
        state.parallel_detected = traversal.parallel_detected
        self._optimize_single_target_parallel(
            state=state,
            next_nodes=next_nodes,
            edge_context=edge_context,
        )
        return next_nodes, edge_context, traversal, []

    async def _resolve_error_recovery_routing(
        self,
        *,
        ctx: ExecutionContext,
        state: TraversalState,
        processor: Any | None,
        error: Exception,
    ) -> tuple[list[str], dict[str, Any]]:
        """Resolve error-edge recovery path, or re-raise when no recovery edge exists."""
        edge_context = self._build_edge_context(ctx, state.current_node_id, ctx.current_step, processor=processor)
        error_info = NodeErrorInfo.from_exception(state.current_node_id, ctx.current_step, error)
        edge_context[ERROR] = error_info.to_dict()

        error_traversal = await resolve_next_nodes(
            edge_manager=self.edge_manager,
            current_node_id=state.current_node_id,
            edge_context=edge_context,
        )
        # Error state must be recorded even when no recovery edge exists.
        ctx.set_cache(LAST_ERROR, error_info.to_dict())
        if not error_traversal.next_nodes:
            raise error

        logger.info("🔄 Error recovery triggered: %s -> %s", state.current_node_id, error_traversal.next_nodes)
        edge_context.update(error_traversal.edge_context)
        return error_traversal.next_nodes, edge_context

    def _optimize_single_target_parallel(
        self,
        *,
        state: TraversalState,
        next_nodes: list[str] | None,
        edge_context: dict[str, Any] | None,
    ) -> None:
        """Downgrade trivial single-target parallel edges to linear routing."""
        if not (state.parallel_detected and next_nodes and len(next_nodes) == 1 and edge_context):
            return

        has_complex_settings = False
        parallel_edges = edge_context.get(PARALLEL_EXECUTION_EDGES, [])
        for edge in parallel_edges:
            if getattr(edge, "timeout_seconds", None) or (isinstance(edge, dict) and edge.get("timeout_seconds")):
                has_complex_settings = True
                break

        has_merge = edge_context.get(PARALLEL_MERGE_TARGET) or edge_context.get(MERGE_NODE_FALLBACK)
        if has_complex_settings or has_merge:
            return

        logger.info(
            "[GraphExecutor] Optimizing single-target parallel edge '%s' -> '%s' to Linear execution",
            state.current_node_id,
            next_nodes[0],
        )
        state.parallel_detected = False
        if PARALLEL_EXECUTION_EDGES in edge_context:
            del edge_context[PARALLEL_EXECUTION_EDGES]

    def _should_route_parallel(self, edge_context: dict[str, Any] | None) -> bool:
        """Decide whether next routing should execute a parallel block."""
        return bool(edge_context and PARALLEL_EXECUTION_EDGES in edge_context)

    async def _route_parallel_next(
        self,
        *,
        ctx: ExecutionContext,
        state: TraversalState,
        edge_context: dict[str, Any],
        next_nodes: list[str] | None,
        nodes: dict[str, Any],
        processor_map: dict[str, Any],
        context_builder: Any,
        processor_runner: Any,
        execution_log_service: Any,
        incoming_counts: dict[str, int],
        incoming_sources: dict[str, Any],
        graph_analyzer: Any,
        emit_visual_event: Any,
    ) -> AsyncGenerator[Any, None]:
        """Route through parallel block executor."""
        logger.debug("[GraphExecutor] Switching to _process_parallel_block from Node '%s'", state.current_node_id)
        async for event in self._process_parallel_block(
            ctx=ctx,
            edge_context=edge_context,
            next_nodes=next_nodes,
            state=state,
            nodes=nodes,
            processor_map=processor_map,
            context_builder=context_builder,
            processor_runner=processor_runner,
            execution_log_service=execution_log_service,
            incoming_counts=incoming_counts,
            incoming_sources=incoming_sources,
            graph_analyzer=graph_analyzer,
            emit_visual_event=emit_visual_event,
        ):
            yield event

        if not state.current_node_id and state.await_ready_queue:
            state.current_node_id = self._select_next_and_queue_rest(
                [],
                state.await_ready_queue,
                state.executed_nodes,
            )

    def _route_linear_next(
        self,
        *,
        state: TraversalState,
        next_nodes: list[str] | None,
    ) -> None:
        """Route through standard linear/selective queue selection."""
        filtered_next_nodes = self._filter_already_executed(next_nodes, state.executed_nodes)
        state.current_node_id = self._select_next_and_queue_rest(
            filtered_next_nodes,
            state.await_ready_queue,
            state.executed_nodes,
        )

    async def _route_parallel_or_linear_next(
        self,
        *,
        ctx: ExecutionContext,
        state: TraversalState,
        edge_context: dict[str, Any] | None,
        next_nodes: list[str] | None,
        nodes: dict[str, Any],
        processor_map: dict[str, Any],
        context_builder: Any,
        processor_runner: Any,
        execution_log_service: Any,
        incoming_counts: dict[str, int],
        incoming_sources: dict[str, Any],
        graph_analyzer: Any,
        emit_visual_event: Any,
    ) -> AsyncGenerator[Any, None]:
        """Route to parallel block when required, otherwise linear selection."""
        if self._should_route_parallel(edge_context):
            async for event in self._route_parallel_next(
                ctx=ctx,
                state=state,
                edge_context=edge_context,
                next_nodes=next_nodes,
                nodes=nodes,
                processor_map=processor_map,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=execution_log_service,
                incoming_counts=incoming_counts,
                incoming_sources=incoming_sources,
                graph_analyzer=graph_analyzer,
                emit_visual_event=emit_visual_event,
            ):
                yield event
            return

        self._route_linear_next(
            state=state,
            next_nodes=next_nodes,
        )
