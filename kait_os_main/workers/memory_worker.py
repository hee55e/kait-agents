"""
Memory Worker - arq 기반 비동기 임베딩 인덱싱 워커

이 워커는 API 서버와 별도 프로세스로 실행되며,
Redis 작업 큐에서 임베딩 인덱싱 요청을 받아 처리합니다.

**선택적 기능**: 이 워커를 실행하지 않아도 기존 KAIT 기능은 정상 작동합니다.
워커를 실행하면 Memory System (Logic RAG) 기능이 활성화됩니다.

Architecture:
    ┌─────────────┐    enqueue      ┌─────────────┐    execute     ┌─────────────────┐
    │ API Server  │───────────────→│ Redis Queue │───────────────→│  Memory Worker  │
    │ (FastAPI)   │                 │  (arq)      │                │ (this file)     │
    └─────────────┘                 └─────────────┘                └─────────────────┘
                                                                             │
                                                                             ▼
                                                                   ┌─────────────────┐
                                                                   │ChromaDB         │
                                                                   │EmbeddingService │
                                                                   │TextGenerator    │
                                                                   └─────────────────┘

Docker Compose Usage:
    services:
      memory-worker:
        command: python -m workers.arq_worker_entrypoint workers.memory_worker.WorkerSettings
        depends_on:
          - redis
          - postgres
        environment:
          - MEMORY_ENABLED=true

Local Development:
    python -m kait_os_main.workers.arq_worker_entrypoint kait_os_main.workers.memory_worker.WorkerSettings
"""

import logging
import os
import time
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from arq import cron
from arq.connections import RedisSettings

# ⚠️ CRITICAL: 로깅 설정을 가장 먼저 import해야 함
# arq 워커는 별도 프로세스이므로 app.py의 설정을 사용하지 않음
from kait_os_main.logging_config import configure_logging

configure_logging()

from kait_os_main.core.config import Config  # noqa: E402 - worker process must configure logging before config import
from kait_os_main.core.memory.embedding.vector_service import (  # noqa: E402
    resolve_embedding_provider_readiness,
)
from kait_os_main.services.execution.arq_queue_observability import (  # noqa: E402
    cleanup_orphaned_arq_queue_entries,
    emit_arq_worker_capacity_trace,
    record_arq_queue_wait,
)

logger = logging.getLogger(__name__)

_LOGGED_EMBEDDING_READINESS_REASONS: set[str] = set()


def _record_memory_queue_wait(job_name: str, queue_ready_at: str | None) -> None:
    record_arq_queue_wait(
        logger,
        queue_name=WorkerSettings.queue_name,
        job_name=job_name,
        queue_ready_at=queue_ready_at,
        worker_max_jobs=WorkerSettings.max_jobs,
    )


def _embedding_readiness_skip_result(operation: str | None = None) -> dict[str, Any] | None:
    if operation == "delete":
        return None

    ready, reason = resolve_embedding_provider_readiness(Config)
    if ready:
        return None

    if reason and reason not in _LOGGED_EMBEDDING_READINESS_REASONS:
        _LOGGED_EMBEDDING_READINESS_REASONS.add(reason)
        logger.warning("[MemoryWorker] %s", reason)
    return {"status": "skipped", "reason": reason or "embedding provider not configured"}


def _execution_status_values():
    from kait_os_main.contracts.execution_status import ExecutionStatusValues

    return ExecutionStatusValues


_EXECUTION_STATUS_VALUES = _execution_status_values()

EXECUTION_TERMINAL_STATUSES = frozenset(
    {
        _EXECUTION_STATUS_VALUES.COMPLETED,
        _EXECUTION_STATUS_VALUES.FAILED,
    }
)


def _coerce_quality_score_inputs(
    total_runs_value: Any,
    success_count_value: Any,
    avg_duration_value: Any,
) -> tuple[int, int, float]:
    """Normalize SQL aggregate values before float quality-score math.

    Some async DB drivers return NUMERIC/interval aggregate values as Decimal.
    Keeping those values mixed with float constants makes the scheduled memory
    quality update fail with Decimal/float TypeError before metadata is written.
    """

    total_runs = int(total_runs_value or 0)
    success_count = int(success_count_value or 0)
    avg_duration = float(avg_duration_value or 0.0)
    return total_runs, success_count, avg_duration


# === arq Task Functions ===


