from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import case
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from kait_os_main.core.corpus.context_projection import (
    CONTEXT_PROJECTION_CONTENT,
    CONTEXT_PROJECTION_INDEX,
    context_projection_from_is_on,
    is_on_from_context_projection,
    normalize_context_projection,
)
from kait_os_main.db_models.corpus import CorpusEdge, NeuralImprint
from kait_os_main.schemas.corpus import NeuralImprintCreate

from .crud_corpus_shared import cleanup_imprint_vectors


@dataclass(slots=True)
class NeuralImprintSummary:
    imprint_id: UUID
    user_id: UUID
    processor_id: UUID
    imprint_type: str
    name: str
    imprint_metadata: dict[str, Any]
    is_on: bool
    context_projection: str = CONTEXT_PROJECTION_INDEX
    node_type: str | None = "concept"
    embed_enabled: bool = True
    embedding_status: str = "raw"
    content: str | None = None


def _build_imprint_summary(row: Any) -> NeuralImprintSummary:
    mapping = row._mapping if hasattr(row, "_mapping") else row
    metadata = mapping["imprint_metadata"] if isinstance(mapping["imprint_metadata"], dict) else {}
    raw_projection = mapping.get("context_projection") if hasattr(mapping, "get") else None
    context_projection = normalize_context_projection(raw_projection, is_on=mapping["is_on"])
    return NeuralImprintSummary(
        imprint_id=mapping["imprint_id"],
        user_id=mapping["user_id"],
        processor_id=mapping["processor_id"],
        imprint_type=mapping["imprint_type"],
        name=mapping["name"],
        imprint_metadata=metadata,
        is_on=is_on_from_context_projection(context_projection),
        context_projection=context_projection,
        node_type=mapping["node_type"],
        embed_enabled=bool(mapping["embed_enabled"]),
        embedding_status=mapping["embedding_status"] or "raw",
        content=mapping.get("content") if hasattr(mapping, "get") else None,
    )


def _summary_select():
    return select(
        NeuralImprint.imprint_id,
        NeuralImprint.user_id,
        NeuralImprint.processor_id,
        NeuralImprint.imprint_type,
        NeuralImprint.name,
        NeuralImprint.imprint_metadata,
        NeuralImprint.is_on,
        NeuralImprint.context_projection,
        NeuralImprint.node_type,
        NeuralImprint.embed_enabled,
        NeuralImprint.embedding_status,
    )


def _summary_rows_to_objects(rows: list[Any]) -> list[NeuralImprintSummary]:
    return [_build_imprint_summary(row) for row in rows]


async def list_imprint_summaries(
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
) -> list[NeuralImprintSummary]:
    result = await db.execute(
        _summary_select().where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
        )
    )
    return _summary_rows_to_objects(result.all())


async def list_context_imprint_summaries(
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
    *,
    context_lock: bool = False,
) -> list[NeuralImprintSummary]:
    """Load stable-context fields while excluding non-content bodies.

    ``content`` is loaded only for rows projected into the default prompt. Index
    and hidden rows retain current authoritative identity/path/policy metadata,
    but their bodies are deferred so ContextBuilder does not detoast every
    search-only Corpus document on every turn.
    """

    statement = select(
        NeuralImprint.imprint_id,
        NeuralImprint.user_id,
        NeuralImprint.processor_id,
        NeuralImprint.imprint_type,
        NeuralImprint.name,
        NeuralImprint.imprint_metadata,
        NeuralImprint.is_on,
        NeuralImprint.context_projection,
        NeuralImprint.node_type,
        NeuralImprint.embed_enabled,
        NeuralImprint.embedding_status,
        case(
            (
                NeuralImprint.context_projection == CONTEXT_PROJECTION_CONTENT,
                NeuralImprint.content,
            ),
            else_=None,
        ).label("content"),
    ).where(
        NeuralImprint.user_id == user_id,
        NeuralImprint.processor_id == processor_id,
    ).order_by(NeuralImprint.imprint_id)
    if context_lock:
        statement = statement.with_for_update(read=True)

    result = await db.execute(statement)
    return _summary_rows_to_objects(result.all())


