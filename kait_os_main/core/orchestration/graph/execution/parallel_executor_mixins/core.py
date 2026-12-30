from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID


from kait_os_main.core.execution.semantic_durable_ledger import (
    JOURNAL_EVENT_TYPE_PARALLEL_GROUP_START,
)
from kait_os_main.core.runtime.ports.execution import append_execution_journal_event_isolated

from ...events import event as evt
from ...execution_context import ExecutionContext, ParallelSource
from ..context_types import BranchResult
from ..parallel_policy import ParallelExecutionPolicy
from ..state_persistence import init_parallel_saga_state

logger = logging.getLogger(__name__)


async def _append_parallel_group_start_barrier(
    *,
    ctx: ExecutionContext,
    group_id: str,
    node_ids: list[str],
    merge_node: str | None,
    parallel_source: ParallelSource | None,
) -> None:
    raw_execution_id = str(ctx.execution_id or "").strip()
    if not raw_execution_id:
        return
    try:
        execution_id = str(UUID(raw_execution_id))
    except ValueError:
        return
    try:
        await append_execution_journal_event_isolated(
            execution_id=execution_id,
            event_type=JOURNAL_EVENT_TYPE_PARALLEL_GROUP_START,
            source="graph_parallel_runtime",
            session_id=ctx.session_id,
            ai_instance_id=ctx.ai_instance_id,
            user_id=getattr(ctx.user, "id", None),
            turn_id=getattr(ctx, "turn_id", None),
            data={
                "group_id": group_id,
                "expected_nodes": list(node_ids),
                "expected_count": len(node_ids),
                "merge_node": merge_node,
                "parallel_source": parallel_source.value if parallel_source else "unknown",
                "step": ctx.current_step,
            },
            idempotency_key=f"parallel:{group_id}:start",
        )
    except Exception as exc:
        logger.warning(
            "[ParallelExecutor] Durable group start barrier append failed; continuing live execution: %s",
            exc,
            exc_info=True,
        )


class ParallelExecutorCoreMixin:
    """Top-level orchestration for parallel branch execution."""

    async def execute_parallel_nodes(
        self,
        *,
        node_ids: list[str],
        ctx: ExecutionContext,
        nodes: dict[str, Any],
        processor_map: dict[str, Any],
        edge_manager,
        context_builder,
        processor_runner,
        execution_log_service,
        incoming_counts: dict[str, int],
        incoming_sources: dict[str, set[str]],
        merge_node: str | None,
        build_edge_context,
        selective_metadata_provider,
        user,
        group_id: str | None = None,
        timeout_seconds: float | None = None,
        parallel_source: ParallelSource | None = None,
        policy: ParallelExecutionPolicy | None = None,
        db: Any = None,
        node_router: Any = None,
    ) -> AsyncGenerator[Any, None]:
        if not node_ids:
            yield []
            return

        execution_policy = policy or ParallelExecutionPolicy.build(
            timeout_seconds=timeout_seconds,
            continue_on_error=not self._cancel_on_error,
        )
        if timeout_seconds is not None and policy is not None and timeout_seconds != policy.timeout_seconds:
            raise ValueError("Conflicting parallel timeout_seconds and policy.timeout_seconds")

        source_label = parallel_source.value if parallel_source else "unknown"
        logger.info(
            "[ParallelExecutor] Scheduling %d parallel branch(es) towards merge '%s' "
            "(source=%s, mode=%s, timeout=%s, max_concurrent=%s)",
            len(node_ids),
            merge_node,
            source_label,
            execution_policy.mode.value,
            execution_policy.timeout_seconds,
            execution_policy.max_concurrent,
        )

        saga_group_id = self._init_parallel_saga(
            run_cache=ctx.cache_dict(),
            node_ids=node_ids,
            merge_node=merge_node,
            group_id=group_id,
        )
        await _append_parallel_group_start_barrier(
            ctx=ctx,
            group_id=saga_group_id,
            node_ids=node_ids,
            merge_node=merge_node,
            parallel_source=parallel_source,
        )
        yield evt.parallel_group_start(
            group_id=saga_group_id,
            expected_nodes=node_ids,
            step=ctx.current_step,
            execution_id=ctx.execution_id,
            sequence=ctx.next_sequence(),
        )

        event_queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        tasks: dict[str, asyncio.Task] = {}
        branch_results: dict[str, BranchResult] = {}
        self._create_branch_tasks(
            node_ids=node_ids,
            ctx=ctx,
            tasks=tasks,
            event_queue=event_queue,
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
            group_id=saga_group_id,
            parallel_source=parallel_source,
            policy=execution_policy,
            node_router=node_router,
            db=db,
        )

        event_stream = self._run_parallel_event_loop(
            tasks=tasks,
            event_queue=event_queue,
            branch_results=branch_results,
            ctx=ctx,
            saga_group_id=saga_group_id,
            policy=execution_policy,
            start_time=time.time(),
        )
        try:
            async for event in event_stream:
                yield event

            self._log_parallel_summary(branch_results=branch_results)
            yield self._build_extended_results(branch_results=branch_results)
        finally:
            await event_stream.aclose()
            unfinished = {task for task in tasks.values() if not task.done()}
            self._cancel_task_set(unfinished)
            if unfinished:
                await asyncio.gather(*unfinished, return_exceptions=True)

    @staticmethod
    def _init_parallel_saga(
        *,
        run_cache: dict[str, Any],
        node_ids: list[str],
        merge_node: str | None,
        group_id: str | None,
    ) -> str:
        saga_group_id = group_id or f"parallel_{id(node_ids)}"
        init_parallel_saga_state(
            run_cache=run_cache,
            group_id=saga_group_id,
            expected_branches=node_ids,
            merge_node=merge_node,
        )
        return saga_group_id
