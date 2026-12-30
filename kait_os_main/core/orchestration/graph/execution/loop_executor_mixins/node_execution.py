from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from typing import Any, cast

from kait_os_main.core.common.enums import EdgeType, NodeType
from kait_os_main.core.connector_profiles.runtime_contract import (
    CONNECTOR_PROFILE_EXECUTION_SNAPSHOT_KEY,
)
from kait_os_main.core.runtime.service_ports import (
    project_connector_profile_execution_view,
)

from ...events import event as evt
from ...execution_context import ExecutionContext
from ...internal_events import InternalEventType
from ..context_keys import CYCLIC_EDGE_TRAVERSED, RUN_CACHE_PROCESSOR_ID, SELECTIVE_EDGE_TRAVERSED
from ..context_types import CyclicEdgeTraversed, SelectiveEdgeTraversed
from ..edge_traversal import iter_edge_traversal_events
from ..traversal_state import TraversalState

logger = logging.getLogger(__name__)


class GraphLoopExecutorNodeExecutionMixin:
    """Node execution and post-routing event emission helpers."""

    async def _execute_single_node(
        self,
        ctx: ExecutionContext,
        state: TraversalState,
        node_data: dict[str, Any],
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
        """Execute current node and route to the next target(s)."""
        node_id = state.current_node_id
        processor_id, processor = self._resolve_processor_for_node(node_data=node_data, processor_map=processor_map)
        self._log_auto_detected_node_type(node_data=node_data, node_id=node_id, processor_id=processor_id)

        if not self._is_node_executable(node_data=node_data, processor=processor):
            async for event in self._handle_post_stream_flow(
                ctx=ctx,
                state=state,
                node_data=node_data,
                node_id=node_id,
                processor=None,
                nodes=nodes,
                processor_map=processor_map,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=execution_log_service,
                emit_visual_event=emit_visual_event,
                incoming_counts=incoming_counts,
                incoming_sources=incoming_sources,
                graph_analyzer=graph_analyzer,
                interrupt_req=False,
                execution_error=None,
            ):
                yield event
            return

        if processor:
            self._setup_processor_runtime_context(
                ctx=ctx,
                node_data=node_data,
                processor_id=processor_id,
                node_id=node_id,
            )
            yield self._build_processor_start_event(
                ctx=ctx,
                state=state,
                processor=processor,
                node_data=node_data,
            )
            logger.info(
                "[GraphExecutor] Node '%s' -> Processor '%s'",
                node_id,
                self._get_proc_attr(processor, "name"),
            )

        selective_edge_info, selective_options = self._collect_selective_metadata_if_needed(
            ctx=ctx,
            processor=processor,
        )
        control_state: dict[str, Any] = {
            "redirect_node": None,
            "interrupt_req": False,
            "execution_error": None,
        }
        async for event in self._execute_node_stream_with_control(
            ctx=ctx,
            state=state,
            node_data=node_data,
            emit_visual_event=emit_visual_event,
            context_builder=context_builder,
            processor_runner=processor_runner,
            execution_log_service=execution_log_service,
            processor=processor,
            selective_edge_info=selective_edge_info,
            selective_options=selective_options,
            control_state=control_state,
        ):
            yield event

        redirect_node = control_state.get("redirect_node")
        interrupt_req = bool(control_state.get("interrupt_req"))
        execution_error = cast(Exception | None, control_state.get("execution_error"))

        if redirect_node:
            state.current_node_id = redirect_node
            yield InternalEventType.LOOP_CONTINUE
            return

        async for event in self._handle_post_stream_flow(
            ctx=ctx,
            state=state,
            node_data=node_data,
            node_id=node_id,
            processor=processor,
            nodes=nodes,
            processor_map=processor_map,
            context_builder=context_builder,
            processor_runner=processor_runner,
            execution_log_service=execution_log_service,
            emit_visual_event=emit_visual_event,
            incoming_counts=incoming_counts,
            incoming_sources=incoming_sources,
            graph_analyzer=graph_analyzer,
            interrupt_req=interrupt_req,
            execution_error=execution_error,
        ):
            yield event

    async def _handle_post_stream_flow(
        self,
        *,
        ctx: ExecutionContext,
        state: TraversalState,
        node_data: dict[str, Any],
        node_id: str,
        processor: Any,
        nodes: dict[str, Any],
        processor_map: dict[str, Any],
        context_builder: Any,
        processor_runner: Any,
        execution_log_service: Any,
        emit_visual_event: Any,
        incoming_counts: dict[str, int],
        incoming_sources: dict[str, Any],
        graph_analyzer: Any,
        interrupt_req: bool,
        execution_error: Exception | None,
    ) -> AsyncGenerator[Any, None]:
        next_nodes, edge_context, traversal, routing_events = await self._resolve_post_execution_routing(
            ctx=ctx,
            state=state,
            processor=processor,
            interrupt_req=interrupt_req,
            execution_error=execution_error,
        )
        for routing_event in routing_events:
            yield routing_event

        self._log_parallel_detected_if_needed(state=state, next_nodes=next_nodes)
        async for event in self._emit_post_routing_events(
            ctx=ctx,
            state=state,
            processor=processor,
            edge_context=edge_context,
            traversal=traversal,
            next_nodes=next_nodes,
            emit_visual_event=emit_visual_event,
        ):
            yield event
        async for event in self._route_parallel_or_linear_next(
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

        interrupt_events, should_return = await self._handle_interrupt_after_routing(
            ctx=ctx,
            state=state,
            edge_context=edge_context,
        )
        for event in interrupt_events:
            yield event
        if should_return:
            return

        next_node = state.current_node_id
        async for event in self._emit_branch_events_if_needed(
            ctx=ctx,
            state=state,
            node_data=node_data,
            node_id=node_id,
            next_node=next_node,
            processor=processor,
            nodes=nodes,
            processor_map=processor_map,
            graph_analyzer=graph_analyzer,
        ):
            yield event

    @staticmethod
    def _resolve_processor_for_node(
        *,
        node_data: dict[str, Any],
        processor_map: dict[str, Any],
    ) -> tuple[Any | None, Any | None]:
        processor_id = node_data.get("processor_id")
        processor = processor_map.get(str(processor_id)) if processor_id else None
        return processor_id, processor

    def _log_auto_detected_node_type(
        self,
        *,
        node_data: dict[str, Any],
        node_id: str,
        processor_id: Any,
    ) -> None:
        from ...node_types import resolve_node_type

        raw_type = str(node_data.get("type") or "").strip().lower()
        if raw_type or processor_id:
            return

        node_type = resolve_node_type(node_data)
        if node_type == NodeType.TOOL:
            logger.debug("[GraphExecutor] Auto-detected node type '%s' for %s", NodeType.TOOL.value, node_id)
        elif node_type == NodeType.LLM:
            logger.debug("[GraphExecutor] Auto-detected node type '%s' for %s", NodeType.LLM.value, node_id)

    def _is_node_executable(self, *, node_data: dict[str, Any], processor: Any | None) -> bool:
        return bool(processor) or self.node_router.can_handle(node_data)

    def _setup_processor_runtime_context(
        self,
        *,
        ctx: ExecutionContext,
        node_data: dict[str, Any],
        processor_id: Any,
        node_id: str,
    ) -> None:
        ctx.set_cache(RUN_CACHE_PROCESSOR_ID, str(processor_id))
        from kait_os_main.tools.tool_context import update_tool_execution_context

        updates: dict[str, Any] = {
            "processor_id": str(processor_id),
            "node_id": node_id,
            "node_config": node_data.get("config") or node_data,
            "current_input": ctx.current_input,
        }
        snapshot = ctx.get_cache(CONNECTOR_PROFILE_EXECUTION_SNAPSHOT_KEY)
        if snapshot is not None:
            updates.update(
                project_connector_profile_execution_view(
                    snapshot,
                    processor_id=processor_id,
                    node_id=node_id,
                )
            )
        update_tool_execution_context(updates)

    def _build_processor_start_event(
        self,
        *,
        ctx: ExecutionContext,
        state: TraversalState,
        processor: Any,
        node_data: dict[str, Any],
    ):
        explicit_terminal = node_data.get("is_terminal")
        if explicit_terminal is None:
            explicit_terminal = node_data.get("isTerminal")

        is_terminal = (
            bool(explicit_terminal)
            if explicit_terminal is not None
            else (ctx.current_step + 1 == ctx.total_steps)
        )
        return evt.processor_start(
            step=ctx.current_step + 1,
            name=self._get_proc_attr(processor, "name"),
            description=self._get_proc_attr(processor, "description"),
            is_terminal=is_terminal,
            node_id=state.current_node_id,
            processor_type=self._get_proc_attr(processor, "processor_type", "unknown"),
            sequence=ctx.next_sequence(),
        )

    def _collect_selective_metadata_if_needed(self, *, ctx: ExecutionContext, processor: Any | None) -> tuple[Any, Any]:
        if processor:
            return self._collect_selective_metadata(ctx)
        return None, None

    async def _execute_node_stream_with_control(
        self,
        *,
        ctx: ExecutionContext,
        state: TraversalState,
        node_data: dict[str, Any],
        emit_visual_event: Any,
        context_builder: Any,
        processor_runner: Any,
        execution_log_service: Any,
        processor: Any,
        selective_edge_info: Any,
        selective_options: Any,
        control_state: dict[str, Any],
    ) -> AsyncGenerator[Any, None]:
        """Run node stream and emit events immediately while tracking control signals."""
        control_state.setdefault("redirect_node", None)
        control_state.setdefault("interrupt_req", False)
        control_state.setdefault("execution_error", None)

        try:
            async for event in self._execute_node_stream(
                current_node_id=state.current_node_id,
                node_data=node_data,
                ctx=ctx,
                emit_visual_event=emit_visual_event,
                state=state,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=execution_log_service,
                processor=processor,
                selective_edge_info=selective_edge_info,
                selective_options=selective_options,
            ):
                route_type, route_payload = self._consume_node_stream_event(event)
                if route_type == "redirect":
                    control_state["redirect_node"] = route_payload
                    continue
                if route_type == EdgeType.INTERRUPT.value:
                    control_state["interrupt_req"] = True
                    continue
                yield route_payload
        except Exception as exc:
            control_state["execution_error"] = exc
            logger.error("[GraphExecutor] Execution failed at node '%s': %s", state.current_node_id, exc)

    def _log_parallel_detected_if_needed(self, *, state: TraversalState, next_nodes: list[str] | None) -> None:
        if not state.parallel_detected:
            return
        logger.info(
            "🔀 [GraphExecutor] PARALLEL DETECTED from Node '%s': %d targets",
            state.current_node_id,
            len(next_nodes) if next_nodes else 0,
        )

    async def _emit_post_routing_events(
        self,
        *,
        ctx: ExecutionContext,
        state: TraversalState,
        processor: Any,
        edge_context: dict[str, Any] | None,
        traversal: Any,
        next_nodes: list[str] | None,
        emit_visual_event: Any,
    ) -> AsyncGenerator[Any, None]:
        """Emit routing metadata events and visual edge traversal events."""
        if edge_context and SELECTIVE_EDGE_TRAVERSED in edge_context:
            selective_info = cast(SelectiveEdgeTraversed, edge_context[SELECTIVE_EDGE_TRAVERSED])
            yield evt.selective_route_chosen(
                selected_options=selective_info.get("selected_options", []),
                targets=selective_info.get("targets", []),
                step=ctx.current_step,
                processor_name=self._get_proc_attr(processor, "name"),
            )

        if edge_context and CYCLIC_EDGE_TRAVERSED in edge_context:
            cyclic_info = cast(CyclicEdgeTraversed, edge_context[CYCLIC_EDGE_TRAVERSED])
            yield evt.loop_iteration(
                iteration=cyclic_info.get("iteration", 0),
                max_iterations=cyclic_info.get("max_iterations"),
                targets=cyclic_info.get("targets", []),
                step=ctx.current_step,
                processor_name=self._get_proc_attr(processor, "name"),
            )
            reset_nodes = self._allow_cyclic_revisit(ctx, state.executed_nodes, cyclic_info)
            for node_id in reset_nodes:
                state.visit_count.pop(node_id, None)

        visual_next_nodes = self._build_visual_next_nodes(
            state=state,
            traversal=traversal,
            next_nodes=next_nodes,
        )
        if visual_next_nodes:
            for visual_event in iter_edge_traversal_events(
                source_node_id=state.current_node_id,
                next_nodes=visual_next_nodes,
                emit_visual_event=emit_visual_event,
                step=ctx.current_step,
            ):
                yield visual_event

        if not next_nodes and not state.await_ready_queue and state.suspended_await_nodes:
            logger.warning("[GraphExecutor] No next nodes and suspended nodes exist: %s", state.suspended_await_nodes)

    @staticmethod
    def _build_visual_next_nodes(
        *,
        state: TraversalState,
        traversal: Any,
        next_nodes: list[str] | None,
    ) -> list[str]:
        visual_next_nodes = list(next_nodes) if next_nodes else []
        if traversal and traversal.is_suspended and traversal.suspended_at:
            if traversal.suspended_at not in visual_next_nodes:
                visual_next_nodes.append(traversal.suspended_at)
                logger.debug(
                    "[GraphExecutor] Visualizing suspended edge: %s -> %s (awaiting: %s)",
                    state.current_node_id,
                    traversal.suspended_at,
                    traversal.awaiting_sources,
                )
        return visual_next_nodes

    async def _emit_branch_events_if_needed(
        self,
        *,
        ctx: ExecutionContext,
        state: TraversalState,
        node_data: dict[str, Any],
        node_id: str,
        next_node: str | None,
        processor: Any,
        nodes: dict[str, Any],
        processor_map: dict[str, Any],
        graph_analyzer: Any,
    ) -> AsyncGenerator[Any, None]:
        """Emit branch/conditional events and update traversal pointer."""
        # Routing already advanced state.current_node_id to the destination.
        source_node_id = node_id
        default_next_node = None
        edge_index = getattr(graph_analyzer, "edge_index", {})
        if isinstance(edge_index, dict):
            default_targets = edge_index.get(source_node_id) or []
            if default_targets:
                default_next_node = default_targets[0]

        if next_node and next_node != default_next_node:
            logger.info("[EdgeManager] Route change: %s -> %s", source_node_id, next_node)

        if next_node != default_next_node:
            logger.info("[Routing] Branch: %s -> %s", source_node_id, next_node)
            to_processor_name = None
            if next_node:
                new_path_count = graph_analyzer.count_processors_in_path(next_node)
                ctx.total_steps = ctx.current_step + new_path_count
                logger.info("[IF-THEN] Recalculated total_steps: %s", ctx.total_steps)
                next_node_data = nodes.get(next_node, {})
                next_processor_id = next_node_data.get("processor_id")
                if next_processor_id:
                    next_processor = processor_map.get(str(next_processor_id))
                    if next_processor:
                        to_processor_name = self._get_proc_attr(next_processor, "name")

            yield evt.conditional_branch(
                from_node=source_node_id,
                to_node=next_node,
                processor_name=self._get_proc_attr(processor, "name"),
                to_processor=to_processor_name,
                condition_met=True,
                new_total_steps=ctx.total_steps,
                current_step=ctx.current_step,
            )

        if node_data and state.last_executed_node_id != node_id:
            state.last_executed_node_id = node_id
        state.current_node_id = next_node
