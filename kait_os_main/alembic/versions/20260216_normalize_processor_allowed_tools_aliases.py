"""normalize processor allowed_tools/config aliases to canonical corpus tool

Revision ID: 20260216_normalize_processor_allowed_tools_aliases
Revises: 20260214_add_social_auth_link_events
Create Date: 2026-02-16
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20260216_normalize_processor_allowed_tools_aliases"
down_revision = "20260214_add_social_auth_link_events"
branch_labels = None
depends_on = None

_CORPUS_ALIAS_NAMES = {
    "corpus",
    "corpus_list",
    "corpus_read",
    "corpus_write",
    "corpus_edit",
    "corpus_delete",
    "corpus_context_projection",
    "corpus_set_active",
    "corpus_bulk",
    "corpus*",
    "corpus_*",
    "corpus.*",
}


def _canonicalize_tool_name(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""

    if raw.lower() in _CORPUS_ALIAS_NAMES:
        return "corpus"
    return raw


def _normalize_tool_name_list(values: Any) -> tuple[Any, bool]:
    if not isinstance(values, list):
        return values, False

    normalized: list[str] = []
    seen: set[str] = set()
    changed = False

    for item in values:
        name = _canonicalize_tool_name(item)
        if not name:
            changed = True
            continue
        if name in seen:
            changed = True
            continue
        seen.add(name)
        normalized.append(name)
        if item != name:
            changed = True

    if normalized != values:
        changed = True
    return normalized, changed


def _normalize_processor_config(value: Any) -> tuple[Any, bool]:
    if not isinstance(value, dict):
        return value, False

    normalized = dict(value)
    changed = False

    for key in ("tools", "allowed_tools"):
        current = normalized.get(key)
        current_normalized, current_changed = _normalize_tool_name_list(current)
        if current_changed:
            normalized[key] = current_normalized
            changed = True

    nested = normalized.get("config")
    if isinstance(nested, dict):
        nested_normalized = dict(nested)
        nested_changed = False
        for key in ("tools", "allowed_tools"):
            current = nested_normalized.get(key)
            current_normalized, current_changed = _normalize_tool_name_list(current)
            if current_changed:
                nested_normalized[key] = current_normalized
                nested_changed = True
        if nested_changed:
            normalized["config"] = nested_normalized
            changed = True

    return normalized, changed


def upgrade() -> None:
    conn = op.get_bind()
    allowed_tools_type = (
        postgresql.ARRAY(sa.Text()) if conn.dialect.name == "postgresql" else sa.JSON()
    )
    processor_id_type = (
        postgresql.UUID(as_uuid=True) if conn.dialect.name == "postgresql" else sa.String()
    )

    processor_units = sa.table(
        "processor_units",
        sa.column("processor_id", processor_id_type),
        sa.column("allowed_tools", allowed_tools_type),
        sa.column("config", sa.JSON()),
    )

    rows = conn.execute(
        sa.select(
            processor_units.c.processor_id,
            processor_units.c.allowed_tools,
            processor_units.c.config,
        )
    ).mappings().all()

    for row in rows:
        values: dict[str, Any] = {}

        normalized_tools, tools_changed = _normalize_tool_name_list(row.get("allowed_tools"))
        if tools_changed:
            values["allowed_tools"] = normalized_tools

        normalized_config, config_changed = _normalize_processor_config(row.get("config"))
        if config_changed:
            values["config"] = normalized_config

        if not values:
            continue

        conn.execute(
            processor_units.update()
            .where(processor_units.c.processor_id == row["processor_id"])
            .values(**values)
        )


def downgrade() -> None:
    # Irreversible data migration:
    # - corpus_* aliases are canonicalized to "corpus"
    # - duplicate/blank entries are removed
    pass
