"""unify processor_type aliases to utcp and canonicalize cognitive_pipeline edges

Revision ID: 20260213_unify_utcp_processor_type
Revises: 20260212_add_token_ledger
Create Date: 2026-02-13
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20260213_unify_utcp_processor_type"
down_revision = "20260212_add_token_ledger"
branch_labels = None
depends_on = None


def _extract_target_id(value: Any) -> str | None:
    if isinstance(value, str):
        normalized = value.strip()
        return normalized or None
    if isinstance(value, dict):
        for key in ("node_id", "target", "id"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
    return None


def _normalize_graph_payload(payload: Any) -> tuple[Any, bool]:
    if not isinstance(payload, dict):
        return payload, False

    nodes = payload.get("nodes")
    if not isinstance(nodes, dict):
        return payload, False

    normalized: dict[str, Any] = dict(payload)
    normalized_nodes: dict[str, Any] = {
        node_id: dict(node_data) if isinstance(node_data, dict) else node_data for node_id, node_data in nodes.items()
    }
    normalized["nodes"] = normalized_nodes

    raw_edges = normalized.get("edges")
    edges: list[dict[str, Any]] = [dict(edge) for edge in raw_edges if isinstance(edge, dict)] if isinstance(raw_edges, list) else []
    existing_ids = {str(edge.get("id")) for edge in edges if edge.get("id")}
    migrated_edges: list[dict[str, Any]] = []
    changed = False

    def _next_edge_id(node_id: str, suffix: str) -> str:
        idx = 1
        while True:
            candidate = f"{node_id}_{suffix}_{idx}"
            if candidate not in existing_ids:
                existing_ids.add(candidate)
                return candidate
            idx += 1

    for node_id, node_data in normalized_nodes.items():
        if not isinstance(node_data, dict):
            continue

        raw_processor_type = str(node_data.get("processor_type") or "").strip().lower()
        if raw_processor_type in {"tool", "api"}:
            node_data["processor_type"] = "utcp"
            changed = True

        deprecated_edge = node_data.pop("edge", None)
        if deprecated_edge is not None:
            changed = True

        deprecated_next = node_data.pop("next_node_id", None)
        if "next_node_id" in (nodes.get(node_id) or {}):
            changed = True

        if edges:
            continue

        if isinstance(deprecated_edge, dict):
            edge_type = str(deprecated_edge.get("type") or "linear").strip().lower() or "linear"
            target = _extract_target_id(deprecated_edge.get("target"))
            if target is None:
                raw_targets = deprecated_edge.get("targets")
                if isinstance(raw_targets, list) and raw_targets:
                    target = _extract_target_id(raw_targets[0])
                elif isinstance(raw_targets, dict):
                    for route in raw_targets.values():
                        target = _extract_target_id(route)
                        if target:
                            break
            if target or edge_type != "linear":
                migrated_edges.append(
                    {
                        "id": _next_edge_id(node_id, "migrated_edge"),
                        "source": node_id,
                        "target": target,
                        "type": edge_type,
                        "data": dict(deprecated_edge),
                    }
                )

        next_target = _extract_target_id(deprecated_next)
        if next_target:
            migrated_edges.append(
                {
                    "id": _next_edge_id(node_id, "migrated_linear"),
                    "source": node_id,
                    "target": next_target,
                    "type": "linear",
                    "data": {"type": "linear", "target": next_target},
                }
            )

    if not isinstance(raw_edges, list):
        changed = True
    normalized["edges"] = edges if edges else migrated_edges
    if migrated_edges:
        changed = True

    return normalized, changed


def upgrade() -> None:
    conn = op.get_bind()

    processor_units = sa.table(
        "processor_units",
        sa.column("processor_type", sa.String()),
    )
    conn.execute(
        processor_units.update()
        .where(sa.func.lower(processor_units.c.processor_type).in_(("tool", "api")))
        .values(processor_type="utcp")
    )

    meta = sa.MetaData()
    ai_instances = sa.Table("ai_instances", meta, autoload_with=conn)

    rows = conn.execute(
        sa.select(ai_instances.c.ai_instance_id, ai_instances.c.cognitive_pipeline).where(
            ai_instances.c.cognitive_pipeline.is_not(None)
        )
    ).all()

    for row in rows:
        normalized_graph, changed = _normalize_graph_payload(row.cognitive_pipeline)
        if not changed:
            continue
        conn.execute(
            ai_instances.update()
            .where(ai_instances.c.ai_instance_id == row.ai_instance_id)
            .values(cognitive_pipeline=normalized_graph)
        )


def downgrade() -> None:
    # Irreversible data migration:
    # - deprecated processor_type aliases (tool/api) were canonicalized to utcp
    # - deprecated node-local edge fields were normalized into edges[]
    pass
