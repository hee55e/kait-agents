"""index session-scoped delegated worker activity lookups

The Studio worker-activity endpoint filters delegated execution rows by the
parent session stored inside ``execution_states.input_data``. On a live table
with about 31k rows / 5 GB of JSON payloads, the two activity lanes each took
about 11 seconds because PostgreSQL had to decompress and inspect every JSONB
value. This partial expression index owns that read path without adding a new
state store or denormalized truth column.

Revision ID: 20260828_delegation_activity_parent_index
Revises: 20260824_session_tool_authorization
Create Date: 2026-08-28
"""

from __future__ import annotations

from alembic import op

revision = "20260828_delegation_activity_parent_index"
down_revision = "20260824_session_tool_authorization"
branch_labels = None
depends_on = None

_INDEX = "ix_execution_states_delegation_parent_activity"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    with op.get_context().autocommit_block():
        op.execute(
            f"""
            CREATE INDEX CONCURRENTLY IF NOT EXISTS {_INDEX}
            ON execution_states (
                user_id,
                ((((input_data -> 'metadata') -> 'delegation') ->> 'parent_session_id')),
                created_at DESC,
                execution_id DESC
            )
            WHERE (((input_data -> 'metadata') ->> 'source') = 'agent_delegate_tool')
              AND ((input_data #> '{{metadata,delegation,track_in_parent_session}}') = 'true'::jsonb)
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX}")
