from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID


from kait_os_main.core.execution.semantic_durable_ledger import (
    JOURNAL_EVENT_TYPE_PARALLEL_BRANCH_TERMINAL,
)
from kait_os_main.core.runtime.ports.execution import append_execution_journal_event_isolated

from ...execution_context import ExecutionContext
from ..context_types import BranchResult, BranchStatus
from ..state_persistence import update_branch_saga_status

logger = logging.getLogger(__name__)


def _branch_status_value(value: Any) -> str:
    return str(getattr(value, "value", value) or "unknown")


async def _append_parallel_branch_terminal_barrier(
    *,
    ctx: ExecutionContext,
    group_id: str,
    branch_id: str,
    result: BranchResult,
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
        "branch_id": branch_id,
        "node_id": result.get("node_id"),
        "status": _branch_status_value(result.get("status")),
        "suspended_at": result.get("suspended_at"),
        "awaiting_sources": list(result.get("awaiting_sources") or []),
        "has_error": bool(result.get("error")),
        "step": ctx.current_step,
    }
    try:
        await append_execution_journal_event_isolated(
            execution_id=execution_id,
            event_type=JOURNAL_EVENT_TYPE_PARALLEL_BRANCH_TERMINAL,
            source="graph_parallel_runtime",
            session_id=ctx.session_id,
            ai_instance_id=ctx.ai_instance_id,
            user_id=getattr(ctx.user, "id", None),
            turn_id=getattr(ctx, "turn_id", None),
            data=data,
            idempotency_key=f"parallel:{group_id}:branch:{branch_id}:terminal",
        )
    except Exception as exc:
        logger.warning(
            "[ParallelExecutor] Durable branch terminal barrier append failed; continuing live execution: %s",
            exc,
            exc_info=True,
        )


class ParallelExecutorResultMixin:
    """Completed task processing, summary, and merge helpers."""

    async def _process_completed_task(
        self,
        *,
        task: asyncio.Task,
        branch_id: str,
        branch_results: dict[str, BranchResult],
        ctx,
        saga_group_id: str,
        tasks: dict[str, asyncio.Task],
        first_error: Exception | None,
        cancel_on_error: bool,
        selected: bool | None = None,
    ) -> Exception | None:
        try:
            result = await task
        except asyncio.CancelledError:
            result = self._build_task_cancelled_result(branch_id=branch_id)
        except Exception as exc:
            result = self._build_task_exception_result(branch_id=branch_id, exc=exc)

        if selected is not None:
            result["selected"] = selected

        await self._record_branch_result(
            branch_id=branch_id,
            result=result,
            branch_results=branch_results,
            ctx=ctx,
            saga_group_id=saga_group_id,
        )

        if result.get("status") == BranchStatus.FAILED and cancel_on_error and not first_error:
            first_error = Exception(result.get("error", "Unknown error"))
            await self._cancel_sibling_tasks(tasks=tasks, except_branch_id=branch_id)
        return first_error

    @staticmethod
    async def _record_branch_result(
        *,
        branch_id: str,
        result: BranchResult,
        branch_results: dict[str, BranchResult],
        ctx: ExecutionContext,
        saga_group_id: str,
    ) -> None:
        branch_results[branch_id] = result
        target_node_id = result.get("node_id") if result else None
        if target_node_id:
            update_branch_saga_status(
                run_cache=ctx.cache_dict(),
                group_id=saga_group_id,
                node_id=target_node_id,
                result=result,
                branch_id=branch_id,
            )
        await _append_parallel_branch_terminal_barrier(
            ctx=ctx,
            group_id=saga_group_id,
            branch_id=branch_id,
            result=result,
        )

    @staticmethod
    def _build_task_exception_result(*, branch_id: str, exc: Exception) -> BranchResult:
        node_id = branch_id.split("_", 2)[-1] if "_" in branch_id else branch_id
        return BranchResult(
            status=BranchStatus.FAILED,
            node_id=node_id,
            error=f"{type(exc).__name__}: {exc}",
            events=[],
            branch_id=branch_id,
        )

    @staticmethod
    def _build_task_cancelled_result(*, branch_id: str) -> BranchResult:
        node_id = branch_id.split("_", 2)[-1] if "_" in branch_id else branch_id
        return BranchResult(
            status=BranchStatus.CANCELLED,
            node_id=node_id,
            events=[],
            branch_id=branch_id,
            selected=False,
        )

    async def _cancel_sibling_tasks(
        self,
        *,
        tasks: dict[str, asyncio.Task],
        except_branch_id: str,
    ) -> None:
        for branch_id, task in tasks.items():
            if branch_id == except_branch_id or task.done():
                continue
            logger.info(
                "[ParallelExecutor] Cancelling sibling branch '%s' due to error in '%s'",
                branch_id,
                except_branch_id,
            )
            task.cancel()

    def _log_parallel_summary(self, *, branch_results: dict[str, BranchResult]) -> None:
        completed_count = sum(1 for result in branch_results.values() if result.get("status") == BranchStatus.COMPLETED)
        suspended_count = sum(1 for result in branch_results.values() if result.get("status") == BranchStatus.SUSPENDED)
        failed_count = sum(1 for result in branch_results.values() if result.get("status") == BranchStatus.FAILED)
        cancelled_count = sum(1 for result in branch_results.values() if result.get("status") == BranchStatus.CANCELLED)

        logger.info(
            "[ParallelExecutor] All branches finished: %d completed, %d suspended, %d failed, %d cancelled",
            completed_count,
            suspended_count,
            failed_count,
            cancelled_count,
        )

    def _build_extended_results(
        self,
        *,
        branch_results: dict[str, BranchResult],
    ) -> list[tuple[str, ExecutionContext | None, BranchResult]]:
        extended_results: list[tuple[str, ExecutionContext | None, BranchResult]] = []
        # branch_id is "branch_{index}_{node_id}"; sorting by the raw string puts
        # "branch_10_*" before "branch_2_*", scrambling launch order once a group
        # has >=10 branches.  Order by the integer launch index instead.
        def _branch_launch_index(item: tuple[str, BranchResult]) -> tuple[int, str]:
            branch_id = item[0]
            parts = branch_id.split("_", 2)
            index = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
            return (index, branch_id)

        for branch_id, result in sorted(branch_results.items(), key=_branch_launch_index):
            node_id = result.get("node_id")
            branch_ctx = result.get("branch_context")
            extended_results.append((node_id, branch_ctx, result))
        return extended_results

    @staticmethod
    def merge_parallel_results(results: list[tuple[str, Any]]) -> str:
        if not results:
            return ""

        valid_results = [(node_id, output) for node_id, output in results if output is not None]
        if not valid_results:
            return ""
        if len(valid_results) == 1:
            return valid_results[0][1]

        merged_parts: list[str] = []
        for node_id, output in valid_results:
            if output is not None:
                merged_parts.append(f"[{node_id}]: {output}")

        merged = "\n\n".join(merged_parts)
        logger.info("[ParallelExecutor] Merged %d parallel results", len(valid_results))
        return merged
