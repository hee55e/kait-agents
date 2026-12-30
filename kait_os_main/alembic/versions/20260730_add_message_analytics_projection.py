"""Materialize the dashboard's analytics classification on chat_messages.

The dashboard derived "is this a real conversation turn / which client / how much usage
does metadata still witness" from ``message_metadata`` on every load. That column is
jsonb and routinely TOASTed (measured on live data: 44% of user rows over 2 KB, largest
3.1 MB), and jsonb has no partial read — so reading one key decompressed the whole
datum. Measured on the same rows, the three affected aggregates cost 2,132 / 2,487 /
2,896 ms derived versus 3.4 / 5.6 / 39.1 ms from small columns, with identical answers.

``analytics_rules_version`` stores a fingerprint of the classification vocabulary, so a
rules change makes every previously-written row detectably stale instead of silently
wrong. Readers count stale rows in the same pass that reads the values and fall back to
deriving from metadata when that count is non-zero.

All five columns are nullable with no default, so the ALTER is catalog-only and does not
rewrite the table. The indexes are created CONCURRENTLY so no dashboard or write path
blocks on them.

Revision ID: 20260730_add_message_analytics_projection
Revises: 20260729_add_processor_config_presets
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260730_add_message_analytics_projection"
down_revision = "20260729_add_processor_config_presets"
branch_labels = None
depends_on = None

_PROJECTION_COLUMNS: tuple[tuple[str, sa.types.TypeEngine], ...] = (
    ("is_conversation_turn", sa.Boolean()),
    ("analytics_client", sa.String(length=32)),
    ("witnessed_input_tokens", sa.Integer()),
    ("witnessed_output_tokens", sa.Integer()),
    ("analytics_rules_version", sa.String(length=16)),
)

_ACTIVITY_INDEX = "idx_chat_messages_dashboard_activity_cover"
_PROJECTION_INDEX = "idx_chat_messages_analytics_projection"


def _existing_columns(bind) -> set[str]:
    inspector = sa.inspect(bind)
    return {column["name"] for column in inspector.get_columns("chat_messages")}


def _existing_indexes(bind) -> set[str]:
    inspector = sa.inspect(bind)
    return {index["name"] for index in inspector.get_indexes("chat_messages")}


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    present = _existing_columns(bind)

    for name, column_type in _PROJECTION_COLUMNS:
        if name not in present:
            op.add_column("chat_messages", sa.Column(name, column_type, nullable=True))

    indexes = _existing_indexes(bind)
    if not is_postgres:
        # SQLite has no CONCURRENTLY and no INCLUDE; plain indexes keep the test
        # databases usable without pretending to mirror the production shape.
        if _PROJECTION_INDEX not in indexes:
            op.create_index(
                _PROJECTION_INDEX,
                "chat_messages",
                ["user_id", "sender_type", "timestamp"],
            )
        return

    # The activity cover index gains `sender_type`: the merged 30d pass needs it next to
    # processing_time_ms, and without it the planner chose a Seq Scan over the 1.5 GB
    # heap (EXPLAIN: 196,685 buffer reads for 546k rows).
    with op.get_context().autocommit_block():
        op.execute(
            f"""
            CREATE INDEX CONCURRENTLY IF NOT EXISTS {_PROJECTION_INDEX}
            ON chat_messages (user_id, sender_type, "timestamp")
            INCLUDE (
                session_id,
                message_order,
                is_conversation_turn,
                analytics_client,
                witnessed_input_tokens,
                witnessed_output_tokens,
                analytics_rules_version
            )
            """
        )
        op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_ACTIVITY_INDEX}_v2 "
                   'ON chat_messages (user_id, "timestamp") '
                   "INCLUDE (session_id, ai_instance_id, processing_time_ms, sender_type)")
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_ACTIVITY_INDEX}")
        op.execute(f"ALTER INDEX {_ACTIVITY_INDEX}_v2 RENAME TO {_ACTIVITY_INDEX}")


def downgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    indexes = _existing_indexes(bind)

    if is_postgres:
        with op.get_context().autocommit_block():
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_PROJECTION_INDEX}")
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_ACTIVITY_INDEX}")
            op.execute(
                f'CREATE INDEX CONCURRENTLY IF NOT EXISTS {_ACTIVITY_INDEX} '
                'ON chat_messages (user_id, "timestamp") '
                "INCLUDE (session_id, ai_instance_id, processing_time_ms)"
            )
    elif _PROJECTION_INDEX in indexes:
        op.drop_index(_PROJECTION_INDEX, table_name="chat_messages")

    present = _existing_columns(bind)
    for name, _ in reversed(_PROJECTION_COLUMNS):
        if name in present:
            op.drop_column("chat_messages", name)
