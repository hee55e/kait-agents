from __future__ import annotations

import asyncio
import contextvars
import logging
import os
from dataclasses import dataclass

from kait_os_main.core.common.enums import ExecutionBackend
from kait_os_main.core.execution.backend_resolver import resolve_execution_backend
from kait_os_main.core.generate_direct.task_contracts import GenerateTaskStorageError

logger = logging.getLogger(__name__)

GENERATE_TASK_ARQ_FUNCTION_NAME = "execute_generate_task"
DEFAULT_GENERATE_TASK_QUEUE_NAME = "kait:graph"

_inprocess_generate_tasks: dict[str, asyncio.Task] = {}


@dataclass(frozen=True, slots=True)
class GenerateWorkerConsumer:
    worker_settings_path: str
    queue_name: str
    function_names: tuple[str, ...]

    @property
    def consumes_generate_task(self) -> bool:
        return GENERATE_TASK_ARQ_FUNCTION_NAME in self.function_names


def resolve_generate_task_queue_name() -> str:
    """Resolve the GenerateTask queue name without creating a new unconsumed queue by default."""

    return str(os.getenv("GENERATE_TASK_QUEUE_NAME") or DEFAULT_GENERATE_TASK_QUEUE_NAME).strip() or DEFAULT_GENERATE_TASK_QUEUE_NAME


def _function_name(function: object) -> str:
    return str(getattr(function, "__name__", function) or "").strip()


def _discover_generate_worker_consumers() -> tuple[GenerateWorkerConsumer, ...]:
    """Return active WorkerSettings known to be launched by the current runtime surface.

    V1 intentionally checks the existing graph worker queue because that is the
    launched worker surface in server/cloud profiles. A future dedicated generate
    worker can be added here only when startup/deploy launch wiring exists too.
    """

    try:
        from kait_os_main.workers.graph_worker import WorkerSettings as GraphWorkerSettings
    except Exception as exc:  # pragma: no cover - defensive runtime import guard
        logger.warning("[GenerateTaskBackend] Could not inspect graph worker settings: %s", exc)
        return ()

    functions = tuple(_function_name(function) for function in getattr(GraphWorkerSettings, "functions", ()))
    queue_name = str(getattr(GraphWorkerSettings, "queue_name", "") or "").strip()
    return (
        GenerateWorkerConsumer(
            worker_settings_path="kait_os_main.workers.graph_worker.WorkerSettings",
            queue_name=queue_name,
            function_names=functions,
        ),
    )


def assert_generate_task_queue_consumed(*, queue_name: str | None = None) -> None:
    """Fail closed unless a launched WorkerSettings consumes execute_generate_task on the queue."""

    resolved_queue = str(queue_name or resolve_generate_task_queue_name()).strip()
    consumers = _discover_generate_worker_consumers()
    matching_consumers = [consumer for consumer in consumers if consumer.queue_name == resolved_queue]
    if any(consumer.consumes_generate_task for consumer in matching_consumers):
        return

    raise GenerateTaskStorageError(
        code="generate_task_queue_not_consumed",
        message="GenerateTask async queue is not consumed by an active WorkerSettings",
        retryable=True,
        retry_after_ms=1000,
        detail={
            "queue_name": resolved_queue,
            "required_function": GENERATE_TASK_ARQ_FUNCTION_NAME,
            "known_consumers": [
                {
                    "worker_settings_path": consumer.worker_settings_path,
                    "queue_name": consumer.queue_name,
                    "function_names": list(consumer.function_names),
                }
                for consumer in consumers
            ],
        },
    )


async def enqueue_generate_task(task_id: str, *, defer_by_seconds: float | int | None = None) -> None:
    """Enqueue a Generate-owned durable task, optionally after a provider poll delay."""

    normalized_task_id = str(task_id or "").strip()
    if not normalized_task_id:
        raise ValueError("task_id is required")

    backend = resolve_execution_backend()
    if backend == ExecutionBackend.LOCAL:
        from kait_os_main.core.generate_direct.task_runner import execute_generate_task

        existing = _inprocess_generate_tasks.get(normalized_task_id)
        if existing is not None:
            if not existing.done():
                logger.info("[GenerateTaskBackend] Generate task already owned in-process: %s", normalized_task_id)
                return
            _inprocess_generate_tasks.pop(normalized_task_id, None)

        async def _run_after_delay() -> dict[str, object]:
            delay_seconds = max(0.0, float(defer_by_seconds or 0.0))
            if delay_seconds:
                await asyncio.sleep(delay_seconds)
            return await execute_generate_task(normalized_task_id)

        task = asyncio.create_task(
            _run_after_delay(),
            name=f"kait_generate_task_{normalized_task_id}",
            context=contextvars.Context(),
        )
        _inprocess_generate_tasks[normalized_task_id] = task

        def _cleanup(_task: asyncio.Task) -> None:
            if _inprocess_generate_tasks.get(normalized_task_id) is _task:
                _inprocess_generate_tasks.pop(normalized_task_id, None)

        task.add_done_callback(_cleanup)
        logger.info("[GenerateTaskBackend] Enqueued in-process generate task: %s", normalized_task_id)
        return

    queue_name = resolve_generate_task_queue_name()
    assert_generate_task_queue_consumed(queue_name=queue_name)

    from kait_os_main.core.runtime.arq_queue import build_arq_queue_ready_at
    from kait_os_main.core.runtime.service_ports import get_arq_pool

    queue_ready_at = build_arq_queue_ready_at(defer_by_seconds=defer_by_seconds)
    redis_pool = await get_arq_pool()
    await redis_pool.enqueue_job(
        GENERATE_TASK_ARQ_FUNCTION_NAME,
        normalized_task_id,
        queue_ready_at,
        _queue_name=queue_name,
    )
    logger.info("[GenerateTaskBackend] Enqueued arq generate task: %s", normalized_task_id)


def get_inprocess_generate_task(task_id: str) -> asyncio.Task | None:
    return _inprocess_generate_tasks.get(str(task_id or "").strip())


async def cancel_all_inprocess_generate_tasks(timeout: float = 5.0) -> int:
    if not _inprocess_generate_tasks:
        return 0

    task_ids = list(_inprocess_generate_tasks.keys())
    tasks = list(_inprocess_generate_tasks.values())
    cancelled_count = 0

    logger.info("[GenerateTaskBackend] Cancelling %d in-process generate tasks...", len(tasks))
    for task in tasks:
        if not task.done():
            task.cancel()
            cancelled_count += 1

    if cancelled_count:
        try:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=max(0.1, float(timeout)))
        except TimeoutError:
            logger.warning(
                "[GenerateTaskBackend] Timeout waiting for generate tasks to cancel: %s",
                [task_id for task_id in task_ids if task_id in _inprocess_generate_tasks],
            )
        except Exception as exc:  # pragma: no cover - defensive shutdown guard
            logger.error("[GenerateTaskBackend] Error during generate task cancellation: %s", exc)

    _inprocess_generate_tasks.clear()
    return cancelled_count
