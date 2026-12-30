"""
Memory Indexing Hooks - CRUD 작업 후 인덱싱 작업 예약

원칙:
- CRUD 레이어와 분리하여 선택적 사용
- MEMORY_ENABLED=false면 아무것도 하지 않음
- arq 큐에 비동기로 작업 예약 (블로킹 없음)
- 실패해도 CRUD 작업에 영향 없음
- 공유 Redis 풀 사용 (circuit breaker 적용)
"""

import asyncio
import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.config import Config
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.core.runtime.service_ports import get_arq_pool
from kait_os_main.core.runtime.arq_queue import build_arq_queue_ready_at

logger = logging.getLogger(__name__)

_LOGGED_EMBEDDING_READINESS_REASONS: set[str] = set()


def _memory_queue_ready_at() -> str:
    return build_arq_queue_ready_at(defer_by_seconds=Config.MEMORY_INDEXING_DELAY)


def _should_enqueue_embedding_job(operation: str | None = None) -> bool:
    if not Config.MEMORY_ENABLED:
        return False
    if operation == "delete":
        return True

    from kait_os_main.core.memory.embedding.vector_service import resolve_embedding_provider_readiness

    ready, reason = resolve_embedding_provider_readiness(Config)
    if ready:
        return True

    if reason and reason not in _LOGGED_EMBEDDING_READINESS_REASONS:
        _LOGGED_EMBEDDING_READINESS_REASONS.add(reason)
        logger.warning("[IndexingHook] %s", reason)
    return False


async def _enqueue_indexing_job(
    job_name: str,
    *args: Any,
    operation: str | None = None,
    job_id: str | None = None,
) -> bool:
    timeout_seconds = max(0.1, float(Config.MEMORY_INDEXING_ENQUEUE_TIMEOUT_SECONDS or 0.1))
    try:
        pool = await asyncio.wait_for(get_arq_pool(), timeout=timeout_seconds)
        await asyncio.wait_for(
            pool.enqueue_job(
                job_name,
                *args,
                _job_id=job_id,
                _queue_name=Config.MEMORY_QUEUE_NAME,
                _defer_by=Config.MEMORY_INDEXING_DELAY,
            ),
            timeout=timeout_seconds,
        )
        return True
    except TimeoutError:
        logger.warning(
            "[IndexingHook] Timed out enqueueing %s indexing after %.3fs",
            job_name,
            timeout_seconds,
        )
        emit_execution_trace(
            "memory.indexing_enqueue",
            status="timeout",
            job_name=job_name,
            operation=operation,
            timeout_seconds=timeout_seconds,
        )
        return False
    except Exception as e:
        logger.warning("[IndexingHook] Failed to enqueue %s indexing: %s", job_name, e)
        emit_execution_trace(
            "memory.indexing_enqueue",
            status="error",
            job_name=job_name,
            operation=operation,
            error_type=type(e).__name__,
            error_message=str(e),
        )
        return False


async def enqueue_ai_instance_indexing(ai_instance_id: UUID, operation: str = "upsert") -> bool:
    """
    AI Instance 인덱싱 작업 예약

    Args:
        ai_instance_id: AI Instance ID
        operation: "upsert" | "delete"

    Returns:
        True if enqueued, False if skipped or failed
    """
    if not _should_enqueue_embedding_job(operation):
        return False

    if await _enqueue_indexing_job(
        "index_ai_instance",
        str(ai_instance_id),
        operation,
        _memory_queue_ready_at(),
        operation=operation,
    ):
        logger.debug(f"[IndexingHook] Enqueued AI Instance {operation}: {ai_instance_id}")
        return True
    return False


async def enqueue_processor_indexing(processor_id: UUID, operation: str = "upsert") -> bool:
    """
    ProcessorUnit 인덱싱 작업 예약

    Args:
        processor_id: ProcessorUnit ID
        operation: "upsert" | "delete"

    Returns:
        True if enqueued, False if skipped or failed
    """
    if not _should_enqueue_embedding_job(operation):
        return False

    if await _enqueue_indexing_job(
        "index_processor_unit",
        str(processor_id),
        operation,
        _memory_queue_ready_at(),
        operation=operation,
    ):
        logger.debug(f"[IndexingHook] Enqueued ProcessorUnit {operation}: {processor_id}")
        return True
    return False


async def enqueue_execution_indexing(execution_id: UUID) -> bool:
    """
    ExecutionState 인덱싱 작업 예약

    Args:
        execution_id: ExecutionState ID

    Returns:
        True if enqueued, False if skipped or failed
    """
    if not _should_enqueue_embedding_job():
        return False

    if await _enqueue_indexing_job(
        "index_execution_run",
        str(execution_id),
        _memory_queue_ready_at(),
    ):
        logger.debug(f"[IndexingHook] Enqueued ExecutionState: {execution_id}")
        return True
    return False


async def enqueue_corpus_indexing(
    imprint_id: UUID,
    operation: str = "upsert",
    *,
    job_id: str | None = None,
) -> bool:
    """
    NeuralImprint (Corpus 노드) 인덱싱 작업 예약

    Args:
        imprint_id: NeuralImprint ID
        operation: "upsert" | "delete"
        job_id: 선택적 arq job id. 스윕 호출자는 배치 단위로 중복 제거하려고
            넘긴다. 이 인자를 받지 않아 자동 인덱싱 스윕이 매 주기
            ``unexpected keyword argument 'job_id'``로 실패했다(2026-12-08).

    Returns:
        True if enqueued, False if skipped or failed
    """
    if not _should_enqueue_embedding_job(operation):
        return False

    if await _enqueue_indexing_job(
        "index_neural_imprint",
        str(imprint_id),
        operation,
        _memory_queue_ready_at(),
        operation=operation,
        job_id=job_id,
    ):
        logger.debug(f"[IndexingHook] Enqueued NeuralImprint {operation}: {imprint_id}")
        return True
    return False
