from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from typing import Any

from kait_os_main.core.orchestration.graph.signals import INTERRUPT_SIGNAL

from ...events import event as evt
from ...execution_context import ExecutionContext
from ..context_keys import EXECUTED_NODES
from ..context_types import BranchResult, BranchStatus
from ..errors import NodeErrorInfo, build_node_error_event
from ..visual_events import build_visual_event_emitter
from kait_os_main.core.runtime.service_ports import get_shared_event_publisher

logger = logging.getLogger(__name__)


class BranchRunnerExecutionMixin:
    """Main branch path loop orchestration."""

    async def run_branch_path(
        self,
        *,
        start_node_id: str, ctx: ExecutionContext, merge_node: str | None,
        nodes: dict[str, Any], processor_map: dict[str, Any], edge_manager: Any,
        context_builder: Any, processor_runner: Any, execution_log_service: Any,
        incoming_counts: dict[str, int], incoming_sources: dict[str, set[str]],
        build_edge_context: Any, selective_metadata_provider: Any, user: Any,
        db: Any = None,
        node_router: Any = None,
    ) -> AsyncGenerator[Any, None]:
        current_node_id = start_node_id
        ctx.current_node_id = current_node_id
        emit_visual_event = self._build_emit_visual_event(ctx)
        collected_ready_nodes: list[str] = []
        executed_nodes: set[str] = set(ctx.get_cache(EXECUTED_NODES, []))
        completed_node_ids: set[str] = set()
        visit_count: dict[str, int] = {}
        last_executed_node_id: str | None = None

        while current_node_id and not ctx.is_max_steps_reached():
            ctx.current_node_id = current_node_id
            if merge_node and current_node_id == merge_node:
                break

            interruption = self._build_interrupt_result(
                current_node_id=current_node_id,
                ctx=ctx,
                executed_nodes=executed_nodes,
                collected_ready_nodes=collected_ready_nodes,
            )
            if interruption:
                yield self._attach_branch_provenance(
                    interruption,
                    ctx=ctx,
                    completed_node_ids=completed_node_ids,
                )
                return

            self._increment_and_validate_visit(visit_count, current_node_id)
            self._clear_parallel_scope_if_needed(ctx, current_node_id)
            node_data = nodes.get(current_node_id)

            await_suspend = self._build_await_suspended_result(
                current_node_id=current_node_id,
                ctx=ctx,
                executed_nodes=executed_nodes,
                collected_ready_nodes=collected_ready_nodes,
            )
            if await_suspend:
                yield self._attach_branch_provenance(
                    await_suspend,
                    ctx=ctx,
                    completed_node_ids=completed_node_ids,
                )
                return

            if not node_data:
                async for event in self._raise_missing_node(current_node_id=current_node_id, ctx=ctx):
                    yield event

            visual_event = emit_visual_event(evt.graph_node_update(node_id=current_node_id, status="running"))
            if visual_event:
                yield self._inject_parallel_metadata_if_needed(
                    visual_event=visual_event,
                    ctx=ctx,
                    current_node_id=current_node_id,
                )

            stream = self._stream_node_iteration(
                current_node_id=current_node_id,
                node_data=node_data,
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
                emit_visual_event=emit_visual_event,
                executed_nodes=executed_nodes,
                collected_ready_nodes=collected_ready_nodes,
                completed_node_ids=completed_node_ids,
                visit_count=visit_count,
                node_router=node_router,
            )

            executed_node_id = current_node_id
            current_node_id, should_break, should_return, drained_events = await self._consume_iteration_stream(stream)
            last_executed_node_id = executed_node_id
            for event in drained_events:
                yield self._attach_branch_provenance(
                    event,
                    ctx=ctx,
                    completed_node_ids=completed_node_ids,
                )
            if should_return:
                return
            if should_break:
                break

        if current_node_id and ctx.is_max_steps_reached() and current_node_id != merge_node:
            self._sync_branch_progress_cache(ctx, executed_nodes, collected_ready_nodes)
            yield self._attach_branch_provenance(
                {
                    "_internal_branch_result": BranchResult(
                        status=BranchStatus.FAILED,
                        node_id=current_node_id,
                        error=f"Branch execution stopped: maximum step limit ({ctx.max_steps}) reached.",
                        events=[],
                        ready_nodes=list(set(collected_ready_nodes)),
                    ),
                    "_internal_branch_context": ctx,
                },
                ctx=ctx,
                completed_node_ids=completed_node_ids,
            )
            return

        self._sync_branch_progress_cache(ctx, executed_nodes, collected_ready_nodes)
        result_node_id = last_executed_node_id or start_node_id
        node_outputs = ctx.get_node_outputs()
        result_output = (
            node_outputs[result_node_id]
            if result_node_id in node_outputs
            else ctx.get_last_output()
        )
        yield self._attach_branch_provenance(
            {
                "_internal_branch_result": BranchResult(
                    status=BranchStatus.COMPLETED,
                    node_id=result_node_id,
                    output=result_output,
                    events=[],
                    ready_nodes=list(set(collected_ready_nodes)),
                ),
                "_internal_branch_context": ctx,
            },
            ctx=ctx,
            completed_node_ids=completed_node_ids,
        )

    def _build_emit_visual_event(self, ctx: ExecutionContext):
        execution_id_str = str(getattr(ctx, "execution_id", "") or "") or None
        # Visual events are fire-and-forget and frequent. A per-publish EventChannel
        # opened/closed one Redis connection each; that churn exhausted local socket
        # buffers (WinError 10055). Use the shared publisher so the connection is
        # reused instead of recreated.
        event_bus_factory = get_shared_event_publisher if execution_id_str else None
        return build_visual_event_emitter(
            event_bus_factory=event_bus_factory,
            execution_id=execution_id_str,
            logger=logger,
            source="BranchRunner",
        )

    def _build_interrupt_result(
        self,
        *,
        current_node_id: str,
        ctx: ExecutionContext,
        executed_nodes: set[str],
        collected_ready_nodes: list[str],
    ) -> dict[str, Any] | None:
        if current_node_id != INTERRUPT_SIGNAL:
            return None

        logger.info("[BranchRunner] Interrupt signal received in branch")
        self._sync_branch_progress_cache(ctx, executed_nodes, collected_ready_nodes)
        return {
            "_internal_branch_result": BranchResult(
                status=BranchStatus.SUSPENDED,
                node_id="interrupt_signal",
                suspended_at="interrupt",
                awaiting_sources=[],
                events=[],
                ready_nodes=list(set(collected_ready_nodes)),
            ),
            "_internal_branch_context": ctx,
        }

    @staticmethod
    def _increment_and_validate_visit(visit_count: dict[str, int], current_node_id: str) -> None:
        emergency_max_visits = 100
        visit_count[current_node_id] = visit_count.get(current_node_id, 0) + 1
        if visit_count[current_node_id] <= emergency_max_visits:
            return

        error_msg = (
            f"Branch execution stopped: Node '{current_node_id}' visited {emergency_max_visits} times."
        )
        logger.error("[BranchRunner] %s", error_msg)
        raise ValueError(error_msg)

    @staticmethod
    def _clear_parallel_scope_if_needed(ctx: ExecutionContext, current_node_id: str) -> None:
        if not ctx.parallel_group_id or not ctx.parallel_expected_nodes:
            return
        if current_node_id in ctx.parallel_expected_nodes:
            return

        source_label = ctx.parallel_source.value if ctx.parallel_source else "unknown"
        logger.debug(
            "[BranchRunner] Node '%s' not in parallel expected nodes %s (source=%s), clearing group context",
            current_node_id,
            ctx.parallel_expected_nodes,
            source_label,
        )
        ctx.parallel_group_id = None
        ctx.parallel_expected_nodes = None
        ctx.parallel_source = None

    def _build_await_suspended_result(
        self,
        *,
        current_node_id: str,
        ctx: ExecutionContext,
        executed_nodes: set[str],
        collected_ready_nodes: list[str],
    ) -> dict[str, Any] | None:
        if not current_node_id or not ctx.has_await_dependencies(current_node_id):
            return None
        if ctx.are_await_dependencies_satisfied(current_node_id):
            merged_input = ctx.get_await_merged_input(current_node_id)
            ctx.update_current_input(merged_input)
            logger.info("[BranchRunner] Await: Merged inputs for node '%s'", current_node_id)
            return None

        logger.info(
            "[BranchRunner] Await: Branch node '%s' has unsatisfied dependencies, yielding SUSPENDED.",
            current_node_id,
        )
        self._sync_branch_progress_cache(ctx, executed_nodes, collected_ready_nodes)
        return {
            "_internal_branch_result": BranchResult(
                status=BranchStatus.SUSPENDED,
                node_id=current_node_id,
                suspended_at="await_dependency",
                awaiting_sources=ctx.get_unmet_dependencies(current_node_id),
                events=[],
                ready_nodes=list(set(collected_ready_nodes)),
            ),
            "_internal_branch_context": ctx,
        }

    async def _raise_missing_node(
        self,
        *,
        current_node_id: str,
        ctx: ExecutionContext,
    ) -> AsyncGenerator[Any, None]:
        message = f"Node data missing for {current_node_id}"
        logger.error("[GraphExecutor] %s", message)
        error_info = NodeErrorInfo.from_message(
            current_node_id,
            ctx.current_step,
            message,
            error_type="MissingNodeError",
        )
        yield build_node_error_event(error_info)
        raise ValueError(message)

    def _inject_parallel_metadata_if_needed(
        self,
        *,
        visual_event: Any,
        ctx: ExecutionContext,
        current_node_id: str,
    ) -> Any:
        if not ctx.parallel_group_id:
            return visual_event
        return self._inject_parallel_metadata(
            visual_event,
            group_id=ctx.parallel_group_id,
            node_id=current_node_id,
        )