async def index_ai_instance(
    ctx: dict[str, Any],
    ai_instance_id: str,
    operation: str = "upsert",  # "upsert" | "delete"
    queue_ready_at: str | None = None,
) -> dict[str, Any]:
    """
    AI Instance 임베딩 인덱싱 태스크

    Args:
        ctx: arq 컨텍스트
        ai_instance_id: AI Instance ID
        operation: 작업 종류 ("upsert" | "delete")

    Returns:
        인덱싱 결과
    """
    _record_memory_queue_wait("index_ai_instance", queue_ready_at)
    if not Config.MEMORY_ENABLED:
        return {"status": "skipped", "reason": "MEMORY_ENABLED=false"}
    skip_result = _embedding_readiness_skip_result(operation)
    if skip_result is not None:
        return skip_result

    logger.info(f"[MemoryWorker] Indexing AI Instance: {ai_instance_id} ({operation})")

    try:
        from kait_os_main.core.memory.embedding import TextGenerator, VectorService
        from kait_os_main.core.memory.schemas import EmbeddingLevel, EmbeddingMetadata
        from kait_os_main.core.memory.store.chroma_store import get_graph_store

        graph_store = ctx.get("graph_store")
        if not graph_store:
            graph_store = get_graph_store(Config.CHROMA_PERSIST_DIR)

        if operation == "delete":
            await graph_store.delete(ids=[ai_instance_id])
            logger.info(f"[MemoryWorker] Deleted AI Instance from index: {ai_instance_id}")
            return {"status": "deleted", "ai_instance_id": ai_instance_id}

        from sqlalchemy import select

        import kait_os_main.db_models  # noqa: F401
        from kait_os_main.db_models.cognitive_architecture import AIInstance
        from kait_os_main.db_models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            result = await db.execute(select(AIInstance).where(AIInstance.ai_instance_id == UUID(ai_instance_id)))
            ai_instance = result.scalar_one_or_none()

            if not ai_instance:
                return {"status": "error", "reason": "AI Instance not found"}

            # 임베딩 텍스트 생성 (pure CPU)
            text_generator = TextGenerator()
            embedding_text = text_generator.generate_ai_instance_text(ai_instance)
            ai_name = ai_instance.name

            # 메타데이터 생성
            metadata = EmbeddingMetadata(
                level=EmbeddingLevel.GRAPH,
                target_id=ai_instance_id,
                user_id=str(ai_instance.user_id),
                name=ai_instance.name,
                description=ai_instance.description,
                category=ai_instance.category,
                tags=ai_instance.tags or [],
            )

        # DB phase closed before external I/O (embedding network call + chroma write).
        vector_service = VectorService()
        embedding = await vector_service.embed_text(embedding_text)

        # ChromaDB 저장
        await graph_store.add(
            ids=[ai_instance_id],
            embeddings=[embedding],
            metadatas=[metadata.to_chroma_metadata()],
            documents=[embedding_text],
        )

        logger.info(f"[MemoryWorker] Indexed AI Instance: {ai_name}")
        return {
            "status": "indexed",
            "ai_instance_id": ai_instance_id,
            "name": ai_name,
            "text_length": len(embedding_text),
        }

    except Exception as e:
        logger.error(f"[MemoryWorker] Error indexing AI Instance {ai_instance_id}: {e}")
        return {"status": "error", "reason": str(e)}


async def index_processor_unit(
    ctx: dict[str, Any],
    processor_id: str,
    operation: str = "upsert",
    queue_ready_at: str | None = None,
) -> dict[str, Any]:
    """
    ProcessorUnit 임베딩 인덱싱 태스크

    Args:
        ctx: arq 컨텍스트
        processor_id: ProcessorUnit ID
        operation: 작업 종류 ("upsert" | "delete")

    Returns:
        인덱싱 결과
    """
    _record_memory_queue_wait("index_processor_unit", queue_ready_at)
    if not Config.MEMORY_ENABLED:
        return {"status": "skipped", "reason": "MEMORY_ENABLED=false"}
    skip_result = _embedding_readiness_skip_result(operation)
    if skip_result is not None:
        return skip_result

    logger.info(f"[MemoryWorker] Indexing ProcessorUnit: {processor_id} ({operation})")

    try:
        from kait_os_main.core.memory.embedding import TextGenerator, VectorService
        from kait_os_main.core.memory.schemas import EmbeddingLevel, EmbeddingMetadata
        from kait_os_main.core.memory.store.chroma_store import get_processor_store

        processor_store = ctx.get("processor_store")
        if not processor_store:
            processor_store = get_processor_store(Config.CHROMA_PERSIST_DIR)

        if operation == "delete":
            await processor_store.delete(ids=[processor_id])
            logger.info(f"[MemoryWorker] Deleted ProcessorUnit from index: {processor_id}")
            return {"status": "deleted", "processor_id": processor_id}

        from sqlalchemy import select

        import kait_os_main.db_models  # noqa: F401
        from kait_os_main.db_models.cognitive_architecture import ProcessorUnit
        from kait_os_main.db_models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            result = await db.execute(select(ProcessorUnit).where(ProcessorUnit.processor_id == UUID(processor_id)))
            processor = result.scalar_one_or_none()

            if not processor:
                return {"status": "error", "reason": "ProcessorUnit not found"}

            # 임베딩 텍스트 생성 (pure CPU)
            text_generator = TextGenerator()
            embedding_text = text_generator.generate_processor_text(processor)
            processor_name = processor.name

            # 메타데이터 생성
            metadata = EmbeddingMetadata(
                level=EmbeddingLevel.PROCESSOR,
                target_id=processor_id,
                user_id=str(processor.user_id),
                name=processor.name,
                description=processor.description,
                category=getattr(processor, "category", None),
                processor_type=processor.processor_type,
            )

        # DB phase closed before external I/O (embedding network call + chroma write).
        vector_service = VectorService()
        embedding = await vector_service.embed_text(embedding_text)

        # ChromaDB 저장
        await processor_store.add(
            ids=[processor_id],
            embeddings=[embedding],
            metadatas=[metadata.to_chroma_metadata()],
            documents=[embedding_text],
        )

        logger.info(f"[MemoryWorker] Indexed ProcessorUnit: {processor_name}")
        return {
            "status": "indexed",
            "processor_id": processor_id,
            "name": processor_name,
            "text_length": len(embedding_text),
        }

    except Exception as e:
        logger.error(f"[MemoryWorker] Error indexing ProcessorUnit {processor_id}: {e}")
        return {"status": "error", "reason": str(e)}


