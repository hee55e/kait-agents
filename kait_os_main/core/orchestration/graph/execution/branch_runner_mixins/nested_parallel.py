from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import uuid4

from ...events import event as evt
from ...execution_context import ExecutionContext, ParallelSource
from ..context_keys import AWAIT_RECEIVED, AWAIT_READY_QUEUE, EXECUTED_NODES
from ..context_types import BranchResult, BranchStatus
from ..parallel_policy import ParallelExecutionPolicy

from ..parallel_capacity import suspend_parallel_capacity_while_awaiting
from ..state_merger import StateMerger

logger = logging.getLogger(__name__)


class BranchRunnerNestedParallelMixin:
    """Nested parallel execution and merge helpers."""

    async def _merge_nested_parallel_results(
        self,
        *,
        sub_results_list: list[dict[str, Any]],
        ctx: ExecutionContext,
        executed_nodes: set[str],
        collected_ready_nodes: list[str],
        merge_node: str | None = None,
    ) -> None:
        """Merge nested-branch contexts/results back into the parent branch context."""
        completed_sub_nodes: list[tuple[str, Any]] = []
        merged_pairs: list[tuple[str, Any]] = []

        for result in sub_results_list:
            if not isinstance(result, dict):
                continue
            branch_result = result.get("result")
            if not StateMerger.branch_contributes(branch_result):
                continue
            child_ctx = result.get("ctx")
            if not child_ctx:
                continue
            StateMerger.rejoin_boundary(ctx, child_ctx)
            branch_outputs = branch_result.get("node_outputs", {})
            branch_executed = branch_result.get("executed_node_ids", [])
            if isinstance(branch_executed, list) and isinstance(branch_outputs, dict):
                for node_id in branch_executed:
                    if not isinstance(node_id, str):
                        continue
                    executed_nodes.add(node_id)
                    output = branch_outputs.get(node_id)
                    completed_sub_nodes.append((node_id, output))
                    await ctx.set_node_output(node_id, output)
            self._merge_child_await_received(parent_ctx=ctx, child_ctx=child_ctx)
            self._merge_child_ready_queue(
                child_ctx=child_ctx,
                collected_ready_nodes=collected_ready_nodes,
                executed_nodes=executed_nodes,
            )
            pair = self._build_merge_pair(child_ctx, branch_result)
            if pair:
                merged_pairs.append(pair)

        self._merge_nested_current_input(ctx=ctx, merged_pairs=merged_pairs)
        self._collect_ready_nodes_from_branch_results(
            sub_results_list=sub_results_list,
            collected_ready_nodes=collected_ready_nodes,
            executed_nodes=executed_nodes,
        )
        await self._record_completed_sub_nodes(
            ctx=ctx,
            completed_sub_nodes=completed_sub_nodes,
            collected_ready_nodes=collected_ready_nodes,
            executed_nodes=executed_nodes,
        )
        ctx.set_cache(EXECUTED_NODES, list(executed_nodes))

    def _merge_child_await_received(
        self,
        *,
        parent_ctx: ExecutionContext,
        child_ctx: ExecutionContext,
    ) -> None:
        self._merge_explicit_await_received(parent_ctx=parent_ctx, child_ctx=child_ctx)
        self._merge_deprecated_await_received_cache(parent_ctx=parent_ctx, child_ctx=child_ctx)

    def _merge_explicit_await_received(
        self,
        *,
        parent_ctx: ExecutionContext,
        child_ctx: ExecutionContext,
    ) -> None:
        if not child_ctx.await_received:
            return

        for waiting_node, sources_dict in child_ctx.await_received.items():
            if waiting_node not in parent_ctx.await_received:
                parent_ctx.await_received[waiting_node] = {}
            parent_ctx.await_received[waiting_node].update(sources_dict)

    def _merge_deprecated_await_received_cache(
        self,
        *,
        parent_ctx: ExecutionContext,
        child_ctx: ExecutionContext,
    ) -> None:
        child_await_received = child_ctx.get_cache(AWAIT_RECEIVED)
        if not child_await_received:
            return

        parent_await_received = parent_ctx.get_cache(AWAIT_RECEIVED, {})
        for waiting_node, sources_dict in child_await_received.items():
            if waiting_node not in parent_await_received:
                parent_await_received[waiting_node] = {}
            parent_await_received[waiting_node].update(sources_dict)
        parent_ctx.set_cache(AWAIT_RECEIVED, parent_await_received)

    def _merge_child_ready_queue(
        self,
        *,
        child_ctx: ExecutionContext,
        collected_ready_nodes: list[str],
        executed_nodes: set[str],
    ) -> None:
        child_ready = child_ctx.get_cache(AWAIT_READY_QUEUE)
        if not isinstance(child_ready, list):
            return

        for ready_node in child_ready:
            self._append_ready_node(
                ready_node=ready_node,
                collected_ready_nodes=collected_ready_nodes,
                executed_nodes=executed_nodes,
            )

    @staticmethod
    def _build_merge_pair(
        child_ctx: ExecutionContext,
        branch_result: BranchResult | None,
    ) -> tuple[str, Any] | None:
        if not branch_result or branch_result.get("status") != BranchStatus.COMPLETED:
            return None
        last_node = branch_result.get("node_id") or child_ctx.current_node_id
        output = branch_result.get("output")
        if not last_node or output is None:
            return None
        return last_node, output

    def _merge_nested_current_input(
        self,
        *,
        ctx: ExecutionContext,
        merged_pairs: list[tuple[str, Any]],
    ) -> None:
        if not merged_pairs:
            return
        from ..parallel_executor import ParallelExecutor

        merged_output = ParallelExecutor.merge_parallel_results(merged_pairs)
        ctx.update_current_input(merged_output)
        logger.debug("[BranchRunner] Nested parallel output merged into parent context input")

    def _collect_ready_nodes_from_branch_results(
        self,
        *,
        sub_results_list: list[dict[str, Any]],
        collected_ready_nodes: list[str],
        executed_nodes: set[str],
    ) -> None:
        for result in sub_results_list:
            if not isinstance(result, dict):
                continue
            branch_res = result.get("result")
            if not StateMerger.branch_contributes(branch_res):
                continue
            ready_nodes = self._extract_ready_nodes(branch_res)
            for ready_node in ready_nodes:
                self._append_ready_node(
                    ready_node=ready_node,
                    collected_ready_nodes=collected_ready_nodes,
                    executed_nodes=executed_nodes,
                )

    @staticmethod
    def _extract_ready_nodes(branch_result: Any) -> list[str]:
        if isinstance(branch_result, dict):
            ready_nodes = branch_result.get("ready_nodes", [])
            return ready_nodes if isinstance(ready_nodes, list) else []
        if hasattr(branch_result, "ready_nodes"):
            ready_nodes = getattr(branch_result, "ready_nodes")
            return ready_nodes if isinstance(ready_nodes, list) else []
        return []

    @staticmethod
    def _append_ready_node(
        *,
        ready_node: str,
        collected_ready_nodes: list[str],
        executed_nodes: set[str],
    ) -> None:
        if ready_node in collected_ready_nodes or ready_node in executed_nodes:
            return
        collected_ready_nodes.append(ready_node)

    async def _record_completed_sub_nodes(
        self,
        *,
        ctx: ExecutionContext,
        completed_sub_nodes: list[tuple[str, Any]],
        collected_ready_nodes: list[str],
        executed_nodes: set[str],
    ) -> None:
        for node_id, output in completed_sub_nodes:
            completion_result = await ctx.record_await_completion(node_id, output)
            if completion_result.ready_nodes:
                logger.info(
                    "[BranchRunner] Nested parallel merge: Node '%s' triggered ready nodes: %s",
                    node_id,
                    completion_result.ready_nodes,
                )
            for ready_node in completion_result.ready_nodes:
                self._append_ready_node(
                    ready_node=ready_node,
                    collected_ready_nodes=collected_ready_nodes,
                    executed_nodes=executed_nodes,
                )

    async def _execute_nested_parallel(
        self,
        *,
        next_nodes: list[str],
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
        db: Any = None,
        node_router: Any = None,
        policy: ParallelExecutionPolicy | None = None,
    ) -> dict[str, Any]:
        """Execute nested parallel branches through the canonical parallel runtime."""
        group_id = str(uuid4())
        execution_policy = policy or ParallelExecutionPolicy()
        from ..parallel_executor import ParallelExecutor

        executor = ParallelExecutor(
            self,
            parallel_semaphore=self._parallel_semaphore,
            unit_of_work=self.unit_of_work,
        )
        all_events: list[Any] = []
        extended_results: list[tuple[str, ExecutionContext | None, BranchResult]] = []
        async with suspend_parallel_capacity_while_awaiting(self._parallel_semaphore):
            async for event_or_result in executor.execute_parallel_nodes(
                node_ids=next_nodes,
                ctx=ctx,
                nodes=nodes,
                processor_map=processor_map,
                edge_manager=edge_manager,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=execution_log_service,
                incoming_counts=incoming_counts,
                incoming_sources=incoming_sources,
                merge_node=merge_node,
                build_edge_context=build_edge_context,
                selective_metadata_provider=selective_metadata_provider,
                user=user,
                group_id=group_id,
                parallel_source=ParallelSource.NESTED,
                policy=execution_policy,
                db=db,
                node_router=node_router,
            ):
                if isinstance(event_or_result, list):
                    extended_results = event_or_result
                else:
                    all_events.append(event_or_result)

        valid_results = [
            {
                "ctx": branch_ctx,
                "events": list(branch_result.get("events") or []),
                "result": branch_result,
            }
            for _, branch_ctx, branch_result in extended_results
        ]
        contributors = [
            branch_result
            for _, _, branch_result in extended_results
            if StateMerger.branch_contributes(branch_result)
        ]
        failed_results = [
            branch_result
            for _, _, branch_result in extended_results
            if branch_result.get("status") == BranchStatus.FAILED
        ]
        selected_failure = any(result.get("selected") is True for result in failed_results)
        if (
            selected_failure
            or (failed_results and not execution_policy.continue_on_error)
            or (extended_results and not contributors)
        ):
            errors = [str(result.get("error") or result.get("status")) for result in failed_results]
            raise RuntimeError(
                "Nested parallel execution failed: "
                + "; ".join(errors or ["no contributing branch result"])
            )
        all_events.append(
            evt.parallel_execution_complete(
                nodes=next_nodes,
                results_count=len(contributors),
                merge_node=merge_node,
                group_id=group_id,
                step=ctx.current_step,
                execution_id=ctx.execution_id,
                sequence=ctx.next_sequence(),
            )
        )
        return {"events": all_events, "results": valid_results}

    async def _run_nested_sub_branches(
        self,
        *,
        next_nodes: list[str],
        ctx: ExecutionContext,
        merge_node: str | None,
        group_id: str,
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
    ) -> list[Any]:
        expected_nodes_set = set(next_nodes)
        tasks = [
            self._run_nested_sub_branch(
                node_id=node_id,
                branch_ctx=self._build_nested_branch_context(
                    parent_ctx=ctx,
                    node_id=node_id,
                    group_id=group_id,
                    expected_nodes_set=expected_nodes_set,
                ),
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
                node_router=node_router,
            )
            for node_id in next_nodes
        ]
        return await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    def _build_nested_branch_context(
        *,
        parent_ctx: ExecutionContext,
        node_id: str,
        group_id: str,
        expected_nodes_set: set[str],
    ) -> ExecutionContext:
        branch_ctx = StateMerger.fork_branch(parent_ctx)
        branch_ctx.current_node_id = node_id
        branch_ctx.parallel_group_id = group_id
        branch_ctx.parallel_expected_nodes = expected_nodes_set
        branch_ctx.parallel_source = ParallelSource.NESTED
        return branch_ctx

    async def _run_nested_sub_branch(
        self,
        *,
        node_id: str,
        branch_ctx: ExecutionContext,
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
    ) -> dict[str, Any]:
        if self._parallel_semaphore:
            async with self._parallel_semaphore:
                return await self._execute_nested_sub_branch(
                    node_id=node_id,
                    branch_ctx=branch_ctx,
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
                    node_router=node_router,
                )
        return await self._execute_nested_sub_branch(
            node_id=node_id,
            branch_ctx=branch_ctx,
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
            node_router=node_router,
        )

    async def _execute_nested_sub_branch(
        self,
        *,
        node_id: str,
        branch_ctx: ExecutionContext,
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
    ) -> dict[str, Any]:
        sub_events: list[Any] = []
        try:
            async for event in self.run_branch_path(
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
            ):
                if isinstance(event, dict) and "_internal_branch_result" in event:
                    result_obj = event["_internal_branch_result"]
                    ctx_obj = event.get("_internal_branch_context") or branch_ctx
                    return {
                        "ctx": ctx_obj,
                        "events": sub_events,
                        "result": result_obj,
                    }
                sub_events.append(event)

            return {"ctx": branch_ctx, "events": sub_events, "result": None}
        except Exception as exc:
            logger.error("[BranchRunner] Nested sub-branch '%s' failed: %s", node_id, exc)
            return {"ctx": None, "events": sub_events, "error": str(exc)}

    def _collect_nested_results(
        self,
        *,
        results: list[Any],
        base_events: list[Any],
    ) -> tuple[list[Any], list[dict[str, Any]]]:
        all_events = list(base_events)
        valid_results: list[dict[str, Any]] = []

        for result in results:
            if isinstance(result, Exception):
                logger.error("[BranchRunner] Nested parallel sub-branch exception: %s", result)
                continue
            if not isinstance(result, dict):
                continue
            all_events.extend(result.get("events", []))
            valid_results.append(result)

        return all_events, valid_results