async def list_imprint_summaries_for_processors(
    db: AsyncSession,
    user_id: UUID,
    processor_ids: list[UUID],
) -> list[NeuralImprintSummary]:
    if not processor_ids:
        return []

    result = await db.execute(
        _summary_select().where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id.in_(processor_ids),
        )
    )
    return _summary_rows_to_objects(result.all())


async def list_imprint_summaries_for_user(
    db: AsyncSession,
    user_id: UUID,
) -> list[NeuralImprintSummary]:
    result = await db.execute(
        _summary_select().where(
            NeuralImprint.user_id == user_id,
        )
    )
    return _summary_rows_to_objects(result.all())


async def get_imprint_summaries_by_ids(
    db: AsyncSession,
    user_id: UUID,
    imprint_ids: list[UUID],
) -> dict[UUID, NeuralImprintSummary]:
    if not imprint_ids:
        return {}

    result = await db.execute(
        _summary_select().where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.imprint_id.in_(imprint_ids),
        )
    )
    summaries = _summary_rows_to_objects(result.all())
    return {summary.imprint_id: summary for summary in summaries}


async def create_imprint(
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
    imprint_data: NeuralImprintCreate,
) -> NeuralImprint:
    """Create new imprint for a processor."""
    data_dict = imprint_data.model_dump(exclude={"processor_id"})
    data_dict["context_projection"] = normalize_context_projection(
        data_dict.get("context_projection"),
        is_on=data_dict.get("is_on"),
    )
    data_dict["is_on"] = is_on_from_context_projection(data_dict["context_projection"])

    new_imprint = NeuralImprint(
        **data_dict,
        user_id=user_id,
        processor_id=processor_id,
    )
    db.add(new_imprint)
    await db.flush()
    await db.refresh(new_imprint)
    return new_imprint


async def get_imprint(db: AsyncSession, user_id: UUID, imprint_id: UUID) -> NeuralImprint | None:
    result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.imprint_id == imprint_id,
            NeuralImprint.user_id == user_id,
        )
    )
    return result.scalar_one_or_none()


async def get_imprint_scoped(
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
    imprint_id: UUID,
    *,
    for_update: bool = False,
) -> NeuralImprint | None:
    """Read one imprint inside its canonical partition, optionally for mutation.

    ``for_update`` rehydrates identity-map state from the current durable row and
    holds a PostgreSQL write lock until caller commit/rollback. Authoritative
    mutation owners use it so policy canonicalization and persistence observe the
    same predecessor rather than a stale caller snapshot.
    """
    statement = select(NeuralImprint).where(
        NeuralImprint.imprint_id == imprint_id,
        NeuralImprint.user_id == user_id,
        NeuralImprint.processor_id == processor_id,
    )
    if for_update:
        statement = statement.execution_options(populate_existing=True).with_for_update()
    result = await db.execute(statement)
    return result.scalar_one_or_none()


async def list_imprints(db: AsyncSession, user_id: UUID, processor_id: UUID) -> list[NeuralImprint]:
    result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
        )
    )
    return result.scalars().all()


async def list_imprint_observation_rows(db: AsyncSession, user_id: UUID, processor_id: UUID) -> list[Any]:
    """Return only the columns the context corpus sensor hashes.

    ``list_imprints`` loads every column (content, imprint_metadata, ...) as ORM
    entities; the sensor polls every 2s and only needs the five change-detection
    fields. Same rows, same order, same signature payload.
    """
    result = await db.execute(
        select(
            NeuralImprint.imprint_id,
            NeuralImprint.is_on,
            NeuralImprint.context_projection,
            NeuralImprint.embed_enabled,
            NeuralImprint.embedding_status,
        ).where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
        )
    )
    return result.all()


async def list_active_imprints(db: AsyncSession, user_id: UUID, processor_id: UUID) -> list[NeuralImprint]:
    result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
            NeuralImprint.context_projection == CONTEXT_PROJECTION_CONTENT,
        )
    )
    return result.scalars().all()


async def list_enabled_imprints(db: AsyncSession, user_id: UUID, processor_id: UUID) -> list[NeuralImprint]:
    non_embeddable_types = ["folder", "tag"]

    result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
            NeuralImprint.embed_enabled == True,
            ~NeuralImprint.node_type.in_(non_embeddable_types),
        )
    )
    return result.scalars().all()