async def index_execution_run(
    ctx: dict[str, Any],
    execution_id: str,
    queue_ready_at: str | None = None,
) -> dict[str, Any]:
    """
    ExecutionState (실행 로그) 임베딩 인덱싱 태스크

    성공/실패 패턴을 학습하여 Quality Score 계산에 사용

    Args:
        ctx: arq 컨텍스트
        execution_id: ExecutionState ID

    Returns:
        인덱싱 결과
    """
    _record_memory_queue_wait("index_execution_run", queue_ready_at)
    if not Config.MEMORY_ENABLED:
        return {"status": "skipped", "reason": "MEMORY_ENABLED=false"}
    skip_result = _embedding_readiness_skip_result()
    if skip_result is not None:
        return skip_result

    logger.info(f"[MemoryWorker] Indexing ExecutionRun: {execution_id}")

    try:
        from kait_os_main.core.memory.embedding import TextGenerator, VectorService
        from kait_os_main.core.memory.schemas import EmbeddingLevel, EmbeddingMetadata
        from kait_os_main.core.memory.store.chroma_store import get_run_store

        run_store = ctx.get("run_store")
        if not run_store:
            run_store = get_run_store(Config.CHROMA_PERSIST_DIR)

        from sqlalchemy import select

        import kait_os_main.db_models  # noqa: F401
        from kait_os_main.db_models.database import AsyncSessionLocal
        from kait_os_main.db_models.execution_state import ExecutionState

        async with AsyncSessionLocal() as db:
            result = await db.execute(select(ExecutionState).where(ExecutionState.execution_id == UUID(execution_id)))
            execution = result.scalar_one_or_none()

            if not execution:
                return {"status": "error", "reason": "ExecutionState not found"}

            # 완료된 실행만 인덱싱 (품질 계산용)
            if execution.status not in EXECUTION_TERMINAL_STATUSES:
                return {"status": "skipped", "reason": f"status={execution.status}"}

            # 임베딩 텍스트 생성 (pure CPU)
            text_generator = TextGenerator()
            embedding_text = text_generator.generate_execution_text(execution)

            # 품질 점수 계산 (pure CPU)
            quality_score = _calculate_quality_score(execution)

            # 메타데이터 생성
            metadata = EmbeddingMetadata(
                level=EmbeddingLevel.RUN,
                target_id=execution_id,
                user_id=str(execution.user_id),
                name=f"Execution {execution.status}",
                quality_score=quality_score,
                ai_instance_id=str(execution.ai_instance_id) if execution.ai_instance_id else None,
                status=execution.status,
            )

        # DB phase closed before external I/O (embedding network call + chroma write).
        vector_service = VectorService()
        embedding = await vector_service.embed_text(embedding_text)

        # ChromaDB 저장
        await run_store.add(
            ids=[execution_id],
            embeddings=[embedding],
            metadatas=[metadata.to_chroma_metadata()],
            documents=[embedding_text],
        )

        logger.info(f"[MemoryWorker] Indexed ExecutionRun: {execution_id} (quality={quality_score:.2f})")
        return {
            "status": "indexed",
            "execution_id": execution_id,
            "quality_score": quality_score,
            "text_length": len(embedding_text),
        }

    except Exception as e:
        logger.error(f"[MemoryWorker] Error indexing ExecutionRun {execution_id}: {e}")
        return {"status": "error", "reason": str(e)}


