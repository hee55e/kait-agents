from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from typing import Any, cast

from ...events import event as evt
from ...execution_context import ExecutionContext
from ..context_keys import (
    CYCLIC_EDGE_TRAVERSED,
    MERGE_NODE_FALLBACK,
    PARALLEL_EXECUTION_EDGES,
    PARALLEL_MERGE_TARGET,
    SELECTIVE_EDGE_TRAVERSED,
)
from ..context_types import BranchResult, BranchStatus, CyclicEdgeTraversed, SelectiveEdgeTraversed
from ..edge_traversal import iter_edge_traversal_events, resolve_next_nodes
from ..errors import NodeErrorInfo, build_node_error_event
from ..parallel_policy import ParallelExecutionPolicy

logger = logging.getLogger(__name__)


class BranchRunnerTransitionMixin:
    """Post-node traversal and branching transition helpers."""

    async def _stream_post_node_transition(
        self,
        *,
        current_node_id: str, node_data: dict[str, Any], ctx: ExecutionContext, merge_node: str | None,
        processor: Any, edge_manager: Any, build_edge_context: Any, emit_visual_event: Any,
        executed_nodes: set[str], collected_ready_nodes: list[str], visit_count: dict[str, int],
        nodes: dict[str, Any], processor_map: dict[str, Any], context_builder: Any,
        processor_runner: Any, execution_log_service: Any, incoming_counts: dict[str, int],
        incoming_sources: dict[str, set[str]], selective_metadata_provider: Any, user: Any, db: Any,
        checkpoint_before_traverse: bool, emit_error_event_on_failure: bool, parallel_log_message: str,
        node_router: Any = None,
    ) -> AsyncGenerator[Any, None]:
        traversal = await self._resolve_branch_traversal(
            current_node_id=current_node_id,
            node_data=node_data,
            ctx=ctx,
            processor=processor,
            edge_manager=edge_manager,
            build_edge_context=build_edge_context,
            executed_nodes=executed_nodes,
            visit_count=visit_count,
            checkpoint_before_traverse=checkpoint_before_traverse,
            emit_error_event_on_failure=emit_error_event_on_failure,
        )
        async for event in self._emit_traversal_meta_events(
            traversal=traversal,
            ctx=ctx,
            processor=processor,
            executed_nodes=executed_nodes,
            visit_count=visit_count,
        ):
            yield event
        suspended_payload = self._build_suspended_payload_if_needed(
            traversal=traversal,
            ctx=ctx,
            current_node_id=current_node_id,
            executed_nodes=executed_nodes,
            collected_ready_nodes=collected_ready_nodes,
        )
        if suspended_payload:
            yield suspended_payload
            return

        next_nodes = traversal.next_nodes
        if node_data.get("is_terminal") and next_nodes:
            logger.info(
                "[BranchRunner] Node '%s' marked terminal but edges found; continuing via edges: %s",
                current_node_id,
                next_nodes,
            )

        for visual_event in iter_edge_traversal_events(
            source_node_id=current_node_id,
            next_nodes=next_nodes,
            emit_visual_event=emit_visual_event,
            skip_interrupt=False,
        ):
            yield visual_event

        if self._should_run_parallel_block(traversal=traversal, next_nodes=next_nodes):
            async for event in self._stream_nested_parallel_transition(
                current_node_id=current_node_id,
                next_nodes=next_nodes,
                traversal=traversal,
                ctx=ctx,
                merge_node=merge_node,
                nodes=nodes,
                processor_map=processor_map,
                edge_manager=edge_manager,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=execution_log_service,
                incoming_counts=incoming_counts,
                incoming_sources=incoming_sources,
                build_edge_context=build_edge_context,
                selective_metadata_provider=selective_metadata_provider,
                user=user,
                db=db,
                executed_nodes=executed_nodes,
                collected_ready_nodes=collected_ready_nodes,
                parallel_log_message=parallel_log_message,
                node_router=node_router,
            ):
                yield event
            return

        next_node = next_nodes[0] if next_nodes else None
        detected_merge = self._detect_merge_target(
            current_node_id=current_node_id,
            next_node=next_node,
            merge_node=merge_node,
            incoming_counts=incoming_counts,
            incoming_sources=incoming_sources,
        )
        if detected_merge:
            ctx.current_node_id = detected_merge
            ctx._pending_merge_target = detected_merge
            yield {"_internal_break_branch": True}
            return

        yield {"_internal_next_node": next_node}

    def _build_suspended_payload_if_needed(
        self,
        *,
        traversal: Any,
        ctx: ExecutionContext,
        current_node_id: str,
        executed_nodes: set[str],
        collected_ready_nodes: list[str],
    ) -> dict[str, Any] | None:
        if not traversal.is_suspended:
            return None
        self._sync_branch_progress_cache(ctx, executed_nodes, collected_ready_nodes)
        return self._build_suspended_payload(
            ctx=ctx,
            current_node_id=current_node_id,
            suspended_at=traversal.suspended_at,
            awaiting_sources=traversal.awaiting_sources,
            collected_ready_nodes=collected_ready_nodes,
        )

    async def _resolve_branch_traversal(
        self,
        *,
        current_node_id: str,
        node_data: dict[str, Any],
        ctx: ExecutionContext,
        processor: Any,
        edge_manager: Any,
        build_edge_context: Any,
        executed_nodes: set[str],
        visit_count: dict[str, int],
        checkpoint_before_traverse: bool,
        emit_error_event_on_failure: bool,
    ):
        if not edge_manager:
            raise ValueError("EdgeManager is not initialized.")

        if checkpoint_before_traverse:
            self._sync_traversal_progress_cache(
                ctx,
                executed_nodes=executed_nodes,
                visit_count=visit_count,
            )

        step = ctx.current_step
        edge_context = self._build_branch_edge_context(
            build_edge_context=build_edge_context,
            ctx=ctx,
            current_node_id=current_node_id,
            step=step,
            processor=processor,
        )
        try:
            return await resolve_next_nodes(
                edge_manager=edge_manager,
                current_node_id=current_node_id,
                edge_context=edge_context,
            )
        except Exception as exc:
            logger.error(
                "[GraphExecutor] Failed to evaluate edges for node %s in branch: %s",
                current_node_id,
                exc,
            )
            if not emit_error_event_on_failure:
                raise
            error_info = NodeErrorInfo.from_exception(current_node_id, step, exc)
            raise BranchTraversalError(
                build_node_error_event(
                    error_info,
                    processor_name=self._get_proc_attr(processor, "name"),
                )
            ) from exc

    @staticmethod
    def _build_branch_edge_context(
        *,
        build_edge_context: Any,
        ctx: ExecutionContext,
        current_node_id: str,
        step: int,
        processor: Any,
    ) -> dict[str, Any]:
        if processor is None:
            return build_edge_context(ctx, current_node_id, step)
        return build_edge_context(ctx, current_node_id, step, processor=processor)

    async def _emit_traversal_meta_events(
        self,
        *,
        traversal: Any,
        ctx: ExecutionContext,
        processor: Any,
        executed_nodes: set[str],
        visit_count: dict[str, int],
    ) -> AsyncGenerator[Any, None]:
        if SELECTIVE_EDGE_TRAVERSED in traversal.edge_context:
            selective_info = cast(SelectiveEdgeTraversed, traversal.edge_context[SELECTIVE_EDGE_TRAVERSED])
            yield evt.selective_route_chosen(
                selected_options=selective_info.get("selected_options", []),
                targets=selective_info.get("targets", []),
                step=ctx.current_step,
                processor_name=self._get_proc_attr(processor, "name"),
            )

        if CYCLIC_EDGE_TRAVERSED in traversal.edge_context:
            cyclic_info = cast(CyclicEdgeTraversed, traversal.edge_context[CYCLIC_EDGE_TRAVERSED])
            yield evt.loop_iteration(
                iteration=cyclic_info.get("iteration", 0),
                max_iterations=cyclic_info.get("max_iterations"),
                targets=cyclic_info.get("targets", []),
                step=ctx.current_step,
                processor_name=self._get_proc_attr(processor, "name"),
            )
            from ..cyclic_utils import allow_cyclic_revisit

            reset_nodes = allow_cyclic_revisit(ctx, executed_nodes, cyclic_info)
            for node_id in reset_nodes:
                visit_count.pop(node_id, None)

    @staticmethod
    def _build_suspended_payload(
        *,
        ctx: ExecutionContext,
        current_node_id: str,
        suspended_at: str | None,
        awaiting_sources: list[str],
        collected_ready_nodes: list[str],
    ) -> dict[str, Any]:
        return {
            "_internal_branch_result": BranchResult(
                status=BranchStatus.SUSPENDED,
                node_id=current_node_id,
                suspended_at=suspended_at,
                awaiting_sources=awaiting_sources,
                events=[],
                ready_nodes=list(set(collected_ready_nodes)),
            ),
            "_internal_branch_context": ctx,
        }

    def _should_run_parallel_block(self, *, traversal: Any, next_nodes: list[str]) -> bool:
        should_run_parallel = traversal.parallel_detected
        if not should_run_parallel or len(next_nodes) != 1:
            return should_run_parallel

        edge_ctx = traversal.edge_context or {}
        parallel_edges = edge_ctx.get(PARALLEL_EXECUTION_EDGES, [])
        has_complex = self._has_complex_parallel_edge(parallel_edges)
        has_merge = edge_ctx.get(PARALLEL_MERGE_TARGET) or edge_ctx.get(MERGE_NODE_FALLBACK)

        if has_complex or has_merge:
            return True

        if PARALLEL_EXECUTION_EDGES in edge_ctx:
            del edge_ctx[PARALLEL_EXECUTION_EDGES]
        return False

    @staticmethod
    def _has_complex_parallel_edge(parallel_edges: list[Any]) -> bool:
        return ParallelExecutionPolicy.from_edges(parallel_edges) != ParallelExecutionPolicy()

    async def _stream_nested_parallel_transition(
        self,
        *,
        current_node_id: str,
        next_nodes: list[str],
        traversal: Any,
        ctx: ExecutionContext,
        merge_node: str | None,
        nodes: dict[str, Any],
        processor_map: dict[str, Any],
        edge_manager: Any,
        context_builder: Any,
        processor_runner: Any,
        execution_log_service: Any,
        incoming_counts: dict[str, int],
        incoming_sources: dict[str, set[str]],
        build_edge_context: Any,
        selective_metadata_provider: Any,
        user: Any,
        db: Any,
        executed_nodes: set[str],
        collected_ready_nodes: list[str],
        parallel_log_message: str,
        node_router: Any = None,
    ) -> AsyncGenerator[Any, None]:
        edge_ctx = traversal.edge_context or {}
        nested_merge = edge_ctx.get(PARALLEL_MERGE_TARGET) or edge_ctx.get(MERGE_NODE_FALLBACK)
        policy = ParallelExecutionPolicy.from_edges(edge_ctx.get(PARALLEL_EXECUTION_EDGES, []))
        logger.info(parallel_log_message, current_node_id, next_nodes)

        sub_results = await self._execute_nested_parallel(
            next_nodes=next_nodes,
            ctx=ctx,
            merge_node=nested_merge,
            nodes=nodes,
            processor_map=processor_map,
            edge_manager=edge_manager,
            context_builder=context_builder,
            processor_runner=processor_runner,
            execution_log_service=execution_log_service,
            incoming_counts=incoming_counts,
            incoming_sources=incoming_sources,
            build_edge_context=build_edge_context,
            selective_metadata_provider=selective_metadata_provider,
            user=user,
            db=db,
            policy=policy,
            node_router=node_router,
        )
        for event in sub_results.get("events", []):
            yield event

        await self._merge_nested_parallel_results(
            sub_results_list=sub_results.get("results", []),
            ctx=ctx,
            executed_nodes=executed_nodes,
            collected_ready_nodes=collected_ready_nodes,
            merge_node=nested_merge,
        )
        if nested_merge:
            yield {"_internal_next_node": nested_merge}
            return
        yield {"_internal_next_node": None}

    @staticmethod
    def _detect_merge_target(
        *,
        current_node_id: str,
        next_node: str | None,
        merge_node: str | None,
        incoming_counts: dict[str, int],
        incoming_sources: dict[str, set[str]],
    ) -> str | None:
        if merge_node and next_node == merge_node:
            return merge_node
        if not next_node or merge_node:
            return None
        if incoming_counts.get(next_node, 0) <= 1:
            return None
        if current_node_id not in incoming_sources.get(next_node, set()):
            return None
        return next_node


class BranchTraversalError(RuntimeError):
    """Wrapper used to bubble a prebuilt traversal error event."""

    def __init__(self, error_event: Any):
        super().__init__("branch traversal failed")
        self.error_event = error_event