async def get_imprints_by_ids(
    db: AsyncSession,
    user_id: UUID,
    imprint_ids: list[UUID],
) -> dict[UUID, NeuralImprint]:
    if not imprint_ids:
        return {}

    result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.imprint_id.in_(imprint_ids),
        )
    )
    imprints = result.scalars().all()
    return {imprint.imprint_id: imprint for imprint in imprints}


async def get_imprints_by_ids_scoped(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_ids: list[UUID],
    context_lock: bool = False,
) -> dict[UUID, NeuralImprint]:
    """Hydrate ids only inside one canonical user + processor partition.

    ``context_lock`` is reserved for bounded ContextBuilder reads. It refreshes
    any identity-map state and holds a shared row lock until the caller's
    transaction ends, preventing update/delete between admission and final
    ContextPart construction. General CRUD callers retain the unlocked default.
    """
    if not imprint_ids:
        return {}

    statement = (
        select(NeuralImprint)
        .where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
            NeuralImprint.imprint_id.in_(imprint_ids),
        )
        .order_by(NeuralImprint.imprint_id)
    )
    if context_lock:
        statement = statement.execution_options(populate_existing=True).with_for_update(read=True)

    result = await db.execute(statement)
    imprints = result.scalars().all()
    return {imprint.imprint_id: imprint for imprint in imprints}


async def get_imprints_by_ids_for_processors_scoped(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_ids: list[UUID],
    imprint_ids: list[UUID],
    context_lock: bool = False,
) -> dict[UUID, NeuralImprint]:
    """Hydrate ids only from explicit user-owned processor partitions.

    See :func:`get_imprints_by_ids_scoped` for the bounded context-lock
    contract. Ordering is deterministic so overlapping multi-row context reads
    acquire locks consistently.
    """
    if not processor_ids or not imprint_ids:
        return {}

    statement = (
        select(NeuralImprint)
        .where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id.in_(processor_ids),
            NeuralImprint.imprint_id.in_(imprint_ids),
        )
        .order_by(NeuralImprint.imprint_id)
    )
    if context_lock:
        statement = statement.execution_options(populate_existing=True).with_for_update(read=True)

    result = await db.execute(statement)
    imprints = result.scalars().all()
    return {imprint.imprint_id: imprint for imprint in imprints}


async def update_imprint(db: AsyncSession, user_id: UUID, imprint_id: UUID, imprint_data) -> NeuralImprint | None:
    result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.imprint_id == imprint_id,
            NeuralImprint.user_id == user_id,
        )
    )
    imprint = result.scalar_one_or_none()
    if imprint is None:
        return None

    update_data = imprint_data.model_dump(exclude={"processor_id"}, exclude_none=True)
    if "context_projection" in update_data:
        projection = normalize_context_projection(update_data.get("context_projection"))
        update_data["context_projection"] = projection
        update_data["is_on"] = is_on_from_context_projection(projection)
    elif "is_on" in update_data:
        update_data["context_projection"] = context_projection_from_is_on(update_data.get("is_on"))
        update_data["is_on"] = is_on_from_context_projection(update_data["context_projection"])
    for key, value in update_data.items():
        setattr(imprint, key, value)

    await db.flush()
    await db.refresh(imprint)
    return imprint


async def update_imprint_scoped(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_id: UUID,
    imprint_data,
) -> NeuralImprint | None:
    """Update one imprint only inside its canonical user + processor boundary."""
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

    update_data = imprint_data.model_dump(exclude={"processor_id"}, exclude_none=True)
    if "context_projection" in update_data:
        projection = normalize_context_projection(update_data.get("context_projection"))
        update_data["context_projection"] = projection
        update_data["is_on"] = is_on_from_context_projection(projection)
    elif "is_on" in update_data:
        update_data["context_projection"] = context_projection_from_is_on(update_data.get("is_on"))
        update_data["is_on"] = is_on_from_context_projection(update_data["context_projection"])
    for key, value in update_data.items():
        setattr(imprint, key, value)

    await db.flush()
    await db.refresh(imprint)
    return imprint


