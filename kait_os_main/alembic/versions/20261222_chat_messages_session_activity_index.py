"""add chat_messages session-activity covering index

The session list rolls up `max(timestamp) GROUP BY session_id` scoped by
(ai_instance_id, user_id). Measured on live data (2.64M rows, 2026-12-22):
the previous plan used idx_chat_messages_dashboard_activity_cover with
`Filter: ai_instance_id` (459,978 rows removed) and took 1,764 ms; the new
index turns it into an index-only scan at 255 ms (Heap Fetches 0 after
VACUUM).

Revision ID: 20261222_chat_messages_session_activity_index
Revises: 20261219_chat_session_execution_overrides
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "20261222_chat_messages_session_activity_index"
down_revision = "20261219_chat_session_execution_overrides"
branch_labels = None
depends_on = None

_INDEX_NAME = "ix_chat_messages_ai_user_session_ts"

_CREATE_SQL = f"""
    CREATE INDEX CONCURRENTLY IF NOT EXISTS {_INDEX_NAME}
    ON chat_messages (ai_instance_id, user_id, session_id, "timestamp")
"""


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # CONCURRENTLY cannot run inside a transaction block.
    with op.get_context().autocommit_block():
        op.execute(_CREATE_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX_NAME}")
