"""Graph loop executor facade."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .loop_executor_mixins import (
    GraphLoopExecutorAwaitInterruptMixin,
    GraphLoopExecutorCoreMixin,
    GraphLoopExecutorNodeExecutionMixin,
    GraphLoopExecutorRoutingMixin,
)


@dataclass(slots=True)
class GraphLoopExecutorCallbacks:
    """Callback bundle for GraphLoopExecutor composition."""

    get_proc_attr: Any
    save_checkpoint: Any
    build_edge_context: Any
    handle_node_error: Any
    emit_interrupt_event: Any
    collect_selective_metadata: Any
    execute_node_stream: Any
    process_parallel_block: Any
    record_node_completion: Any
    filter_already_executed: Any
    select_next_and_queue_rest: Any
    allow_cyclic_revisit: Any
    wait_for_idle_resume: Any


class GraphLoopExecutor(
    GraphLoopExecutorCoreMixin,
    GraphLoopExecutorNodeExecutionMixin,
    GraphLoopExecutorRoutingMixin,
    GraphLoopExecutorAwaitInterruptMixin,
):
    """Graph traversal loop runtime with callback-driven collaborators."""

    EMERGENCY_MAX_VISITS = 100

    @staticmethod
    async def _default_wait_for_idle_resume(**_kwargs) -> bool:
        return False

    def __init__(
        self,
        *,
        edge_manager,
        node_router,
        parallel_executor,
        checkpoint_manager,
        interrupt_manager,
        callbacks: GraphLoopExecutorCallbacks | None = None,
        get_proc_attr: Any | None = None,
        save_checkpoint: Any | None = None,
        build_edge_context: Any | None = None,
        handle_node_error: Any | None = None,
        emit_interrupt_event: Any | None = None,
        collect_selective_metadata: Any | None = None,
        execute_node_stream: Any | None = None,
        process_parallel_block: Any | None = None,
        record_node_completion: Any | None = None,
        filter_already_executed: Any | None = None,
        select_next_and_queue_rest: Any | None = None,
        allow_cyclic_revisit: Any | None = None,
        wait_for_idle_resume: Any | None = None,
    ):
        self.edge_manager = edge_manager
        self.node_router = node_router
        self.parallel_executor = parallel_executor
        self.checkpoint_manager = checkpoint_manager
        self.interrupt_manager = interrupt_manager

        if callbacks is None:
            if wait_for_idle_resume is None:
                wait_for_idle_resume = self._default_wait_for_idle_resume
            if any(
                callback is None
                for callback in (
                    get_proc_attr,
                    save_checkpoint,
                    build_edge_context,
                    handle_node_error,
                    emit_interrupt_event,
                    collect_selective_metadata,
                    execute_node_stream,
                    process_parallel_block,
                    record_node_completion,
                    filter_already_executed,
                    select_next_and_queue_rest,
                    allow_cyclic_revisit,
                )
            ):
                raise TypeError("GraphLoopExecutor requires callbacks bundle")
            callbacks = GraphLoopExecutorCallbacks(
                get_proc_attr=get_proc_attr,
                save_checkpoint=save_checkpoint,
                build_edge_context=build_edge_context,
                handle_node_error=handle_node_error,
                emit_interrupt_event=emit_interrupt_event,
                collect_selective_metadata=collect_selective_metadata,
                execute_node_stream=execute_node_stream,
                process_parallel_block=process_parallel_block,
                record_node_completion=record_node_completion,
                filter_already_executed=filter_already_executed,
                select_next_and_queue_rest=select_next_and_queue_rest,
                allow_cyclic_revisit=allow_cyclic_revisit,
                wait_for_idle_resume=wait_for_idle_resume,
            )

        self._get_proc_attr = self._require_callback("get_proc_attr", callbacks.get_proc_attr)
        self._save_checkpoint = self._require_callback("save_checkpoint", callbacks.save_checkpoint)
        self._build_edge_context = self._require_callback("build_edge_context", callbacks.build_edge_context)
        self._handle_node_error = self._require_callback("handle_node_error", callbacks.handle_node_error)
        self._emit_interrupt_event = self._require_callback("emit_interrupt_event", callbacks.emit_interrupt_event)
        self._collect_selective_metadata = self._require_callback(
            "collect_selective_metadata",
            callbacks.collect_selective_metadata,
        )
        self._execute_node_stream = self._require_callback("execute_node_stream", callbacks.execute_node_stream)
        self._process_parallel_block = self._require_callback(
            "process_parallel_block",
            callbacks.process_parallel_block,
        )
        self._record_node_completion = self._require_callback(
            "record_node_completion",
            callbacks.record_node_completion,
        )
        self._filter_already_executed = self._require_callback(
            "filter_already_executed",
            callbacks.filter_already_executed,
        )
        self._select_next_and_queue_rest = self._require_callback(
            "select_next_and_queue_rest",
            callbacks.select_next_and_queue_rest,
        )
        self._allow_cyclic_revisit = self._require_callback(
            "allow_cyclic_revisit",
            callbacks.allow_cyclic_revisit,
        )
        self._wait_for_idle_resume = self._require_callback(
            "wait_for_idle_resume",
            callbacks.wait_for_idle_resume,
        )

    @staticmethod
    def _require_callback(name: str, callback: Any) -> Any:
        if callback is None:
            raise ValueError(f"GraphLoopExecutor callback '{name}' is required")
        return callback
