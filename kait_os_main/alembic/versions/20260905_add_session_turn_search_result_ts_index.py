"""index the session-turn search result timestamp expression

Date-scoped session search filters and orders by the derived turn timestamp
``COALESCE(anchor_message_timestamp, last_message_timestamp, updated_at)``.
The existing ``(user_id, anchor_message_timestamp)`` index cannot serve that
expression when the projection scope is broad, so PostgreSQL scans and detoasts
all rows for the user before applying FTS/trigram predicates.

Revision ID: 20260905_session_turn_search_result_ts
Revises: 20260903_add_session_images
Create Date: 2026-09-05
"""

from __future__ import annotations

from alembic import op
from sqlalchemy import text

revision = "20260905_session_turn_search_result_ts"
down_revision = "20260903_add_session_images"
branch_labels = None
depends_on = None

INDEX_NAME = "idx_session_turn_search_user_result_ts"

_INVALID_INDEX_SQL = """
    SELECT COALESCE(bool_or(NOT index_meta.indisvalid), false)
    FROM pg_index AS index_meta
    JOIN pg_class AS index_class
      ON index_class.oid = index_meta.indexrelid
    WHERE index_meta.indrelid = to_regclass('session_turn_search_documents')
      AND index_class.relname = :index_name
"""

_EXPRESSION_STATS_SQL = """
    SELECT EXISTS (
        SELECT 1
        FROM pg_stats AS stats
        WHERE stats.schemaname = current_schema()
          AND stats.tablename = :index_name
          AND stats.attname = 'coalesce'
    )
"""


def _has_invalid_index(bind) -> bool:
    return bool(bind.execute(text(_INVALID_INDEX_SQL), {"index_name": INDEX_NAME}).scalar())


def _has_expression_statistics(bind) -> bool:
    return bool(bind.execute(text(_EXPRESSION_STATS_SQL), {"index_name": INDEX_NAME}).scalar())


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    invalid_index_exists = _has_invalid_index(bind)
    expression_statistics_exist = False if invalid_index_exists else _has_expression_statistics(bind)
    with op.get_context().autocommit_block():
        # An interrupted concurrent build can leave an invalid same-name index;
        # IF NOT EXISTS would otherwise accept it and preserve the bad state.
        if invalid_index_exists:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX_NAME}")
        op.execute(
            f"""
            CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX_NAME}
            ON session_turn_search_documents (
                user_id,
                COALESCE(anchor_message_timestamp, last_message_timestamp, updated_at)
            )
            """
        )
        # PostgreSQL needs expression statistics before the planner can reliably
        # choose this index. A valid/ready index alone is not sufficient. ANALYZE
        # can be materially slower than the concurrent index build on a table with
        # large existing FTS expressions, so skip it only when a read-only catalog
        # probe proves the expression statistics already exist. The migration
        # client must provide an adequate per-connection statement timeout.
        if not expression_statistics_exist:
            op.execute("ANALYZE session_turn_search_documents")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX_NAME}")
