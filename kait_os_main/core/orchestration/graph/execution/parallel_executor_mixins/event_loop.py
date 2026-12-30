from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncGenerator
from typing import Any

from ..context_types import BranchResult, BranchStatus
from ..parallel_policy import ParallelExecutionPolicy

logger = logging.getLogger(__name__)


class ParallelExecutorEventLoopMixin:
    """Event-driven wait loop for branch tasks and streamed events."""

    async def _run_parallel_event_loop(
        self,
        *,
        tasks: dict[str, asyncio.Task],
        event_queue: asyncio.Queue[tuple[str, Any]],
        branch_results: dict[str, BranchResult],
        ctx,
        saga_group_id: str,
        policy: ParallelExecutionPolicy,
        start_time: float,
    ) -> AsyncGenerator[Any, None]:
        pending_tasks = set(tasks.values())
        queue_task = asyncio.create_task(event_queue.get())
        first_error: Exception | None = None
        selection_made = False
        timed_out_tasks: set[asyncio.Task] = set()

        try:
            while pending_tasks:
                wait_timeout, timed_out = self._compute_wait_timeout(
                    timeout_seconds=policy.timeout_seconds,
                    start_time=start_time,
                )
                if timed_out:
                    timed_out_tasks = set(pending_tasks)
                    self._cancel_task_set(timed_out_tasks)
                    break

                done, _ = await asyncio.wait(
                    pending_tasks | {queue_task},
                    return_when=asyncio.FIRST_COMPLETED,
                    timeout=wait_timeout,
                )
                if not done:
                    logger.warning(
                        "[ParallelExecutor] Total execution timeout reached (%ss)",
                        policy.timeout_seconds,
                    )
                    timed_out_tasks = set(pending_tasks)
                    self._cancel_task_set(timed_out_tasks)
                    break

                if queue_task in done:
                    maybe_event = self._consume_queue_task_result(queue_task)
                    if maybe_event is not None:
                        yield maybe_event
                    queue_task = asyncio.create_task(event_queue.get())

                completed = {task for task in done if task in pending_tasks}
                for branch_id, task in self._ordered_completed_tasks(tasks=tasks, completed=completed):
                    selected = (
                        policy.select_first_terminal
                        and not selection_made
                        and self._task_result_is_selectable(task)
                    )
                    first_error = await self._process_completed_task(
                        task=task,
                        branch_id=branch_id,
                        branch_results=branch_results,
                        ctx=ctx,
                        saga_group_id=saga_group_id,
                        tasks=tasks,
                        first_error=first_error,
                        cancel_on_error=not policy.continue_on_error,
                        selected=selected if policy.select_first_terminal else None,
                    )
                    if selected:
                        selection_made = True
                        self._cancel_task_set(pending_tasks - completed)

                pending_tasks -= completed
        except asyncio.CancelledError:
            logger.info("[ParallelExecutor] Parallel execution cancelled - cancelling child tasks")
            self._cancel_task_set(pending_tasks)
            if not queue_task.done():
                queue_task.cancel()
            await asyncio.gather(*pending_tasks, return_exceptions=True)
            raise
        finally:
            if not queue_task.done():
                queue_task.cancel()
            await asyncio.gather(queue_task, return_exceptions=True)

        if policy.select_first_terminal and not selection_made:
            # If every branch suspended, preserve all resumable await state rather
            # than advancing with an empty semantic result.
            for result in branch_results.values():
                if result.get("status") == BranchStatus.SUSPENDED:
                    result["selected"] = True

        if timed_out_tasks:
            await self._finalize_timed_out_tasks(
                tasks=tasks,
                timed_out_tasks=timed_out_tasks,
                branch_results=branch_results,
                ctx=ctx,
                saga_group_id=saga_group_id,
            )

        async for event in self._drain_event_queue(event_queue):
            yield event

    @staticmethod
    def _compute_wait_timeout(
        *,
        timeout_seconds: float | None,
        start_time: float,
    ) -> tuple[float | None, bool]:
        if not timeout_seconds:
            return None, False

        elapsed = time.time() - start_time
        remaining = timeout_seconds - elapsed
        if remaining <= 0:
            logger.warning("[ParallelExecutor] Total execution timeout reached (%ss)", timeout_seconds)
            return 0, True
        return remaining, False

    @staticmethod
    def _cancel_task_set(tasks: set[asyncio.Task]) -> None:
        for task in tasks:
            if not task.done():
                task.cancel()

    @staticmethod
    def _consume_queue_task_result(queue_task: asyncio.Task) -> Any | None:
        try:
            msg_type, payload = queue_task.result()
            if msg_type == "event":
                return payload
        except asyncio.CancelledError:
            return None
        except Exception as exc:
            logger.error("[ParallelExecutor] Error processing event queue: %s", exc)
        return None

    @staticmethod
    def _ordered_completed_tasks(
        *,
        tasks: dict[str, asyncio.Task],
        completed: set[asyncio.Task],
    ) -> list[tuple[str, asyncio.Task]]:
        """Preserve launch order when multiple branches finish in one loop turn."""
        return [(branch_id, task) for branch_id, task in tasks.items() if task in completed]

    @staticmethod
    def _task_result_is_selectable(task: asyncio.Task) -> bool:
        """Suspension is resumable state, not a first-terminal winner."""
        try:
            result = task.result()
        except asyncio.CancelledError:
            return False
        except Exception:
            return True
        return not isinstance(result, dict) or result.get("status") != BranchStatus.SUSPENDED

    async def _finalize_timed_out_tasks(
        self,
        *,
        tasks: dict[str, asyncio.Task],
        timed_out_tasks: set[asyncio.Task],
        branch_results: dict[str, BranchResult],
        ctx,
        saga_group_id: str,
    ) -> None:
        for branch_id, task in tasks.items():
            if task not in timed_out_tasks:
                continue

            returned_result: BranchResult | None = None
            try:
                candidate = await task
                if isinstance(candidate, dict):
                    returned_result = candidate
            except (asyncio.CancelledError, Exception):
                returned_result = None

            node_id = branch_id.split("_", 2)[-1] if "_" in branch_id else branch_id
            timeout_result = BranchResult(
                status=BranchStatus.FAILED,
                node_id=(returned_result or {}).get("node_id", node_id),
                error="Execution timed out",
                events=list((returned_result or {}).get("events") or []),
                branch_id=branch_id,
                selected=False,
            )
            branch_context = (returned_result or {}).get("branch_context")
            if branch_context is not None:
                timeout_result["branch_context"] = branch_context

            await self._record_branch_result(
                branch_id=branch_id,
                result=timeout_result,
                branch_results=branch_results,
                ctx=ctx,
                saga_group_id=saga_group_id,
            )

    async def _drain_event_queue(self, event_queue: asyncio.Queue[tuple[str, Any]]) -> AsyncGenerator[Any, None]:
        while not event_queue.empty():
            try:
                msg_type, payload = event_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if msg_type == "event":
                yield payload