async def index_neural_imprint(
    ctx: dict[str, Any],
    imprint_id: str,
    operation: str = "upsert",
    queue_ready_at: str | None = None,
) -> dict[str, Any]:
    """
    NeuralImprint (Corpus 지식 노드) 임베딩 인덱싱 태스크

    Contextual Retrieval 방식 사용:
    - 마크다운 구조 인식 분할
    - 각 블록에 문맥 주입 (문서:X > 섹션:Y > 내용:Z)
    - 블록별 독립 벡터 저장

    Args:
        ctx: arq 컨텍스트
        imprint_id: NeuralImprint ID
        operation: 작업 종류 ("upsert" | "delete")

    Returns:
        인덱싱 결과
    """
    _record_memory_queue_wait("index_neural_imprint", queue_ready_at)
    # Corpus is the ``process`` scope, so its write switch is the stored override
    # rather than the bare config flag. Deletion is exempt: switching writes off
    # must stop new vectors, not strand the ones already stored.
    if operation != "delete":
        from kait_os_main.core.common.corpus_embedding_scope import (
            corpus_write_skip_reason,
            ensure_corpus_switches_fresh,
        )

        # This worker is its own process, so the backend's startup warm-up never
        # reaches it and the cache drops entries after the TTL. Without a refresh
        # a stored override would be honoured for one TTL and then silently lost.
        await ensure_corpus_switches_fresh()
        skip_reason = corpus_write_skip_reason()
        if skip_reason:
            return {"status": "skipped", "reason": skip_reason}
    skip_result = _embedding_readiness_skip_result(operation)
    if skip_result is not None:
        return skip_result

    logger.info(f"[MemoryWorker] Indexing NeuralImprint: {imprint_id} ({operation})")

    try:
        from kait_os_main.core.memory.embedding import TextGenerator, VectorService
        from kait_os_main.core.memory.store.chroma_store import get_corpus_store

        corpus_store = ctx.get("corpus_store")
        if not corpus_store:
            corpus_store = get_corpus_store(Config.CHROMA_PERSIST_DIR)

        if operation == "delete":
            # 해당 imprint의 모든 블록 삭제 (imprint_id 필터로)
            await corpus_store.delete(where={"imprint_id": imprint_id})
            # 레거시 단일 벡터도 삭제
            try:
                await corpus_store.delete(ids=[imprint_id])
            except Exception as e:
                logger.debug(f"[MemoryWorker] Legacy vector delete skipped (may not exist): {e}")
            logger.info(f"[MemoryWorker] Deleted NeuralImprint blocks from index: {imprint_id}")
            return {"status": "deleted", "imprint_id": imprint_id}

        from sqlalchemy import select

        import kait_os_main.db_models  # noqa: F401
        from kait_os_main.db_models.corpus import NeuralImprint
        from kait_os_main.db_models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            result = await db.execute(select(NeuralImprint).where(NeuralImprint.imprint_id == UUID(imprint_id)))
            imprint = result.scalar_one_or_none()

            if not imprint:
                return {"status": "error", "reason": "NeuralImprint not found"}

            # 블록 단위로 분할 (Contextual Retrieval) — pure CPU, no external I/O
            text_generator = TextGenerator()
            blocks = text_generator.generate_corpus_blocks(imprint)
            imprint_name = imprint.name
            imprint_user_id = str(imprint.user_id)
            imprint_processor_id = str(imprint.processor_id)
            imprint_type = imprint.imprint_type
            imprint_node_type = imprint.node_type or ""

        if not blocks:
            logger.warning(f"[MemoryWorker] No blocks generated for: {imprint_name}")
            return {"status": "skipped", "reason": "No blocks generated"}

        # DB phase closed before external I/O (chroma delete/add + embedding network calls).
        # 기존 블록 삭제 (upsert를 위해)
        try:
            await corpus_store.delete(where={"imprint_id": imprint_id})
        except Exception as e:
            logger.debug(f"[MemoryWorker] Pre-upsert cleanup skipped: {e}")

        # 각 블록을 개별 임베딩
        vector_service = VectorService()
        indexed_count = 0

        for block in blocks:
            try:
                # 블록 ID: imprint_id + anchor_id
                block_id = f"{imprint_id}_{block['anchor_id']}"

                # 임베딩 벡터 생성 (컨텍스트 주입된 텍스트 사용)
                embedding = await vector_service.embed_text(block["text_for_embedding"])

                # 메타데이터 구성
                block_metadata = {
                    "level": "corpus_block",
                    "target_id": imprint_id,  # 원본 imprint ID
                    "block_id": block_id,
                    "anchor_id": block["anchor_id"],
                    "user_id": imprint_user_id,
                    "processor_id": imprint_processor_id,
                    "imprint_id": imprint_id,
                    "name": imprint_name,
                    "imprint_type": imprint_type,
                    "node_type": imprint_node_type,
                    # 블록 메타데이터
                    "depth": block["metadata"].get("depth", 0),
                    "block_index": block["metadata"].get("block_index", 0),
                    "block_type": block["metadata"].get("block_type", "paragraph"),
                }

                # header_path를 JSON 문자열로 (ChromaDB 제한)
                header_path = block["metadata"].get("header_path", [])
                if header_path:
                    import json

                    block_metadata["header_path"] = json.dumps(header_path)

                # 태그
                tags = block["metadata"].get("tags", [])
                if tags:
                    import json

                    block_metadata["tags"] = json.dumps(tags)

                # 폴더
                folder = block["metadata"].get("folder")
                if folder:
                    block_metadata["folder"] = folder
                path = block["metadata"].get("path")
                if path:
                    block_metadata["path"] = path

                # ChromaDB 저장 (raw_text를 document로)
                await corpus_store.add(
                    ids=[block_id],
                    embeddings=[embedding],
                    metadatas=[block_metadata],
                    documents=[block["raw_text"]],
                )
                indexed_count += 1

            except Exception as block_error:
                logger.warning(f"[MemoryWorker] Failed to index block {block.get('anchor_id')}: {block_error}")

        # DB phase: record the outcome in a fresh short session (no external I/O inside).
        async with AsyncSessionLocal() as db:
            result = await db.execute(select(NeuralImprint).where(NeuralImprint.imprint_id == UUID(imprint_id)))
            imprint = result.scalar_one_or_none()

            if imprint is None:
                logger.warning(
                    "[MemoryWorker] NeuralImprint %s disappeared before status update; %d blocks stored",
                    imprint_id,
                    indexed_count,
                )
                return {
                    "status": "error",
                    "reason": "NeuralImprint not found for status update",
                    "imprint_id": imprint_id,
                    "blocks_count": indexed_count,
                    "total_blocks": len(blocks),
                }

            # DB의 embedding_status 업데이트
            # Marking ``embedded`` with zero stored vectors would hide the node from
            # semantic search forever while claiming success. Keep it ``failed`` so
            # the auto-index sweep retries it instead.
            if indexed_count == 0:
                imprint.embedding_status = "failed"
                imprint.embedded_at = None
                await db.commit()
                logger.error(
                    "[MemoryWorker] Indexed 0/%d blocks for NeuralImprint '%s'; "
                    "leaving status=failed so the sweep retries",
                    len(blocks),
                    imprint_name,
                )
                return {
                    "status": "error",
                    "reason": "no blocks stored",
                    "imprint_id": imprint_id,
                    "blocks_count": 0,
                    "total_blocks": len(blocks),
                }

            imprint.embedding_status = "embedded"
            imprint.vector_id = imprint_id
            # ``neural_imprints.embedded_at`` is TIMESTAMP WITHOUT TIME ZONE, so an
            # aware datetime raises asyncpg DataError and the whole status update
            # is lost even though vectors were written. Every other writer of this
            # column uses a naive UTC value; match them.
            imprint.embedded_at = datetime.utcnow()
            await db.commit()

        logger.info(f"[MemoryWorker] Indexed NeuralImprint '{imprint_name}': {indexed_count}/{len(blocks)} blocks")
        return {
            "status": "indexed",
            "imprint_id": imprint_id,
            "name": imprint_name,
            "blocks_count": indexed_count,
            "total_blocks": len(blocks),
        }

    except Exception as e:
        logger.error(f"[MemoryWorker] Error indexing NeuralImprint {imprint_id}: {e}")
        return {"status": "error", "reason": str(e)}


