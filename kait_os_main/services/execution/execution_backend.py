"""
Execution Backend

server/cloud: Redis(arq) queue 기반 worker 실행
client_local: in-process background task 실행 (Redis 불필요)
"""

from __future__ import annotations

import asyncio
import contextvars
import logging

from kait_os_main.core.common.enums import ExecutionBackend
from kait_os_main.core.execution.backend_resolver import resolve_execution_backend
from kait_os_main.services.events.event_bus import get_event_bus
from kait_os_main.services.execution.execution_runner import run_execution
from kait_os_main.services.execution.process_identity import build_execution_process_identity

from kait_os_main.services.execution.restart_admission import assert_execution_admission_open

logger = logging.getLogger(__name__)

_inprocess_tasks: dict[str, asyncio.Task] = {}

_API_EXECUTION_PROCESS_IDENTITY = build_execution_process_identity(component="api")


DEFAULT_GRAPH_EXECUTION_QUEUE_NAME = "kait:graph"


def _normalize_graph_execution_id(execution_id: str) -> str:
    normalized_execution_id = str(execution_id).strip()
    if not normalized_execution_id:
        raise ValueError("execution_id must not be empty")
    return normalized_execution_id


def _normalize_graph_execution_queue_name(queue_name: str | None) -> str:
    if queue_name is None:
        return DEFAULT_GRAPH_EXECUTION_QUEUE_NAME
    normalized_queue_name = str(queue_name).strip()
    if not normalized_queue_name:
        raise ValueError("queue_name must not be empty when provided")
    return normalized_queue_name


def build_graph_execution_job_id(execution_id: str) -> str:
    """Stable ARQ idempotency key for one durable execution row."""
    return f"graph-execution:{_normalize_graph_execution_id(execution_id)}"


async def enqueue_graph_execution(execution_id: str, *, queue_name: str | None = None) -> None:
    normalized_execution_id = _normalize_graph_execution_id(execution_id)
    normalized_queue_name = _normalize_graph_execution_queue_name(queue_name)

    assert_execution_admission_open()
    backend = resolve_execution_backend()
    if backend == ExecutionBackend.LOCAL:
        existing_task = _inprocess_tasks.get(normalized_execution_id)
        if existing_task is not None and not existing_task.done():
            logger.info(
                "[ExecutionBackend] In-process execution already enqueued: %s",
                normalized_execution_id,
            )
            return

        bus = get_event_bus()

        async def _run() -> None:
            await run_execution(
                normalized_execution_id,
                publish_event=bus.publish,
                process_identity=_API_EXECUTION_PROCESS_IDENTITY,
            )

        task = asyncio.create_task(
            _run(),
            name=f"kait_execution_{normalized_execution_id}",
            # 요청 ContextVar(도구 manual/secret 등)가 다음 실행으로 누수되지 않도록 격리
            context=contextvars.Context(),
        )
        _inprocess_tasks[normalized_execution_id] = task

        def _cleanup(_t: asyncio.Task) -> None:
            # A completed predecessor callback must not remove a newer task
            # installed for the same durable execution id.
            if _inprocess_tasks.get(normalized_execution_id) is _t:
                _inprocess_tasks.pop(normalized_execution_id, None)

        task.add_done_callback(_cleanup)
        logger.info("[ExecutionBackend] Enqueued in-process execution: %s", normalized_execution_id)
        return

    # Default: arq/redis backend
    from kait_os_main.services.execution.arq_queue_observability import build_arq_queue_ready_at
    from kait_os_main.services.system.redis_pool import get_arq_pool

    redis_pool = await get_arq_pool()
    job_id = build_graph_execution_job_id(normalized_execution_id)
    job = await redis_pool.enqueue_job(
        "execute_graph_task",
        normalized_execution_id,
        build_arq_queue_ready_at(),
        _queue_name=normalized_queue_name,
        _job_id=job_id,
    )
    if job is None:
        logger.info(
            "[ExecutionBackend] ARQ execution already enqueued: execution=%s job_id=%s",
            normalized_execution_id,
            job_id,
        )
        return
    logger.info(
        "[ExecutionBackend] Enqueued arq job: execution=%s job_id=%s queue=%s",
        normalized_execution_id,
        job_id,
        normalized_queue_name,
    )


def get_inprocess_task(execution_id: str) -> asyncio.Task | None:
    return _inprocess_tasks.get(execution_id)


async def cancel_all_inprocess_tasks(timeout: float = 5.0) -> int:
    """
    Cancel all running in-process execution tasks.

    Called during server shutdown to ensure clean termination.

    Args:
        timeout: Maximum time to wait for tasks to cancel (seconds)

    Returns:
        Number of tasks that were cancelled
    """
    if not _inprocess_tasks:
        return 0

    task_ids = list(_inprocess_tasks.keys())
    tasks = list(_inprocess_tasks.values())
    cancelled_count = 0

    logger.info("[ExecutionBackend] Cancelling %d in-process tasks...", len(tasks))

    # Cancel all tasks
    for task in tasks:
        if not task.done():
            task.cancel()
            cancelled_count += 1

    if cancelled_count == 0:
        return 0

    # Wait for tasks to finish with timeout
    try:
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=timeout)
        logger.info("[ExecutionBackend] All in-process tasks cancelled successfully")
    except TimeoutError:
        logger.warning(
            "[ExecutionBackend] Timeout waiting for tasks to cancel: %s", [t for t in task_ids if t in _inprocess_tasks]
        )
    except Exception as e:
        logger.error("[ExecutionBackend] Error during task cancellation: %s", e)

    # Clear the dictionary
    _inprocess_tasks.clear()

    return cancelled_count
