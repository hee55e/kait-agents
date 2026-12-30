from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from typing import Any

from ...events import event as evt
from ...execution_context import ExecutionContext
from ..errors import NodeErrorInfo, build_node_error_event
from .transition import BranchTraversalError

logger = logging.getLogger(__name__)


class BranchRunnerIterationMixin:
    """Per-node execution iteration helpers for BranchRunner."""

    async def _stream_node_iteration(
        self,
        *,
        current_node_id: str,
        node_data: dict[str, Any],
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
        emit_visual_event: Any,
        executed_nodes: set[str],
        collected_ready_nodes: list[str],
        completed_node_ids: set[str],
        visit_count: dict[str, int],
        node_router: Any = None,
    ) -> AsyncGenerator[Any, None]:
        processor_id = node_data.get("processor_id")
        if not processor_id:
            async for event in self._stream_node_without_processor(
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
            ):
                yield event
            return

        async for event in self._stream_node_with_processor(
            current_node_id=current_node_id,
            node_data=node_data,
            processor_id=processor_id,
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
        ):
            yield event

    async def _stream_node_without_processor(
        self,
        *,
        current_node_id: str,
        node_data: dict[str, Any],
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
        emit_visual_event: Any,
        executed_nodes: set[str],
        collected_ready_nodes: list[str],
        completed_node_ids: set[str],
        visit_count: dict[str, int],
        node_router: Any = None,
    ) -> AsyncGenerator[Any, None]:
        active_node_router = self._resolve_node_router(node_router)
        if not active_node_router.can_handle(node_data):
            try:
                async for event in self._stream_post_node_transition(
                    current_node_id=current_node_id,
                    node_data=node_data,
                    ctx=ctx,
                    merge_node=merge_node,
                    processor=None,
                    edge_manager=edge_manager,
                    build_edge_context=build_edge_context,
                    emit_visual_event=emit_visual_event,
                    executed_nodes=executed_nodes,
                    collected_ready_nodes=collected_ready_nodes,
                    visit_count=visit_count,
                    nodes=nodes,
                    processor_map=processor_map,
                    context_builder=context_builder,
                    processor_runner=processor_runner,
                    execution_log_service=execution_log_service,
                    incoming_counts=incoming_counts,
                    incoming_sources=incoming_sources,
                    selective_metadata_provider=selective_metadata_provider,
                    user=user,
                    db=db,
                    checkpoint_before_traverse=False,
                    emit_error_event_on_failure=False,
                    parallel_log_message="[BranchRunner] Nested parallel at glue node %s -> %s. Spawning sub-branches.",
                    node_router=active_node_router,
                ):
                    yield event
            except BranchTraversalError as exc:
                yield exc.error_event
                raise
            return

        redirect_node = None
        async for event in self._execute_robust_node(
            current_node_id=current_node_id,
            node_data=node_data,
            ctx=ctx,
            emit_visual_event=emit_visual_event,
            executed_nodes=executed_nodes,
            collected_ready_nodes=collected_ready_nodes,
            completed_node_ids=completed_node_ids,
            edge_manager=edge_manager,
            db=db,
            unit_of_work=self.unit_of_work,
            user=user,
            context_builder=context_builder,
            processor_runner=processor_runner,
            execution_log_service=execution_log_service,
            node_router=active_node_router,
        ):
            if isinstance(event, dict) and "_internal_redirect" in event:
                redirect_node = event["_internal_redirect"]
                continue
            yield event

        if redirect_node:
            yield {"_internal_next_node": redirect_node}
            return

        try:
            async for event in self._stream_post_node_transition(
                current_node_id=current_node_id,
                node_data=node_data,
                ctx=ctx,
                merge_node=merge_node,
                processor=None,
                edge_manager=edge_manager,
                build_edge_context=build_edge_context,
                emit_visual_event=emit_visual_event,
                executed_nodes=executed_nodes,
                collected_ready_nodes=collected_ready_nodes,
                visit_count=visit_count,
                nodes=nodes,
                processor_map=processor_map,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=execution_log_service,
                incoming_counts=incoming_counts,
                incoming_sources=incoming_sources,
                selective_metadata_provider=selective_metadata_provider,
                user=user,
                db=db,
                checkpoint_before_traverse=False,
                emit_error_event_on_failure=False,
                parallel_log_message="[BranchRunner] Nested parallel at glue node %s -> %s. Spawning sub-branches.",
                node_router=active_node_router,
            ):
                yield event
        except BranchTraversalError as exc:
            yield exc.error_event
            raise

    async def _stream_node_with_processor(
        self,
        *,
        current_node_id: str, node_data: dict[str, Any], processor_id: Any,
        ctx: ExecutionContext, merge_node: str | None,
        nodes: dict[str, Any], processor_map: dict[str, Any], edge_manager: Any,
        context_builder: Any, processor_runner: Any, execution_log_service: Any,
        incoming_counts: dict[str, int], incoming_sources: dict[str, set[str]],
        build_edge_context: Any, selective_metadata_provider: Any, user: Any,
        db: Any, emit_visual_event: Any, executed_nodes: set[str],
        collected_ready_nodes: list[str], visit_count: dict[str, int],
        completed_node_ids: set[str],
        node_router: Any = None,
    ) -> AsyncGenerator[Any, None]:
        processor = processor_map.get(str(processor_id))
        if not processor:
            async for event in self._raise_missing_processor(
                current_node_id=current_node_id,
                processor_id=processor_id,
                ctx=ctx,
                emit_visual_event=emit_visual_event,
            ):
                yield event

        step = ctx.increment_step()
        selective_edge_info, selective_options = selective_metadata_provider(ctx)
        explicit_terminal = node_data.get("is_terminal")
        if explicit_terminal is None:
            explicit_terminal = node_data.get("isTerminal")
        yield evt.processor_start(
            step=step,
            name=self._get_proc_attr(processor, "name"),
            description=self._get_proc_attr(processor, "description"),
            is_terminal=bool(explicit_terminal) if explicit_terminal is not None else (step == ctx.total_steps),
            node_id=current_node_id,
            processor_type=self._get_proc_attr(processor, "processor_type", "unknown"),
            sequence=ctx.next_sequence(),
        )

        redirect_node = None
        async for event in self._execute_robust_node(
            current_node_id=current_node_id,
            node_data=node_data,
            ctx=ctx,
            emit_visual_event=emit_visual_event,
            executed_nodes=executed_nodes,
            collected_ready_nodes=collected_ready_nodes,
            completed_node_ids=completed_node_ids,
            edge_manager=edge_manager,
            processor=processor,
            selective_edge_info=selective_edge_info,
            selective_options=selective_options,
            db=db,
            unit_of_work=self.unit_of_work,
            user=user,
            context_builder=context_builder,
            processor_runner=processor_runner,
            execution_log_service=execution_log_service,
            node_router=node_router,
        ):
            if isinstance(event, dict) and "_internal_redirect" in event:
                redirect_node = event["_internal_redirect"]
                continue
            yield event

        if redirect_node:
            yield {"_internal_next_node": redirect_node}
            return

        try:
            async for event in self._stream_post_node_transition(
                current_node_id=current_node_id,
                node_data=node_data,
                ctx=ctx,
                merge_node=merge_node,
                processor=processor,
                edge_manager=edge_manager,
                build_edge_context=build_edge_context,
                emit_visual_event=emit_visual_event,
                executed_nodes=executed_nodes,
                collected_ready_nodes=collected_ready_nodes,
                visit_count=visit_count,
                nodes=nodes,
                processor_map=processor_map,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=execution_log_service,
                incoming_counts=incoming_counts,
                incoming_sources=incoming_sources,
                selective_metadata_provider=selective_metadata_provider,
                user=user,
                db=db,
                checkpoint_before_traverse=True,
                emit_error_event_on_failure=True,
                parallel_log_message="[BranchRunner] Nested parallel execution at %s -> %s. Spawning sub-branches.",
                node_router=node_router,
            ):
                yield event
        except BranchTraversalError as exc:
            yield exc.error_event
            raise

    async def _raise_missing_processor(
        self,
        *,
        current_node_id: str,
        processor_id: Any,
        ctx: ExecutionContext,
        emit_visual_event: Any,
    ) -> AsyncGenerator[Any, None]:
        message = f"Processor {processor_id} not found for node {current_node_id}"
        logger.error("[GraphExecutor] %s", message)
        visual_event = emit_visual_event(evt.graph_node_update(node_id=current_node_id, status="failed"))
        if visual_event:
            yield self._inject_parallel_metadata_if_needed(
                visual_event=visual_event,
                ctx=ctx,
                current_node_id=current_node_id,
            )

        error_info = NodeErrorInfo.from_message(
            current_node_id,
            ctx.current_step,
            message,
            error_type="MissingProcessorError",
        )
        yield build_node_error_event(error_info)
        raise ValueError(message)

    async def _consume_iteration_stream(
        self,
        stream: AsyncGenerator[Any, None],
    ) -> tuple[str | None, bool, bool, list[Any]]:
        next_node: str | None = None
        should_break = False
        should_return = False
        drained_events: list[Any] = []

        async for event in stream:
            if isinstance(event, dict) and "_internal_branch_result" in event:
                drained_events.append(event)
                should_return = True
                continue
            if isinstance(event, dict) and "_internal_break_branch" in event:
                should_break = True
                if "_internal_next_node" in event:
                    next_node = event["_internal_next_node"]
                continue
            if isinstance(event, dict) and "_internal_next_node" in event:
                next_node = event["_internal_next_node"]
                continue
            drained_events.append(event)

        return next_node, should_break, should_return, drained_events
