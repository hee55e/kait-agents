from __future__ import annotations

import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, case, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from kait_os_main.core.corpus.revision_state import try_bump_corpus_embedding_index_revision
from kait_os_main.db_models.corpus import CorpusEdge, NeuralImprint

from .crud_corpus_shared import cleanup_imprint_vectors

logger = logging.getLogger(__name__)


async def update_embedding_status(
    db: AsyncSession,
    imprint_id: UUID,
    status: str,
    vector_id: str | None = None,
) -> NeuralImprint | None:
    result = await db.execute(select(NeuralImprint).where(NeuralImprint.imprint_id == imprint_id))
    imprint = result.scalar_one_or_none()
    if imprint is None:
        return None

    imprint.embedding_status = status
    if status == "embedded":
        imprint.embedded_at = datetime.utcnow()
    if vector_id:
        imprint.vector_id = vector_id

    await db.flush()
    await try_bump_corpus_embedding_index_revision(
        db,
        user_id=imprint.user_id,
        processor_id=imprint.processor_id,
        event_id=imprint.imprint_id,
        context="update_embedding_status",
    )
    await db.refresh(imprint)
    return imprint


async def update_node_position(db: AsyncSession, imprint_id: UUID, x: float, y: float) -> NeuralImprint | None:
    result = await db.execute(select(NeuralImprint).where(NeuralImprint.imprint_id == imprint_id))
    imprint = result.scalar_one_or_none()
    if imprint is None:
        return None

    imprint.visual_x = x
    imprint.visual_y = y
    await db.flush()
    await db.refresh(imprint)
    return imprint


async def update_node_position_scoped(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_id: UUID,
    x: float,
    y: float,
) -> NeuralImprint | None:
    """Mutate a node position only inside its canonical user + processor partition."""
    result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.imprint_id == imprint_id,
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
        )
    )
    imprint = result.scalar_one_or_none()
    if imprint is None:
        return None

    imprint.visual_x = x
    imprint.visual_y = y
    await db.flush()
    await db.refresh(imprint)
    return imprint


async def toggle_embed_enabled(
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
    imprint_id: UUID,
    embed_enabled: bool,
    *,
    cascade: bool = False,
    corpus_store=None,
) -> NeuralImprint | None:
    result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.imprint_id == imprint_id,
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
        )
    )
    imprint = result.scalar_one_or_none()
    if imprint is None:
        return None

    if not embed_enabled:
        await cleanup_imprint_vectors(corpus_store, imprint.imprint_id, "toggle_embed_enabled")
        imprint.embedding_status = "raw"
        imprint.vector_id = None
        imprint.embedded_at = None

    imprint.embed_enabled = embed_enabled
    imprint.embed_inherited = False

    if cascade:
        await _cascade_embed_setting(
            db,
            user_id,
            processor_id,
            imprint_id,
            embed_enabled,
            corpus_store,
        )

    await db.flush()
    await try_bump_corpus_embedding_index_revision(
        db,
        user_id=user_id,
        processor_id=imprint.processor_id,
        event_id=imprint.imprint_id,
        context="toggle_embed_enabled",
    )
    await db.refresh(imprint)
    return imprint


async def enable_embedding(
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
    imprint_id: UUID,
    *,
    cascade: bool = False,
) -> NeuralImprint | None:
    result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.imprint_id == imprint_id,
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
        )
    )
    imprint = result.scalar_one_or_none()
    if imprint is None:
        return None

    imprint.embed_enabled = True
    imprint.embed_inherited = False
    if cascade:
        await _cascade_embed_setting(db, user_id, processor_id, imprint_id, True)

    await db.flush()
    await try_bump_corpus_embedding_index_revision(
        db,
        user_id=user_id,
        processor_id=imprint.processor_id,
        event_id=imprint.imprint_id,
        context="enable_embedding",
    )
    await db.refresh(imprint)
    return imprint


async def disable_embedding(
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
    imprint_id: UUID,
    *,
    cascade: bool = False,
    corpus_store=None,
) -> NeuralImprint | None:
    result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.imprint_id == imprint_id,
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
        )
    )
    imprint = result.scalar_one_or_none()
    if imprint is None:
        return None

    await cleanup_imprint_vectors(corpus_store, imprint.imprint_id, "disable_embedding")

    imprint.embed_enabled = False
    imprint.embed_inherited = False
    imprint.embedding_status = "raw"
    imprint.vector_id = None
    imprint.embedded_at = None

    if cascade:
        await _cascade_disable_embedding(
            db,
            user_id,
            processor_id,
            imprint_id,
            corpus_store,
        )

    await db.flush()
    await try_bump_corpus_embedding_index_revision(
        db,
        user_id=user_id,
        processor_id=imprint.processor_id,
        event_id=imprint.imprint_id,
        context="disable_embedding",
    )
    await db.refresh(imprint)
    return imprint