async def sweep_unindexed_corpus(ctx: dict[str, Any]) -> dict[str, Any]:
    """Index corpus nodes that are eligible but still have no vectors.

    This is the automatic-indexing owner. It sweeps instead of hooking every
    write path because corpus mutations reach durable truth through several
    services, and an enqueue placed inside an uncommitted transaction can hand
    the worker a row it cannot see yet. A sweep also retries ``failed`` nodes,
    so a transient provider error self-heals.

    Eligibility mirrors retrieval: not folder/tag, node-level ``embed_enabled``
    true, and the owning processor's auto-index switch on. A deterministic job
    id makes repeated sweeps coalesce instead of stacking duplicate work while
    a node is still ``raw``.
    """
    from kait_os_main.core.common.corpus_embedding_scope import (
        corpus_write_skip_reason,
        ensure_corpus_switches_fresh,
    )

    await ensure_corpus_switches_fresh()
    skip_reason = corpus_write_skip_reason()
    if skip_reason:
        return {"status": "skipped", "reason": skip_reason}

    skip_result = _embedding_readiness_skip_result()
    if skip_result is not None:
        return skip_result

    limit = max(1, int(getattr(Config, "CORPUS_AUTO_INDEX_SWEEP_LIMIT", 200)))

    try:
        from sqlalchemy import or_, select

        from kait_os_main.core.corpus.auto_index import resolve_corpus_auto_index
        from kait_os_main.core.memory.indexing_hooks import enqueue_corpus_indexing
        from kait_os_main.db_models.cognitive_architecture import ProcessorUnit
        from kait_os_main.db_models.corpus import NeuralImprint
        from kait_os_main.db_models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            processor_rows = await db.execute(select(ProcessorUnit.processor_id, ProcessorUnit.config))
            enabled_processors = {
                str(processor_id)
                for processor_id, processor_config in processor_rows.all()
                if resolve_corpus_auto_index(processor_config).enabled
            }
            if not enabled_processors:
                return {"status": "skipped", "reason": "no processor has auto-index enabled"}

            # NeuralImprint has no created_at/updated_at column, so ordering uses
            # the primary key for a stable pass. Successful nodes leave the
            # candidate set on their own (status flips to embedded), so a fixed
            # order still makes progress instead of starving the tail.
            candidate_rows = await db.execute(
                select(NeuralImprint.imprint_id, NeuralImprint.processor_id)
                .where(
                    NeuralImprint.embed_enabled.is_(True),
                    NeuralImprint.embedding_status.in_(("raw", "failed")),
                    or_(
                        NeuralImprint.node_type.is_(None),
                        NeuralImprint.node_type.notin_(("folder", "tag")),
                    ),
                )
                .order_by(NeuralImprint.imprint_id.asc())
                .limit(limit)
            )
            targets = [
                str(imprint_id)
                for imprint_id, processor_id in candidate_rows.all()
                if str(processor_id) in enabled_processors
            ]

        if not targets:
            return {"status": "idle", "candidates": 0, "enqueued": 0}

        # arq keeps a finished job's id for its result TTL, so a bare
        # ``corpus-auto-index:{id}`` would suppress retries of a failed node for
        # up to an hour. Bucketing by the sweep interval keeps coalescing inside
        # one pass while letting the next pass retry.
        bucket = int(time.time() // max(1, Config.MEMORY_INDEXING_DELAY * 12))
        enqueued = 0
        for imprint_id in targets:
            if await enqueue_corpus_indexing(
                UUID(imprint_id),
                "upsert",
                job_id=f"corpus-auto-index:{bucket}:{imprint_id}",
            ):
                enqueued += 1

        logger.info(
            "[MemoryWorker] Auto-index sweep: %d candidates, %d enqueued",
            len(targets),
            enqueued,
        )
        return {"status": "enqueued", "candidates": len(targets), "enqueued": enqueued}

    except Exception as e:
        logger.error(f"[MemoryWorker] Auto-index sweep failed: {e}")
        return {"status": "error", "reason": str(e)}


async def update_quality_scores(ctx: dict[str, Any]) -> dict[str, Any]:
    """
    품질 점수 일괄 업데이트 (크론 작업)

    최근 실행 결과를 기반으로 AI Instance/ProcessorUnit의 품질 점수를 집계함
    """
    if not Config.MEMORY_ENABLED:
        return {"status": "skipped", "reason": "MEMORY_ENABLED=false"}

    logger.info("[MemoryWorker] Updating quality scores...")

    try:
        from datetime import timedelta

        from sqlalchemy import Integer, func, select

        import kait_os_main.db_models  # noqa: F401
        from kait_os_main.core.memory.store.chroma_store import get_graph_store
        from kait_os_main.db_models.database import AsyncSessionLocal
        from kait_os_main.db_models.execution_state import ExecutionState

        graph_store = ctx.get("graph_store")
        if not graph_store:
            graph_store = get_graph_store(Config.CHROMA_PERSIST_DIR)

        updated_count = 0
        cutoff_date = datetime.now(UTC) - timedelta(days=30)

        async with AsyncSessionLocal() as db:
            # AI Instance별 실행 통계 조회
            stats_query = (
                select(
                    ExecutionState.ai_instance_id,
                    func.count(ExecutionState.execution_id).label("total_runs"),
                    func.sum(
                        func.cast(ExecutionState.status == _EXECUTION_STATUS_VALUES.COMPLETED, Integer)
                    ).label("success_count"),
                    func.avg(func.extract("epoch", ExecutionState.completed_at - ExecutionState.started_at)).label(
                        "avg_duration"
                    ),
                )
                .where(ExecutionState.created_at >= cutoff_date, ExecutionState.status.in_(EXECUTION_TERMINAL_STATUSES))
                .group_by(ExecutionState.ai_instance_id)
            )

            result = await db.execute(stats_query)
            stats = result.fetchall()

            for stat in stats:
                ai_instance_id = stat.ai_instance_id
                if not ai_instance_id:
                    continue

                total_runs, success_count, avg_duration = _coerce_quality_score_inputs(
                    stat.total_runs,
                    stat.success_count,
                    stat.avg_duration,
                )

                if total_runs == 0:
                    continue

                # 품질 점수 계산
                success_rate = success_count / total_runs
                error_rate = 1 - success_rate
                normalized_latency = min(1.0, avg_duration / 60.0)  # 60초 기준

                quality_score = (
                    0.5 * success_rate - 0.2 * error_rate - 0.2 * normalized_latency + 0.5  # 기본값
                )
                quality_score = max(0.0, min(1.0, quality_score))

                # ChromaDB 메타데이터 업데이트
                try:
                    await graph_store.update_metadata(
                        ids=[str(ai_instance_id)],
                        metadatas=[
                            {"quality_score": quality_score, "total_runs": total_runs, "success_rate": success_rate}
                        ],
                    )
                    updated_count += 1
                except Exception as update_error:
                    logger.warning(f"[MemoryWorker] Failed to update quality for {ai_instance_id}: {update_error}")

        logger.info(f"[MemoryWorker] Updated quality scores for {updated_count} AI Instances")
        return {"status": "completed", "updated_count": updated_count}

    except Exception as e:
        logger.error(f"[MemoryWorker] Error updating quality scores: {e}")
        return {"status": "error", "reason": str(e)}


# === Helper Functions ===


def _generate_ai_instance_text(ai_instance) -> str:
    """AI Instance를 임베딩용 텍스트로 변환"""
    parts = [
        f"Name: {ai_instance.name}",
        f"Description: {ai_instance.description or 'No description'}",
        f"Category: {ai_instance.category}",
    ]

    if ai_instance.tags:
        parts.append(f"Tags: {', '.join(ai_instance.tags)}")

    # cognitive_pipeline 구조 요약
    if ai_instance.cognitive_pipeline:
        pipeline = ai_instance.cognitive_pipeline
        nodes = pipeline.get("nodes", {})
        edges = pipeline.get("edges", [])
        parts.append(f"Pipeline: {len(nodes)} nodes, {len(edges)} edges")

        # 노드 타입 요약
        node_types = [n.get("type", "unknown") for n in nodes.values()]
        if node_types:
            type_counts = {}
            for t in node_types:
                type_counts[t] = type_counts.get(t, 0) + 1
            parts.append(f"Node types: {type_counts}")

    return "\n".join(parts)


def _generate_processor_text(processor) -> str:
    """ProcessorUnit를 임베딩용 텍스트로 변환"""
    parts = [
        f"Name: {processor.name}",
        f"Description: {processor.description or 'No description'}",
        f"Type: {processor.processor_type}",
        f"Category: {processor.category}",
    ]

    if processor.allowed_tools:
        parts.append(f"Tools: {', '.join(processor.allowed_tools)}")

    # config 요약
    if processor.config:
        config = processor.config
        if "provider" in config:
            parts.append(f"Provider: {config['provider']}")
        if "model" in config:
            parts.append(f"Model: {config['model']}")

    return "\n".join(parts)


def _generate_execution_text(execution) -> str:
    """ExecutionState를 임베딩용 텍스트로 변환"""
    parts = [
        f"Status: {execution.status}",
        f"Steps: {execution.current_step}/{execution.total_steps}",
    ]

    # 입력 데이터 요약
    if execution.input_data:
        input_text = str(execution.input_data)[:200]
        parts.append(f"Input: {input_text}")

    # 에러 정보
    if execution.error_info:
        error_type = execution.error_info.get("type", "Unknown")
        error_msg = execution.error_info.get("message", "")[:100]
        parts.append(f"Error: {error_type} - {error_msg}")

    return "\n".join(parts)


def _calculate_quality_score(execution) -> float:
    """
    실행 결과로부터 품질 점수 계산

    공식:
    quality_score = (
        0.5 * success_rate      # 성공률 (단일 실행: 1.0 or 0.0)
      - 0.2 * error_rate        # 에러율 (페널티)
      - 0.2 * normalized_latency # 지연시간 (페널티)
      + 0.1 * user_feedback_score # 사용자 피드백 (보너스) - TODO
    )
    """
    score = 0.0

    # 성공/실패
    if execution.status == _EXECUTION_STATUS_VALUES.COMPLETED:
        score += 0.5
    else:
        score -= 0.2  # 에러 페널티

    # 지연시간 (정규화)
    if execution.started_at and execution.completed_at:
        duration = (execution.completed_at - execution.started_at).total_seconds()
        # 60초 기준 정규화 (60초 이상이면 최대 페널티)
        normalized_latency = min(1.0, duration / 60.0)
        score -= 0.2 * normalized_latency
    else:
        score -= 0.1  # 시간 정보 없으면 중간 페널티

    # 재시도 횟수 페널티
    if execution.retry_count > 0:
        retry_penalty = min(0.2, execution.retry_count * 0.05)
        score -= retry_penalty

    # 0.0 ~ 1.0 범위로 클램프
    return max(0.0, min(1.0, score + 0.5))  # 기본 0.5에서 시작


# === Lifecycle Hooks ===


async def startup(ctx: dict[str, Any]) -> None:
    """워커 시작 시 실행"""
    logger.info("[MemoryWorker] Memory worker starting...")
    # Managed-restart v2: freshly verify this worker's durable dispatch admission
    # before any database-affecting startup action, then record the readiness
    # receipt the launcher waits for.  Ordinary launches return None and skip both.
    from kait_os_main.services.execution.managed_restart_worker_readiness import (
        record_worker_component_evidence,
        verify_worker_startup_admission,
    )

    verified_managed_restart_admission = await verify_worker_startup_admission("memory_worker")
    redis = ctx.get("redis")
    if redis is not None:
        await cleanup_orphaned_arq_queue_entries(
            redis,
            logger,
            queue_name=WorkerSettings.queue_name,
        )
    emit_arq_worker_capacity_trace(
        logger,
        worker_name="memory_worker",
        queue_name=WorkerSettings.queue_name,
        max_jobs=WorkerSettings.max_jobs,
        job_timeout=WorkerSettings.job_timeout,
        process_count=int(os.getenv("KAIT_WORKER_PROCESS_COUNT", "1") or "1"),
        process_index=int(os.getenv("KAIT_WORKER_INSTANCE_INDEX", "1") or "1"),
        cron_enabled=bool(WorkerSettings.cron_jobs),
    )

    if not Config.MEMORY_ENABLED:
        logger.warning("[MemoryWorker] MEMORY_ENABLED=false. Worker will skip indexing tasks.")
        # The process is up and admitted; it simply serves no indexing work.
        await record_worker_component_evidence(verified_managed_restart_admission)
        return

    # 의존성 체크
    try:
        from kait_os_main.core.memory import ensure_dependencies

        ensure_dependencies()
    except ImportError as e:
        logger.error(f"[MemoryWorker] Dependency check failed: {e}")
        raise

    # ChromaDB 스토어 초기화 (컨텍스트에 공유하여 재사용)
    from kait_os_main.core.memory.store.chroma_store import (
        get_corpus_store,
        get_graph_store,
        get_processor_store,
        get_run_store,
    )

    persist_dir = Config.CHROMA_PERSIST_DIR
    ctx["graph_store"] = get_graph_store(persist_dir)
    ctx["processor_store"] = get_processor_store(persist_dir)
    ctx["run_store"] = get_run_store(persist_dir)
    ctx["corpus_store"] = get_corpus_store(persist_dir)

    logger.info(f"[MemoryWorker] Memory worker started (CHROMA_MODE={Config.CHROMA_MODE}, persist_dir={persist_dir})")

    # Authoritative readiness recording is the final potentially failing startup
    # action.  Do not add initialization after this boundary.
    await record_worker_component_evidence(verified_managed_restart_admission)


async def shutdown(ctx: dict[str, Any]) -> None:
    """워커 종료 시 실행"""
    logger.info("[MemoryWorker] Memory worker shutting down...")

    # ChromaDB 연결 정리
    # if "chroma" in ctx:
    #     await ctx["chroma"].close()


# === Worker Settings ===


class WorkerSettings:
    """
    arq 워커 설정

    Usage:
        # 로컬 개발
        python -m workers.arq_worker_entrypoint workers.memory_worker.WorkerSettings

        # Docker Compose
        services:
          memory-worker:
            command: python -m workers.arq_worker_entrypoint workers.memory_worker.WorkerSettings
            environment:
              - MEMORY_ENABLED=true
    """

    # Redis 연결 설정
    redis_settings = RedisSettings.from_dsn(Config.REDIS_URL)

    # 등록된 작업 함수들
    functions = [
        index_ai_instance,
        index_processor_unit,
        index_execution_run,
        index_neural_imprint,
        sweep_unindexed_corpus,
    ]

    # Every memory worker must know this cron function because all workers
    # consume the same ARQ queue; ARQ's unique cron job id prevents duplicate
    # enqueue across workers.
    cron_jobs = [
        cron(update_quality_scores, hour={2}, minute=0, unique=True),
        # Auto-index sweep: picks up corpus nodes that are eligible but still raw
        # or failed, so new notes become searchable without manual backfill.
        cron(sweep_unindexed_corpus, minute=set(range(0, 60, 5)), unique=True),
    ]

    # 워커 설정
    max_jobs = max(1, Config.MEMORY_WORKER_MAX_JOBS)
    job_timeout = 300  # 5분 타임아웃
    max_tries = 2  # 최대 재시도 횟수 (임베딩은 멱등하니까 낮게)
    retry_delay = 30  # 재시도 지연(초)

    # 라이프사이클 훅
    on_startup = startup
    on_shutdown = shutdown

    # 큐 이름
    queue_name = Config.MEMORY_QUEUE_NAME

    # 로깅
    @staticmethod
    def log_jobs(ctx: dict[str, Any], jobs: list) -> None:
        """작업 로깅"""
        for job in jobs:
            logger.info(f"[MemoryWorker] Processing job: {job.function} ({job.job_id})")
