"""normalize metadata/config aliases to canonical contracts

Revision ID: 20260213_normalize_metadata_contracts
Revises: 20260213_unify_utcp_processor_type
Create Date: 2026-02-13
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20260213_normalize_metadata_contracts"
down_revision = "20260213_unify_utcp_processor_type"
branch_labels = None
depends_on = None

_TOOL_SEGMENT_TYPES = {
    "tool_call",
    "tool_output",
    "tool_result",
    "api_response",
    "native_tool_call",
    "native_tool_result",
}
_TOOL_ALIAS_KEYS = ("args", "arguments")
_USAGE_HINT_KEYS = {
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "prompt_tokens",
    "completion_tokens",
    "cached_tokens",
    "cache_read_input_tokens",
}


def _looks_like_usage_dict(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    return any(key in value for key in _USAGE_HINT_KEYS)


def _normalize_response_segments_dict(value: Any) -> tuple[Any, bool]:
    if not isinstance(value, dict):
        return value, False

    normalized = dict(value)
    changed = False

    tool_calls_value = normalized.get("tool_calls")
    if "tool" not in normalized and tool_calls_value is not None:
        normalized["tool"] = bool(tool_calls_value)
        changed = True

    if "tool_calls" in normalized:
        normalized.pop("tool_calls", None)
        changed = True

    return normalized, changed


def _is_tool_payload(entry: dict[str, Any]) -> bool:
    if "function" in entry and isinstance(entry.get("function"), dict):
        return False

    marker_keys = {
        "tool_name",
        "tool_call_id",
        "tool_args",
        "args",
        "arguments",
        "result",
        "error",
        "output_summary",
        "result_summary",
    }
    return any(key in entry for key in marker_keys)


def _normalize_tool_entry(entry: Any) -> tuple[Any, bool]:
    if not isinstance(entry, dict):
        return entry, False
    if not _is_tool_payload(entry):
        return entry, False

    normalized = dict(entry)
    changed = False

    if normalized.get("tool_args") is None:
        for deprecated_key in _TOOL_ALIAS_KEYS:
            deprecated_value = normalized.get(deprecated_key)
            if deprecated_value is not None:
                normalized["tool_args"] = deprecated_value
                changed = True
                break

    for deprecated_key in _TOOL_ALIAS_KEYS:
        if deprecated_key in normalized:
            normalized.pop(deprecated_key, None)
            changed = True

    return normalized, changed


def _normalize_segment_entry(entry: Any) -> tuple[Any, bool]:
    if not isinstance(entry, dict):
        return entry, False

    segment_type = str(entry.get("type") or "").strip().lower()
    is_tool_segment = (
        segment_type in _TOOL_SEGMENT_TYPES
        or "tool_name" in entry
        or "tool_call_id" in entry
    )
    if not is_tool_segment:
        return entry, False

    return _normalize_tool_entry(entry)


def _normalize_sequence(value: list[Any]) -> tuple[list[Any], bool]:
    changed = False
    normalized_items: list[Any] = []

    for item in value:
        normalized_item, item_changed = _normalize_payload(item)
        normalized_items.append(normalized_item)
        changed = changed or item_changed

    return normalized_items, changed


def _normalize_payload(value: Any) -> tuple[Any, bool]:
    if isinstance(value, list):
        return _normalize_sequence(value)

    if not isinstance(value, dict):
        return value, False

    changed = False
    normalized: dict[str, Any] = {}

    for key, item in value.items():
        if key == "tool_logs" and isinstance(item, list):
            updated_logs: list[Any] = []
            logs_changed = False
            for log in item:
                updated_log, log_changed = _normalize_tool_entry(log)
                updated_logs.append(updated_log)
                logs_changed = logs_changed or log_changed
            normalized[key] = updated_logs
            changed = changed or logs_changed
            continue

        if key in {"cognitiveSegments", "segments"} and isinstance(item, list):
            updated_segments: list[Any] = []
            segments_changed = False
            for segment in item:
                updated_segment, segment_changed = _normalize_segment_entry(segment)
                if not segment_changed:
                    updated_segment, segment_changed = _normalize_payload(segment)
                updated_segments.append(updated_segment)
                segments_changed = segments_changed or segment_changed
            normalized[key] = updated_segments
            changed = changed or segments_changed
            continue

        normalized_item, item_changed = _normalize_payload(item)
        normalized[key] = normalized_item
        changed = changed or item_changed

    response_segments = normalized.get("response_segments")
    if isinstance(response_segments, dict):
        updated_segments, segments_changed = _normalize_response_segments_dict(response_segments)
        if segments_changed:
            normalized["response_segments"] = updated_segments
            changed = True

    token_usage = normalized.get("token_usage")
    usage = normalized.get("usage")
    if isinstance(token_usage, dict) and isinstance(usage, dict) and _looks_like_usage_dict(usage):
        normalized.pop("usage", None)
        changed = True

    return normalized, changed


def _table_has_column(conn: sa.Connection, table_name: str, column_name: str) -> bool:
    inspector = sa.inspect(conn)
    if table_name not in inspector.get_table_names():
        return False
    columns = {column["name"] for column in inspector.get_columns(table_name)}
    return column_name in columns


def _migrate_json_column(
    conn: sa.Connection,
    *,
    table_name: str,
    pk_column: str,
    json_column: str,
) -> int:
    if not (_table_has_column(conn, table_name, pk_column) and _table_has_column(conn, table_name, json_column)):
        return 0

    meta = sa.MetaData()
    table = sa.Table(table_name, meta, autoload_with=conn)

    rows = conn.execute(
        sa.select(table.c[pk_column], table.c[json_column]).where(table.c[json_column].is_not(None))
    ).mappings()

    updated = 0
    for row in rows:
        current_value = row[json_column]
        normalized_value, changed = _normalize_payload(current_value)
        if not changed:
            continue

        conn.execute(
            table.update()
            .where(table.c[pk_column] == row[pk_column])
            .values({json_column: normalized_value})
        )
        updated += 1

    return updated


def upgrade() -> None:
    conn = op.get_bind()

    targets = (
        ("processor_units", "processor_id", "config"),
        ("ai_instances", "ai_instance_id", "cognitive_pipeline"),
        ("ai_templates", "template_id", "cognitive_pipeline"),
        ("ai_templates", "template_id", "processor_configs"),
        ("chat_messages", "message_id", "message_metadata"),
        ("session_history", "id", "session_metadata"),
    )

    for table_name, pk_column, json_column in targets:
        _migrate_json_column(
            conn,
            table_name=table_name,
            pk_column=pk_column,
            json_column=json_column,
        )


def downgrade() -> None:
    # Irreversible data migration:
    # - normalized response_segments.tool_calls -> tool
    # - canonicalized tool arg aliases (args/arguments -> tool_args)
    # - removed redundant usage when token_usage existed
    pass
