"""normalize intelligence taxonomy categories to canonical contract

Revision ID: 20260221_normalize_intelligence_taxonomy_categories
Revises: 20260216_normalize_processor_allowed_tools_aliases
Create Date: 2026-02-21
"""

from __future__ import annotations

import re
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20260221_normalize_intelligence_taxonomy_categories"
down_revision = "20260216_normalize_processor_allowed_tools_aliases"
branch_labels = None
depends_on = None

_UNCATEGORIZED = "_uncategorized"
_UNCATEGORIZED_ALIASES = {
    "",
    "none",
    "null",
    "uncategorized",
    "_uncategorized",
}
_CATEGORY_PATTERN = re.compile(r"^[a-z0-9_-]+(?:\.[a-z0-9_-]+)*$")


def _normalize_category(value: Any) -> str:
    text = str(value or "").strip()
    if text.lower() in _UNCATEGORIZED_ALIASES:
        return _UNCATEGORIZED

    text = text.replace("\\", "/")
    text = text.strip("/")
    text = text.replace("/", ".")
    text = re.sub(r"\s+", "_", text)
    text = re.sub(r"\.+", ".", text).strip(".")
    text = text.lower()

    if not text:
        return _UNCATEGORIZED
    if _CATEGORY_PATTERN.fullmatch(text) is None:
        return _UNCATEGORIZED
    return text


def _normalize_table_categories(conn, table_name: str, id_column_name: str, id_type) -> None:
    table = sa.table(
        table_name,
        sa.column(id_column_name, id_type),
        sa.column("category", sa.String()),
    )

    rows = conn.execute(
        sa.select(
            table.c[id_column_name],
            table.c.category,
        )
    ).mappings().all()

    for row in rows:
        current = row.get("category")
        normalized = _normalize_category(current)
        if current == normalized:
            continue

        conn.execute(
            table.update()
            .where(table.c[id_column_name] == row[id_column_name])
            .values(category=normalized)
        )


def upgrade() -> None:
    conn = op.get_bind()
    uuid_type = postgresql.UUID(as_uuid=True) if conn.dialect.name == "postgresql" else sa.String()

    _normalize_table_categories(conn, "processor_units", "processor_id", uuid_type)
    _normalize_table_categories(conn, "ai_instances", "ai_instance_id", uuid_type)


def downgrade() -> None:
    # Irreversible data migration:
    # - mixed separators/uppercase are canonicalized
    # - invalid categories are collapsed to "_uncategorized"
    pass