async def _cascade_disable_embedding(
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
    parent_id: UUID,
    corpus_store=None,
) -> None:
    children_edges_result = await db.execute(
        select(CorpusEdge).where(
            CorpusEdge.processor_id == processor_id,
            CorpusEdge.target_id == parent_id,
            CorpusEdge.relation_type == "part_of",
        )
    )
    children_edges = children_edges_result.scalars().all()
    if not children_edges:
        return

    child_ids = [edge.source_id for edge in children_edges]
    children_result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.imprint_id.in_(child_ids),
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
        )
    )
    children = children_result.scalars().all()

    chroma_delete_ids: list[str] = []
    children_to_recurse: list[UUID] = []

    for child in children:
        if not child.embed_inherited:
            continue
        chroma_delete_ids.append(str(child.imprint_id))
        child.embed_enabled = False
        child.embedding_status = "raw"
        child.vector_id = None
        child.embedded_at = None
        children_to_recurse.append(child.imprint_id)

    if corpus_store is not None and chroma_delete_ids:
        try:
            await corpus_store.delete(ids=chroma_delete_ids)
        except Exception as exc:
            logger.warning("ChromaDB 자식 임베딩 배치 비활성화 실패: %s", exc)
        for child_id in chroma_delete_ids:
            await cleanup_imprint_vectors(
                corpus_store,
                child_id,
                "cascade_disable_embedding",
                include_ids=False,
            )

    for child_id in children_to_recurse:
        await _cascade_disable_embedding(
            db,
            user_id,
            processor_id,
            child_id,
            corpus_store,
        )


async def _cascade_embed_setting(
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
    parent_id: UUID,
    embed_enabled: bool,
    corpus_store=None,
) -> None:
    children_edges_result = await db.execute(
        select(CorpusEdge).where(
            CorpusEdge.processor_id == processor_id,
            CorpusEdge.target_id == parent_id,
            CorpusEdge.relation_type == "part_of",
        )
    )
    children_edges = children_edges_result.scalars().all()
    if not children_edges:
        return

    child_ids = [edge.source_id for edge in children_edges]
    children_result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.imprint_id.in_(child_ids),
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
        )
    )
    children = children_result.scalars().all()

    chroma_delete_ids: list[str] = []
    children_to_recurse: list[UUID] = []

    for child in children:
        if not child.embed_inherited:
            continue
        if not embed_enabled:
            chroma_delete_ids.append(str(child.imprint_id))
            child.embedding_status = "raw"
            child.vector_id = None
            child.embedded_at = None
        child.embed_enabled = embed_enabled
        children_to_recurse.append(child.imprint_id)

    if not embed_enabled and corpus_store is not None and chroma_delete_ids:
        try:
            await corpus_store.delete(ids=chroma_delete_ids)
        except Exception as exc:
            logger.warning("ChromaDB 자식 임베딩 배치 정리 실패: %s", exc)
        for child_id in chroma_delete_ids:
            await cleanup_imprint_vectors(
                corpus_store,
                child_id,
                "cascade_embed_setting",
                include_ids=False,
            )

    for child_id in children_to_recurse:
        await _cascade_embed_setting(
            db,
            user_id,
            processor_id,
            child_id,
            embed_enabled,
            corpus_store,
        )


async def get_embed_stats(db: AsyncSession, user_id: UUID, processor_id: UUID) -> dict[str, int]:
    result = await db.execute(
        select(
            func.count().label("total"),
            func.count(
                case(
                    (
                        and_(
                            NeuralImprint.embedding_status.in_(("embedded", "mined")),
                            NeuralImprint.embed_enabled == True,
                        ),
                        1,
                    )
                )
            ).label("embedded"),
            func.count(
                case((and_(NeuralImprint.embedding_status == "raw", NeuralImprint.embed_enabled == True), 1))
            ).label("pending"),
            func.count(
                case((and_(NeuralImprint.embedding_status == "failed", NeuralImprint.embed_enabled == True), 1))
            ).label("failed"),
            func.count(case((NeuralImprint.embed_enabled == False, 1))).label("disabled"),
        ).where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
        )
    )
    row = result.one()

    return {
        "total": row.total or 0,
        "embedded": row.embedded or 0,
        "pending": row.pending or 0,
        "failed": row.failed or 0,
        "disabled": row.disabled or 0,
    }
