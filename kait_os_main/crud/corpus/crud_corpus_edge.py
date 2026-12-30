from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import aliased

from kait_os_main.core.corpus.context_projection import normalize_context_projection
from kait_os_main.core.corpus.mutation_lock import lock_corpus_partition_mutation_scope
from kait_os_main.db_models.corpus import CorpusEdge, NeuralImprint


async def _create_edge_unchecked(
    db: AsyncSession,
    processor_id: UUID,
    source_id: UUID,
    target_id: UUID,
    relation_type: str,
    provenance: str = "manual",
    weight: float = 1.0,
    is_directed: bool = False,
) -> CorpusEdge:
    """Persist an already-validated edge. Callers must use create_edge_scoped()."""
    edge = CorpusEdge(
        processor_id=processor_id,
        source_id=source_id,
        target_id=target_id,
        relation_type=relation_type,
        provenance=provenance,
        weight=weight,
        is_directed=is_directed,
    )
    db.add(edge)
    await db.flush()
    await db.refresh(edge)
    return edge


async def _assert_edge_endpoints_scoped(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    source_id: UUID,
    target_id: UUID,
) -> None:
    endpoints_result = await db.execute(
        select(NeuralImprint.imprint_id).where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
            NeuralImprint.imprint_id.in_({source_id, target_id}),
        )
    )
    endpoint_ids = set(endpoints_result.scalars().all())
    if source_id not in endpoint_ids:
        raise ValueError("Corpus edge source must belong to the same user + processor partition.")
    if target_id not in endpoint_ids:
        raise ValueError("Corpus edge target must belong to the same user + processor partition.")


async def assert_part_of_edge_acyclic_scoped(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    source_id: UUID,
    target_id: UUID,
) -> None:
    """Reject a self-parent or descendant-parent hierarchy edge in one partition."""
    await lock_corpus_partition_mutation_scope(
        db,
        user_id=user_id,
        processor_id=processor_id,
    )
    await _assert_edge_endpoints_scoped(
        db,
        user_id=user_id,
        processor_id=processor_id,
        source_id=source_id,
        target_id=target_id,
    )
    if source_id == target_id:
        raise ValueError("Corpus part_of hierarchy cannot parent an imprint to itself.")

    source = aliased(NeuralImprint)
    target = aliased(NeuralImprint)
    edges_result = await db.execute(
        select(CorpusEdge.source_id, CorpusEdge.target_id)
        .join(source, source.imprint_id == CorpusEdge.source_id)
        .join(target, target.imprint_id == CorpusEdge.target_id)
        .where(
            CorpusEdge.processor_id == processor_id,
            func.lower(CorpusEdge.relation_type) == "part_of",
            source.user_id == user_id,
            source.processor_id == processor_id,
            target.user_id == user_id,
            target.processor_id == processor_id,
        )
    )
    parents_by_child: dict[UUID, set[UUID]] = {}
    for child_id, parent_id in edges_result.all():
        parents_by_child.setdefault(child_id, set()).add(parent_id)

    pending = [target_id]
    visited: set[UUID] = set()
    while pending:
        current_id = pending.pop()
        if current_id == source_id:
            raise ValueError(
                "Corpus part_of hierarchy would create a cycle because the proposed "
                "parent is already a descendant."
            )
        if current_id in visited:
            continue
        visited.add(current_id)
        pending.extend(parents_by_child.get(current_id, ()))


async def create_edge_scoped(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    source_id: UUID,
    target_id: UUID,
    relation_type: str,
    provenance: str = "manual",
    weight: float = 1.0,
    is_directed: bool = False,
    deduplicate: bool = False,
) -> CorpusEdge | None:
    """Create an edge only when both endpoints belong to one corpus partition."""
    if str(relation_type or "").strip().lower() == "part_of":
        await assert_part_of_edge_acyclic_scoped(
            db,
            user_id=user_id,
            processor_id=processor_id,
            source_id=source_id,
            target_id=target_id,
        )
    else:
        await lock_corpus_partition_mutation_scope(
            db,
            user_id=user_id,
            processor_id=processor_id,
        )
        await _assert_edge_endpoints_scoped(
            db,
            user_id=user_id,
            processor_id=processor_id,
            source_id=source_id,
            target_id=target_id,
        )

    if deduplicate:
        existing = await db.execute(
            select(CorpusEdge).where(
                CorpusEdge.processor_id == processor_id,
                CorpusEdge.source_id == source_id,
                CorpusEdge.target_id == target_id,
                CorpusEdge.relation_type == relation_type,
            )
        )
        if existing.scalar_one_or_none() is not None:
            return None

    return await _create_edge_unchecked(
        db=db,
        processor_id=processor_id,
        source_id=source_id,
        target_id=target_id,
        relation_type=relation_type,
        provenance=provenance,
        weight=weight,
        is_directed=is_directed,
    )


