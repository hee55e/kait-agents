"""canonicalize persisted admin compatibility tool bindings

Revision ID: 20260806_canonicalize_admin_tool_bindings
Revises: 20260801_add_token_ledger_request_conditions
Create Date: 2026-08-06
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision = "20260806_canonicalize_admin_tool_bindings"
down_revision = "20260801_add_token_ledger_request_conditions"
branch_labels = None
depends_on = None

_ADMIN_COMPATIBILITY_TOOL_NAMES = {
    "admin_runtime_control",
    "admin_backend_logs",
    "admin_api_catalog",
    "admin_api_schema",
    "admin_api_probe",
}
_TOOL_LIST_KEYS = {"tools", "allowed_tools"}


def _canonicalize_tool_name(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if raw.lower() in _ADMIN_COMPATIBILITY_TOOL_NAMES:
        return "admin"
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


def _normalize_tool_bindings(value: Any, *, parent_key: str | None = None) -> tuple[Any, bool]:
    if isinstance(value, dict):
        normalized: dict[str, Any] = {}
        changed = False
        for key, item in value.items():
            item_normalized, item_changed = _normalize_tool_bindings(item, parent_key=str(key))
            normalized[key] = item_normalized
            changed = changed or item_changed
        return normalized, changed

    if isinstance(value, list):
        if parent_key in _TOOL_LIST_KEYS:
            return _normalize_tool_name_list(value)

        normalized_items: list[Any] = []
        changed = False
        for item in value:
            item_normalized, item_changed = _normalize_tool_bindings(item)
            normalized_items.append(item_normalized)
            changed = changed or item_changed
        return normalized_items, changed

    return value, False


def upgrade() -> None:
    conn = op.get_bind()
    allowed_tools_type = postgresql.ARRAY(sa.Text()) if conn.dialect.name == "postgresql" else sa.JSON()
    processor_id_type = postgresql.UUID(as_uuid=True) if conn.dialect.name == "postgresql" else sa.String()

    processor_units = sa.table(
        "processor_units",
        sa.column("processor_id", processor_id_type),
        sa.column("allowed_tools", allowed_tools_type),
        sa.column("config", sa.JSON()),
        sa.column("config_presets", sa.JSON()),
    )

    rows = conn.execute(
        sa.select(
            processor_units.c.processor_id,
            processor_units.c.allowed_tools,
            processor_units.c.config,
            processor_units.c.config_presets,
        )
    ).mappings().all()

    for row in rows:
        values: dict[str, Any] = {}

        allowed_tools, allowed_tools_changed = _normalize_tool_name_list(row.get("allowed_tools"))
        if allowed_tools_changed:
            values["allowed_tools"] = allowed_tools

        config, config_changed = _normalize_tool_bindings(row.get("config"))
        if config_changed:
            values["config"] = config

        config_presets, config_presets_changed = _normalize_tool_bindings(row.get("config_presets"))
        if config_presets_changed:
            values["config_presets"] = config_presets

        if values:
            conn.execute(
                processor_units.update()
                .where(processor_units.c.processor_id == row["processor_id"])
                .values(**values)
            )


def downgrade() -> None:
    # Irreversible data migration: removed compatibility names cannot be reconstructed
    # after canonicalization and order-preserving deduplication.
    pass
