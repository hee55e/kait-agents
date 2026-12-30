from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.core.common.events import event as evt

from kait_os_main.core.execution.semantic_durable_ledger import (
    JOURNAL_EVENT_TYPE_PARALLEL_GROUP_TERMINAL,
)
from kait_os_main.core.orchestration.graph.execution.context_types import BranchStatus
from kait_os_main.core.runtime.ports.execution import append_execution_journal_event_isolated
from kait_os_main.core.orchestration.graph.execution.context_keys import (
    MERGE_NODE_FALLBACK,
    PARALLEL_EXECUTION_EDGES,
    PARALLEL_MERGE_TARGET,
)
from kait_os_main.core.orchestration.graph.execution.parallel_policy import ParallelExecutionPolicy
from kait_os_main.core.orchestration.graph.execution.state_merger import StateMerger
from kait_os_main.core.orchestration.graph.execution_context import ParallelSource

logger = logging.getLogger(__name__)


def _parallel_terminal_count(branch_results: list[Any], status: BranchStatus) -> int:
    return sum(1 for _, _, result in branch_results if result.get("status") == status)


async def _append_parallel_group_terminal_barrier(
    *,
    ctx,
    group_id: str,
    branch_results: list[Any],
    merge_node: str | None,
    policy: ParallelExecutionPolicy,
    merge_applied: bool,
    terminal_reason: str,
) -> None:
    raw_execution_id = str(ctx.execution_id or "").strip()
    if not raw_execution_id:
        return
    try:
        execution_id = str(UUID(raw_execution_id))
    except ValueError:
        return
    data = {
        "group_id": group_id,
        "expected_count": len(branch_results),
        "terminal_count": len(branch_results),
        "completed_count": _parallel_terminal_count(branch_results, BranchStatus.COMPLETED),
        "suspended_count": _parallel_terminal_count(branch_results, BranchStatus.SUSPENDED),
        "failed_count": _parallel_terminal_count(branch_results, BranchStatus.FAILED),
        "cancelled_count": _parallel_terminal_count(branch_results, BranchStatus.CANCELLED),
        "merge_node": merge_node,
        "merge_applied": merge_applied,
        "parallel_source": ParallelSource.EDGE.value,
        "aggregation_mode": policy.mode.value,
        "terminal_reason": terminal_reason,
        "selected_branch_id": next(
            (
                result.get("branch_id")
                for _, _, result in branch_results
                if result.get("selected") is True
            ),
            None,
        ),
        "step": ctx.current_step,
    }
    try:
        await append_execution_journal_event_isolated(
            execution_id=execution_id,
            event_type=JOURNAL_EVENT_TYPE_PARALLEL_GROUP_TERMINAL,
            source="graph_parallel_runtime",
            session_id=ctx.session_id,
            ai_instance_id=ctx.ai_instance_id,
            user_id=getattr(ctx.user, "id", None),
            turn_id=getattr(ctx, "turn_id", None),
            data=data,
            idempotency_key=f"parallel:{group_id}:terminal",
        )
    except Exception as exc:
        logger.warning(
            "[GraphExecutor] Durable group terminal barrier append failed; continuing live execution: %s",
            exc,
            exc_info=True,
        )