async def get_edge(db: AsyncSession, edge_id: UUID) -> CorpusEdge | None:
    result = await db.execute(select(CorpusEdge).where(CorpusEdge.edge_id == edge_id))
    return result.scalar_one_or_none()


async def get_edge_scoped(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    edge_id: UUID,
) -> CorpusEdge | None:
    source = aliased(NeuralImprint)
    target = aliased(NeuralImprint)
    result = await db.execute(
        select(CorpusEdge)
        .join(source, source.imprint_id == CorpusEdge.source_id)
        .join(target, target.imprint_id == CorpusEdge.target_id)
        .where(
            CorpusEdge.edge_id == edge_id,
            CorpusEdge.processor_id == processor_id,
            source.user_id == user_id,
            source.processor_id == processor_id,
            target.user_id == user_id,
            target.processor_id == processor_id,
        )
    )
    return result.scalar_one_or_none()


async def get_edges_by_node(db: AsyncSession, node_id: UUID, direction: str = "both") -> list[CorpusEdge]:
    conditions = []
    if direction in ("outgoing", "both"):
        conditions.append(CorpusEdge.source_id == node_id)
    if direction in ("incoming", "both"):
        conditions.append(CorpusEdge.target_id == node_id)
    if not conditions:
        return []

    result = await db.execute(select(CorpusEdge).where(or_(*conditions)))
    return result.scalars().all()


async def get_edges_by_node_scoped(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    node_id: UUID,
    direction: str = "both",
) -> list[CorpusEdge]:
    """Read incident edges only when both endpoints are in one corpus partition."""
    conditions = []
    if direction in ("outgoing", "both"):
        conditions.append(CorpusEdge.source_id == node_id)
    if direction in ("incoming", "both"):
        conditions.append(CorpusEdge.target_id == node_id)
    if not conditions:
        return []

    source = aliased(NeuralImprint)
    target = aliased(NeuralImprint)
    result = await db.execute(
        select(CorpusEdge)
        .join(source, source.imprint_id == CorpusEdge.source_id)
        .join(target, target.imprint_id == CorpusEdge.target_id)
        .where(
            or_(*conditions),
            CorpusEdge.processor_id == processor_id,
            source.user_id == user_id,
            source.processor_id == processor_id,
            target.user_id == user_id,
            target.processor_id == processor_id,
        )
    )
    return result.scalars().all()


async def get_edges_by_processor(db: AsyncSession, processor_id: UUID) -> list[CorpusEdge]:
    result = await db.execute(select(CorpusEdge).where(CorpusEdge.processor_id == processor_id))
    return result.scalars().all()


async def get_edges_by_processor_scoped(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
) -> list[CorpusEdge]:
    source = aliased(NeuralImprint)
    target = aliased(NeuralImprint)
    result = await db.execute(
        select(CorpusEdge)
        .join(source, source.imprint_id == CorpusEdge.source_id)
        .join(target, target.imprint_id == CorpusEdge.target_id)
        .where(
            CorpusEdge.processor_id == processor_id,
            source.user_id == user_id,
            source.processor_id == processor_id,
            target.user_id == user_id,
            target.processor_id == processor_id,
        )
    )
    return result.scalars().all()


async def get_edges_by_processors(db: AsyncSession, processor_ids: list[UUID]) -> list[CorpusEdge]:
    if not processor_ids:
        return []

    result = await db.execute(select(CorpusEdge).where(CorpusEdge.processor_id.in_(processor_ids)))
    return result.scalars().all()


async def get_edges_by_processors_scoped(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_ids: list[UUID],
) -> list[CorpusEdge]:
    if not processor_ids:
        return []

    source = aliased(NeuralImprint)
    target = aliased(NeuralImprint)
    result = await db.execute(
        select(CorpusEdge)
        .join(source, source.imprint_id == CorpusEdge.source_id)
        .join(target, target.imprint_id == CorpusEdge.target_id)
        .where(
            CorpusEdge.processor_id.in_(processor_ids),
            source.user_id == user_id,
            target.user_id == user_id,
            source.processor_id == CorpusEdge.processor_id,
            target.processor_id == CorpusEdge.processor_id,
        )
    )
    return result.scalars().all()


async def delete_edge(db: AsyncSession, edge_id: UUID) -> bool:
    result = await db.execute(select(CorpusEdge).where(CorpusEdge.edge_id == edge_id))
    edge = result.scalar_one_or_none()
    if edge is None:
        return False

    await db.delete(edge)
    await db.flush()
    return True


