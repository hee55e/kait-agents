from __future__ import annotations

import asyncio
import logging
from typing import Any

from ...execution_context import ExecutionContext
from ..context_types import BranchResult, BranchStatus
from ..parallel_policy import ParallelExecutionPolicy

from ..parallel_capacity import parallel_capacity_slot
from ..state_merger import StateMerger

logger = logging.getLogger(__name__)


class ParallelExecutorBranchMixin:
    """Branch task preparation and per-branch execution helpers."""

    def _create_branch_tasks(
        self,
        *,
        node_ids: list[str],
        ctx: ExecutionContext,
        tasks: dict[str, asyncio.Task],
        event_queue: asyncio.Queue[tuple[str, Any]],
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
        group_id: str,
        parallel_source: Any,
        policy: ParallelExecutionPolicy,
        db: Any = None,
        node_router: Any = None,
    ) -> None:
        expected_nodes_set = set(node_ids)
        group_semaphore = asyncio.Semaphore(policy.max_concurrent) if policy.max_concurrent else None
        logger.info(
            "🚀 [ParallelExecutor] Starting parallel group '%s' with %d branches: %s",
            group_id,
            len(node_ids),
            node_ids,
        )
        for index, node_id in enumerate(node_ids):
            branch_id = f"branch_{index}_{node_id}"
            branch_ctx = self._build_branch_context(
                parent_ctx=ctx,
                node_id=node_id,
                group_id=group_id,
                expected_nodes_set=expected_nodes_set,
                parallel_source=parallel_source,
            )
            logger.debug(
                "   ├── Branch '%s' (ID: %s) prepared. Context ID: %s",
                node_id,
                branch_id,
                id(branch_ctx),
            )
            tasks[branch_id] = asyncio.create_task(
                self._run_branch(
                    node_id=node_id,
                    branch_id=branch_id,
                    branch_ctx=branch_ctx,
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
                    branch_semaphore=group_semaphore,
                    db=db,
                    node_router=node_router,
                )
            )

    @staticmethod
    def _build_branch_context(
        *,
        parent_ctx: ExecutionContext,
        node_id: str,
        group_id: str,
        expected_nodes_set: set[str],
        parallel_source: Any,
    ) -> ExecutionContext:
        branch_ctx = StateMerger.fork_branch(parent_ctx)
        branch_ctx.current_node_id = node_id
        branch_ctx.parallel_group_id = group_id
        branch_ctx.parallel_expected_nodes = expected_nodes_set
        branch_ctx.parallel_source = parallel_source
        return branch_ctx

    async def _run_branch(
        self,
        *,
        node_id: str,
        branch_id: str,
        branch_ctx: ExecutionContext,
        event_queue: asyncio.Queue[tuple[str, Any]],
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
        branch_semaphore: asyncio.Semaphore | None = None,
        db: Any = None,
        node_router: Any = None,
    ) -> BranchResult:
        kwargs = {
            "node_id": node_id,
            "branch_id": branch_id,
            "branch_ctx": branch_ctx,
            "event_queue": event_queue,
            "merge_node": merge_node,
            "nodes": nodes,
            "processor_map": processor_map,
            "edge_manager": edge_manager,
            "context_builder": context_builder,
            "processor_runner": processor_runner,
            "execution_log_service": execution_log_service,
            "incoming_counts": incoming_counts,
            "incoming_sources": incoming_sources,
            "build_edge_context": build_edge_context,
            "selective_metadata_provider": selective_metadata_provider,
            "user": user,
            "node_router": node_router,
            "db": db,
        }
        if branch_semaphore:
            async with branch_semaphore:
                return await self._execute_branch_with_global_capacity(kwargs=kwargs)
        return await self._execute_branch_with_global_capacity(kwargs=kwargs)

    async def _execute_branch_with_global_capacity(self, *, kwargs: dict[str, Any]) -> BranchResult:
        async with parallel_capacity_slot(self._parallel_semaphore):
            return await self._execute_branch_once(**kwargs)

    async def _execute_branch_once(
        self,
        *,
        node_id: str,
        branch_id: str,
        branch_ctx: ExecutionContext,
        event_queue: asyncio.Queue[tuple[str, Any]],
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
        db: Any = None,
        node_router: Any = None,
    ) -> BranchResult:
        collected_events: list[Any] = []
        branch_stream = self._branch_runner.run_branch_path(
            start_node_id=node_id,
            ctx=branch_ctx,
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
            db=db if self.unit_of_work is None else None,
            node_router=node_router,
        )
        try:
            async for event in branch_stream:
                result = self._extract_branch_result_if_present(
                    event=event,
                    node_id=node_id,
                    branch_id=branch_id,
                    branch_ctx=branch_ctx,
                    collected_events=collected_events,
                )
                if result is not None:
                    logger.info(
                        "[ParallelExecutor] Branch '%s' (%s) finished with status: %s",
                        node_id,
                        branch_id,
                        result.get("status"),
                    )
                    return result

                collected_events.append(event)
                await event_queue.put(("event", event))

            return self._build_completed_result(
                node_id=node_id,
                branch_id=branch_id,
                branch_ctx=branch_ctx,
                collected_events=collected_events,
            )
        except asyncio.CancelledError:
            logger.info("[ParallelExecutor] Branch '%s' (%s) was cancelled", node_id, branch_id)
            return self._build_cancelled_result(
                node_id=node_id,
                branch_id=branch_id,
                branch_ctx=branch_ctx,
                collected_events=collected_events,
            )
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"
            logger.error("[ParallelExecutor] Branch '%s' (%s) failed: %s", node_id, branch_id, error_msg)
            return self._build_failed_result(
                node_id=node_id,
                branch_id=branch_id,
                branch_ctx=branch_ctx,
                collected_events=collected_events,
                error=error_msg,
            )

        finally:
            close_stream = getattr(branch_stream, "aclose", None)
            if callable(close_stream):
                await close_stream()

    def _extract_branch_result_if_present(
        self,
        *,
        event: Any,
        node_id: str,
        branch_id: str,
        branch_ctx: ExecutionContext,
        collected_events: list[Any],
    ) -> BranchResult | None:
        if not isinstance(event, dict):
            return None

        if "_internal_branch_result" in event:
            result: BranchResult = event["_internal_branch_result"]
            result["events"] = collected_events
            result["branch_context"] = branch_ctx
            result["branch_id"] = branch_id
            return result

        if "_internal_branch_context" in event:
            return self._build_completed_result(
                node_id=node_id,
                branch_id=branch_id,
                branch_ctx=branch_ctx,
                collected_events=collected_events,
            )
        return None

    @staticmethod
    def _build_completed_result(
        *,
        node_id: str,
        branch_id: str,
        branch_ctx: ExecutionContext,
        collected_events: list[Any],
    ) -> BranchResult:
        return BranchResult(
            status=BranchStatus.COMPLETED,
            node_id=node_id,
            output=None,
            events=collected_events,
            branch_context=branch_ctx,
            branch_id=branch_id,
            executed_node_ids=[],
            node_outputs={},
        )

    @staticmethod
    def _build_cancelled_result(
        *,
        node_id: str,
        branch_id: str,
        branch_ctx: ExecutionContext,
        collected_events: list[Any],
    ) -> BranchResult:
        return BranchResult(
            status=BranchStatus.CANCELLED,
            node_id=node_id,
            events=collected_events,
            branch_context=branch_ctx,
            branch_id=branch_id,
            executed_node_ids=[],
            node_outputs={},
        )

    @staticmethod
    def _build_failed_result(
        *,
        node_id: str,
        branch_id: str,
        branch_ctx: ExecutionContext,
        collected_events: list[Any],
        error: str,
    ) -> BranchResult:
        return BranchResult(
            status=BranchStatus.FAILED,
            node_id=node_id,
            error=error,
            events=collected_events,
            branch_context=branch_ctx,
            branch_id=branch_id,
            executed_node_ids=[],
            node_outputs={},
        )