async def set_imprint_active(
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
    imprint_id: UUID,
    *,
    is_on: bool,
    cascade: bool = True,
    context_projection: str | None = None,
) -> NeuralImprint | None:
    """Explicitly set imprint activation state.

    This function is idempotent for the requested state and is the mutation
    owner for explicit context_projection callers.
    """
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

    projection = normalize_context_projection(context_projection, is_on=is_on)
    new_state = is_on_from_context_projection(projection)
    imprint.context_projection = projection
    imprint.is_on = new_state

    if cascade and not new_state:
        await _cascade_deactivate_children(
            db,
            user_id,
            processor_id,
            imprint_id,
            target_projection=projection,
        )

    await db.flush()
    await db.refresh(imprint)
    return imprint


async def _cascade_deactivate_children(
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
    parent_id: UUID,
    *,
    target_projection: str = CONTEXT_PROJECTION_INDEX,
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

    children_to_recurse: list[UUID] = []
    for child in children:
        child_projection = normalize_context_projection(
            getattr(child, "context_projection", None),
            is_on=getattr(child, "is_on", False),
        )
        if child_projection == target_projection:
            continue
        child.context_projection = target_projection
        child.is_on = is_on_from_context_projection(target_projection)
        children_to_recurse.append(child.imprint_id)

    for child_id in children_to_recurse:
        await _cascade_deactivate_children(
            db,
            user_id,
            processor_id,
            child_id,
            target_projection=target_projection,
        )


async def delete_imprint(
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
    imprint_id: UUID,
    *,
    recursive: bool = True,
    corpus_store=None,
) -> bool:
    result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.imprint_id == imprint_id,
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
        )
    )
    imprint = result.scalar_one_or_none()
    if imprint is None:
        return False

    if recursive:
        children_edges_result = await db.execute(
            select(CorpusEdge).where(
                CorpusEdge.processor_id == processor_id,
                CorpusEdge.target_id == imprint_id,
                CorpusEdge.relation_type == "part_of",
            )
        )
        children_edges = children_edges_result.scalars().all()
        for edge in children_edges:
            await delete_imprint(
                db,
                user_id,
                processor_id,
                edge.source_id,
                recursive=True,
                corpus_store=corpus_store,
            )

    await cleanup_imprint_vectors(corpus_store, imprint.imprint_id, "delete_imprint")
    await db.delete(imprint)
    await db.flush()
    return True


async def delete_imprints_scoped_exact(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_ids: list[UUID],
    corpus_store=None,
) -> list[UUID]:
    """Delete exactly the caller's locked target set without rediscovering hierarchy."""
    if not imprint_ids:
        return []
    result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
            NeuralImprint.imprint_id.in_(imprint_ids),
        )
    )
    by_id = {imprint.imprint_id: imprint for imprint in result.scalars().all()}
    deleted_ids: list[UUID] = []
    for imprint_id in imprint_ids:
        imprint = by_id.get(imprint_id)
        if imprint is None:
            continue
        await cleanup_imprint_vectors(corpus_store, imprint_id, "delete_imprints_scoped_exact")
        await db.delete(imprint)
        deleted_ids.append(imprint_id)
    await db.flush()
    return deleted_ids


async def find_imprints_by_metadata(
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
    metadata_key: str,
    metadata_value: str,
) -> list[NeuralImprint]:
    from sqlalchemy import text

    query = select(NeuralImprint).where(
        NeuralImprint.user_id == user_id,
        NeuralImprint.processor_id == processor_id,
        text(f"imprint_metadata->>'{metadata_key}' = :metadata_value"),
    )

    result = await db.execute(query, {"metadata_value": metadata_value})
    return result.scalars().all()


async def find_related_summaries(
    db: AsyncSession,
    user_id: UUID,
    processor_id: UUID,
    current_topic: str,
    limit: int = 5,
) -> list[NeuralImprint]:
    _ = current_topic
    result = await db.execute(
        select(NeuralImprint)
        .where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
            NeuralImprint.imprint_type == "memory_summary",
            NeuralImprint.context_projection == CONTEXT_PROJECTION_CONTENT,
        )
        .limit(limit)
    )
    return result.scalars().all()


async def cleanup_imprint_vectors_for_test(
    corpus_store,
    imprint_id: UUID | str,
    context: str,
    include_ids: bool = True,
) -> None:
    """테스트/호환을 위해 cleanup helper 공개."""
    await cleanup_imprint_vectors(corpus_store, imprint_id, context, include_ids=include_ids)