async def delete_edge_scoped(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    edge_id: UUID,
) -> bool:
    await lock_corpus_partition_mutation_scope(
        db,
        user_id=user_id,
        processor_id=processor_id,
    )
    edge = await get_edge_scoped(
        db,
        user_id=user_id,
        processor_id=processor_id,
        edge_id=edge_id,
    )
    if edge is None:
        return False

    await db.delete(edge)
    await db.flush()
    return True


async def get_graph_data(db: AsyncSession, user_id: UUID, processor_id: UUID) -> dict[str, Any]:
    nodes_result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
        )
    )
    nodes = nodes_result.scalars().all()
    node_ids = {node.imprint_id for node in nodes}

    edges_result = await db.execute(select(CorpusEdge).where(CorpusEdge.processor_id == processor_id))
    scoped_edges = edges_result.scalars().all()
    edges = [
        edge
        for edge in scoped_edges
        if edge.source_id in node_ids and edge.target_id in node_ids
    ]

    return {
        "nodes": [
            {
                "id": str(node.imprint_id),
                "label": node.name,
                "type": node.node_type or "concept",
                "status": node.embedding_status or "raw",
                "context_projection": normalize_context_projection(
                    getattr(node, "context_projection", None),
                    is_on=getattr(node, "is_on", False),
                ),
                "x": node.visual_x,
                "y": node.visual_y,
            }
            for node in nodes
        ],
        "edges": [
            {
                "id": str(edge.edge_id),
                "source": str(edge.source_id),
                "target": str(edge.target_id),
                "type": edge.relation_type,
                "provenance": edge.provenance,
                "weight": edge.weight,
                "directed": edge.is_directed,
            }
            for edge in edges
        ],
    }


async def get_subgraph_scoped(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    seed_ids: list[UUID],
    depth: int = 1,
) -> dict[str, Any]:
    """Return an induced/expanded graph slice inside one user + processor partition.

    ``depth=0`` returns only valid seed nodes and edges whose endpoints are both in
    that seed set. Positive depths add adjacent nodes one hop per level. Every edge
    query joins both endpoints so a malformed cross-partition row cannot leak into
    the viewport graph.
    """
    if not seed_ids:
        return {"nodes": [], "edges": []}

    bounded_depth = max(0, min(int(depth), 3))
    seed_result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
            NeuralImprint.imprint_id.in_(seed_ids),
        )
    )
    seed_nodes = seed_result.scalars().all()
    visited_nodes = {node.imprint_id for node in seed_nodes}
    current_level = set(visited_nodes)

    source = aliased(NeuralImprint)
    target = aliased(NeuralImprint)

    for _ in range(bounded_depth):
        if not current_level:
            break
        edge_result = await db.execute(
            select(CorpusEdge)
            .join(source, source.imprint_id == CorpusEdge.source_id)
            .join(target, target.imprint_id == CorpusEdge.target_id)
            .where(
                CorpusEdge.processor_id == processor_id,
                source.user_id == user_id,
                source.processor_id == processor_id,
                target.user_id == user_id,
                target.processor_id == processor_id,
                or_(
                    CorpusEdge.source_id.in_(current_level),
                    CorpusEdge.target_id.in_(current_level),
                ),
            )
        )
        next_level: set[UUID] = set()
        for edge in edge_result.scalars().all():
            if edge.source_id not in visited_nodes:
                next_level.add(edge.source_id)
            if edge.target_id not in visited_nodes:
                next_level.add(edge.target_id)
        visited_nodes.update(next_level)
        current_level = next_level

    if not visited_nodes:
        return {"nodes": [], "edges": []}

    nodes_result = await db.execute(
        select(NeuralImprint).where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
            NeuralImprint.imprint_id.in_(visited_nodes),
        )
    )
    scoped_nodes = nodes_result.scalars().all()
    scoped_node_ids = {node.imprint_id for node in scoped_nodes}
    if not scoped_node_ids:
        return {"nodes": [], "edges": []}

    source = aliased(NeuralImprint)
    target = aliased(NeuralImprint)
    edges_result = await db.execute(
        select(CorpusEdge)
        .join(source, source.imprint_id == CorpusEdge.source_id)
        .join(target, target.imprint_id == CorpusEdge.target_id)
        .where(
            CorpusEdge.processor_id == processor_id,
            CorpusEdge.source_id.in_(scoped_node_ids),
            CorpusEdge.target_id.in_(scoped_node_ids),
            source.user_id == user_id,
            source.processor_id == processor_id,
            target.user_id == user_id,
            target.processor_id == processor_id,
        )
    )
    return {
        "nodes": scoped_nodes,
        "edges": edges_result.scalars().all(),
    }
