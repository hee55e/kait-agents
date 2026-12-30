from __future__ import annotations

import copy
import json
import logging
from collections.abc import AsyncGenerator, Callable
from typing import Any

from kait_os_main.utils.json_utils import clone_owned_snapshot, safe_json_dumps

from ...events import ExecutionEvent
from ...execution_context import ExecutionContext
from ..context_keys import AWAIT_RECEIVED, AWAIT_READY_QUEUE, EXECUTED_NODES, VISIT_COUNT
from ..errors import NodeErrorInfo
from ..node_execution import (
    NodeExecutionOptions,
    NodeExecutionRequest,
    NodeExecutionState,
    stream_node_with_recovery,
)
from ..node_utils import get_processor_attr

logger = logging.getLogger(__name__)


class BranchRunnerCoreMixin:
    """Core node execution helpers reused by BranchRunner."""

    def _resolve_node_router(self, node_router: Any = None) -> Any:
        return node_router or self._node_router

    @staticmethod
    def _set_ctx_cache(ctx: ExecutionContext, key: str, value: Any) -> None:
        set_cache = getattr(ctx, "set_cache", None)
        if callable(set_cache):
            set_cache(key, value)
            return
        run_cache = getattr(ctx, "run_cache", None)
        if not isinstance(run_cache, dict):
            run_cache = {}
            setattr(ctx, "run_cache", run_cache)
        run_cache[key] = value

    async def _handle_node_error(
        self,
        error_info: NodeErrorInfo,
        ctx: ExecutionContext,
        edge_manager: Any,
    ) -> list[str] | None:
        """Handle node execution errors and resolve error-edge targets."""
        from ..context_keys import LAST_ERROR
        from ..edge_context_builder import build_edge_context

        edge_context = build_edge_context(ctx, error_info.node_id, error_info.step)
        error_handler_nodes = await edge_manager.get_error_handler(
            error_info.node_id,
            error_info.to_dict(),
            edge_context,
        )
        if error_handler_nodes:
            logger.info("[BranchRunner] Error handled by error edge -> %s", error_handler_nodes)
            self._set_ctx_cache(ctx, LAST_ERROR, error_info.to_dict())
            return error_handler_nodes

        self._set_ctx_cache(ctx, LAST_ERROR, error_info.to_dict())
        return None

    async def _execute_robust_node(
        self,
        *,
        current_node_id: str,
        node_data: dict[str, Any],
        ctx: ExecutionContext,
        emit_visual_event: Callable[[Any], Any | None],
        executed_nodes: set[str],
        collected_ready_nodes: list[str],
        completed_node_ids: set[str],
        edge_manager: Any,
        processor: Any = None,
        selective_edge_info: Any = None,
        selective_options: Any = None,
        context_builder: Any = None,
        processor_runner: Any = None,
        execution_log_service: Any = None,
        user: Any = None,
        db: Any = None,
        unit_of_work: Any = None,
        node_router: Any = None,
    ) -> AsyncGenerator[Any, None]:
        """Execute node with recovery/checkpoint callbacks for branch mode."""
        step = ctx.increment_step()
        request = NodeExecutionRequest(
            node_id=current_node_id,
            node_data=node_data,
            ctx=ctx,
            step=step,
        )
        event_transform = None
        if ctx.parallel_group_id:
            event_transform = lambda event, group_id=ctx.parallel_group_id, node_id=current_node_id: (
                self._inject_parallel_metadata(event, group_id=group_id, node_id=node_id)
            )

        async def _local_checkpoint(c, _db, **_kwargs):
            self._sync_traversal_progress_cache(
                c,
                executed_nodes=executed_nodes,
                visit_count={},
            )

        async def _local_record_completion(c, nid, out):
            from ..await_utils import record_node_completion

            newly_ready = await record_node_completion(
                ctx=c,
                node_id=nid,
                output=out,
                await_ready_queue=collected_ready_nodes,
                executed_nodes=executed_nodes,
            )
            completed_node_ids.add(nid)
            return newly_ready

        async def _local_handle_error(info, c):
            return await self._handle_node_error(info, c, edge_manager)

        async for event in stream_node_with_recovery(
            node_router=self._resolve_node_router(node_router),
            request=request,
            options=NodeExecutionOptions(state=NodeExecutionState(), event_transform=event_transform),
            emit_visual_event=emit_visual_event,
            checkpoint_fn=_local_checkpoint,
            record_completion_fn=_local_record_completion,
            handle_node_error_fn=_local_handle_error,
            processor=processor,
            selective_edge_info=selective_edge_info,
            selective_options=selective_options,
            db=db,
            unit_of_work=unit_of_work,
            user=user,
            context_builder=context_builder,
            processor_runner=processor_runner,
            execution_log_service=execution_log_service,
        ):
            if isinstance(event, dict) and "_internal_newly_ready" in event:
                collected_ready_nodes.extend(event["_internal_newly_ready"])
                continue
            yield event

    def _get_proc_attr(self, processor: Any, attr: str, default: Any = None) -> Any:
        """Read processor attribute from dict/object shape."""
        return get_processor_attr(processor, attr, default)

    @staticmethod
    def _sync_traversal_progress_cache(
        ctx: ExecutionContext,
        executed_nodes: set[str] | None = None,
        visit_count: dict[str, int] | None = None,
    ) -> None:
        """Sync branch traversal progress to run_cache."""
        if executed_nodes is not None:
            BranchRunnerCoreMixin._set_ctx_cache(ctx, EXECUTED_NODES, list(executed_nodes))
        if visit_count is not None:
            BranchRunnerCoreMixin._set_ctx_cache(ctx, VISIT_COUNT, visit_count)

    @staticmethod
    def _sync_branch_progress_cache(
        ctx: ExecutionContext,
        executed_nodes: set[str],
        collected_ready_nodes: list[str],
    ) -> None:
        """Sync branch-local progress to run_cache before yielding result."""
        BranchRunnerCoreMixin._set_ctx_cache(ctx, EXECUTED_NODES, list(executed_nodes))
        BranchRunnerCoreMixin._set_ctx_cache(ctx, AWAIT_READY_QUEUE, list(dict.fromkeys(collected_ready_nodes)))
        BranchRunnerCoreMixin._set_ctx_cache(ctx, AWAIT_RECEIVED, ctx.await_received)

    @staticmethod
    def _attach_branch_provenance(
        payload: object,
        *,
        ctx: ExecutionContext,
        completed_node_ids: set[str],
    ) -> object:
        """Materialize nodes confirmed by the branch completion callback."""
        if not isinstance(payload, dict):
            return payload
        result = payload.get("_internal_branch_result")
        if not isinstance(result, dict):
            return payload

        executed_node_ids = sorted(completed_node_ids)
        outputs = ctx.get_node_outputs()
        result["executed_node_ids"] = executed_node_ids
        result["node_outputs"] = {
            node_id: clone_owned_snapshot(outputs.get(node_id))
            for node_id in executed_node_ids
        }
        return payload

    @staticmethod
    def _inject_parallel_metadata(
        event: Any,
        *,
        group_id: str,
        node_id: str | None,
    ) -> Any:
        """Inject `group_id` and `node_id` into branch events without mutating originals."""
        if isinstance(event, ExecutionEvent):
            event_type = event.event_type.value if hasattr(event.event_type, "value") else event.event_type
            if event_type == "parallel_group_start":
                return event
            new_data = copy.copy(event.data) if event.data else {}
            if "group_id" not in new_data:
                new_data["group_id"] = group_id
            if node_id and "node_id" not in new_data:
                new_data["node_id"] = node_id
            new_event = copy.copy(event)
            new_event.data = new_data
            if node_id and not new_event.node_id:
                new_event.node_id = node_id
            return new_event

        if isinstance(event, dict):
            if event.get("event") == "parallel_group_start":
                return event
            event_copy = copy.copy(event)
            data = copy.copy(event.get("data") or {})
            if isinstance(data, dict):
                if "group_id" not in data:
                    data["group_id"] = group_id
                if node_id and "node_id" not in data:
                    data["node_id"] = node_id
                event_copy["data"] = data
            return event_copy

        if not isinstance(event, str):
            return event

        prefix = "data: "
        payload = event
        has_prefix = False
        if event.startswith(prefix):
            payload = event[len(prefix) :].strip()
            has_prefix = True
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError:
            return event
        if not isinstance(parsed, dict) or parsed.get("event") == "parallel_group_start":
            return event

        data = parsed.get("data") or {}
        if isinstance(data, dict):
            if "group_id" not in data:
                data["group_id"] = group_id
            if node_id and "node_id" not in data:
                data["node_id"] = node_id
            parsed["data"] = data

        out = safe_json_dumps(parsed, ensure_ascii=False)
        return f"{prefix}{out}" if has_prefix else out