class GraphExecutorParallelMixin:
    """병렬 블록 처리 책임."""

    async def _process_parallel_block(
        self,
        ctx,
        edge_context: dict[str, Any],
        next_nodes: list[str],
        state,
        nodes: dict[str, Any],
        processor_map: dict[str, Any],
        context_builder,
        processor_runner,
        execution_log_service,
        incoming_counts: dict[str, int],
        incoming_sources: dict[str, Any],
        graph_analyzer,
        emit_visual_event,
    ) -> AsyncGenerator[Any, None]:
        parallel_edges = edge_context.get(PARALLEL_EXECUTION_EDGES, [])
        merge_node = edge_context.get(PARALLEL_MERGE_TARGET) or edge_context.get(MERGE_NODE_FALLBACK)
        group_id = str(uuid4())

        logger.info(
            "[GraphExecutor] Starting parallel execution for nodes: %s (merge=%s)",
            next_nodes,
            merge_node,
        )

        base_exec_len = len(ctx.executed_processors)
        base_log_len = len(ctx.accumulated_logs)
        policy = ParallelExecutionPolicy.from_edges(parallel_edges)

        branch_results = []
        async for event_or_result in self.parallel_executor.execute_parallel_nodes(
            node_ids=next_nodes,
            ctx=ctx,
            nodes=nodes,
            processor_map=processor_map,
            edge_manager=self.edge_manager,
            context_builder=context_builder,
            processor_runner=processor_runner,
            execution_log_service=execution_log_service,
            incoming_counts=incoming_counts,
            incoming_sources=incoming_sources,
            merge_node=merge_node,
            build_edge_context=self._build_edge_context,
            selective_metadata_provider=self._collect_selective_metadata,
            user=ctx.user,
            group_id=group_id,
            policy=policy,
            parallel_source=ParallelSource.EDGE,
            node_router=self._build_node_router_for_context(ctx),
        ):
            if isinstance(event_or_result, list):
                branch_results = event_or_result
            else:
                yield event_or_result

        merged_pairs, detected_merge_targets, newly_executed = StateMerger.merge_parallel_branches(
            main_ctx=ctx,
            state=state,
            branch_results=branch_results,
            base_exec_len=base_exec_len,
            base_log_len=base_log_len,
        )

        contributors = [
            result for _, _, result in branch_results if StateMerger.branch_contributes(result)
        ]
        failed_results = [
            result for _, _, result in branch_results if result.get("status") == BranchStatus.FAILED
        ]
        selected_failure = any(result.get("selected") is True for result in failed_results)
        group_failed = (
            selected_failure
            or (bool(failed_results) and not policy.continue_on_error)
            or (bool(branch_results) and not contributors)
        )
        terminal_reason = "failed" if group_failed else "completed"

        async for await_event in self._record_parallel_completion_events(ctx, state, newly_executed):
            yield await_event

        merge_applied = False
        if not group_failed:
            merge_node = StateMerger.prepare_merge_node(
                main_ctx=ctx,
                merged_pairs=merged_pairs,
                merge_node=merge_node,
                detected_merge_targets=detected_merge_targets,
            )
            self._update_main_context_after_parallel(ctx, merged_pairs, merge_node, graph_analyzer)
            merge_applied = bool(contributors)

        await _append_parallel_group_terminal_barrier(
            ctx=ctx,
            group_id=group_id,
            branch_results=branch_results,
            merge_node=merge_node,
            policy=policy,
            merge_applied=merge_applied,
            terminal_reason=terminal_reason,
        )

        if group_failed:
            errors = [str(result.get("error") or result.get("status")) for result in failed_results]
            raise RuntimeError("Parallel execution failed: " + "; ".join(errors or ["no contributing branch result"]))

        yield evt.parallel_execution_complete(
            nodes=next_nodes,
            results_count=len(contributors),
            merge_node=merge_node,
            group_id=group_id,
            step=ctx.current_step,
            execution_id=ctx.execution_id,
            sequence=ctx.next_sequence(),
        )
        state.current_node_id = merge_node

    async def _record_parallel_completion_events(
        self,
        ctx,
        state,
        newly_executed: list[str],
    ) -> AsyncGenerator[Any, None]:
        logger.debug("[GraphExecutor] Newly executed in branches (from StateMerger): %s", newly_executed)
        for node_id in newly_executed:
            output = ctx.get_node_output(node_id)
            newly_ready, await_events = await self._record_node_completion(
                ctx,
                node_id,
                output,
                state.await_ready_queue,
                state.executed_nodes,
            )
            if newly_ready:
                logger.info("[GraphExecutor] Node '%s' completion triggered newly ready nodes: %s", node_id, newly_ready)
            state.add_ready_nodes(newly_ready)
            for await_event in await_events:
                yield await_event
        logger.debug("[GraphExecutor] Parallel block finished. Current await_ready_queue: %s", state.await_ready_queue)

    def _update_main_context_after_parallel(
        self,
        ctx,
        merged_pairs: list[Any],
        merge_node: str | None,
        graph_analyzer,
    ) -> None:
        if merged_pairs:
            merged_output = self.parallel_executor.merge_parallel_results(merged_pairs)
            ctx.update_current_input(merged_output)
            if merge_node:
                ctx.total_steps = ctx.current_step + graph_analyzer.count_processors_in_path(merge_node)
