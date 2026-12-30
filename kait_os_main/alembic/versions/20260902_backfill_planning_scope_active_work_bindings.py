"""backfill planning scope session bindings and add active-work indexes

Revision ID: 20260902_planning_scope_active_work_bindings
Revises: 20260830_runtime_recovery_history_indexes
Create Date: 2026-09-02
"""

from __future__ import annotations

from alembic import op

revision = "20260902_planning_scope_active_work_bindings"
down_revision = "20260830_runtime_recovery_history_indexes"
branch_labels = None
depends_on = None

_SESSION_SCOPE_PATTERN = (
    r"^session:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(::.*)?$"
)

_INDEXES = {
    "ix_planning_scopes_active_work": """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_planning_scopes_active_work
        ON planning_scopes (user_id, ai_instance_id, updated_at DESC, scope_key DESC)
        INCLUDE (session_id)
        WHERE session_id IS NOT NULL
          AND ai_instance_id IS NOT NULL
    """,
    "ix_execution_states_active_work": """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_execution_states_active_work
        ON execution_states (user_id, ai_instance_id, updated_at DESC, execution_id DESC)
        INCLUDE (session_id, status)
        WHERE session_id IS NOT NULL
          AND status IN ('pending', 'running', 'paused', 'awaiting_input')
    """,
}


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # Restore canonical FK bindings only when the scope key names an existing
    # session owned by the same user. Orphaned historical scope rows remain
    # untouched and are intentionally excluded from active-work projection.
    op.execute(
        f"""
        UPDATE planning_scopes AS planning
        SET session_id = sessions.session_id,
            ai_instance_id = sessions.ai_instance_id
        FROM chat_sessions AS sessions
        WHERE planning.scope_key LIKE 'session:%'
          AND planning.session_id IS NULL
          AND planning.scope_key ~ '{_SESSION_SCOPE_PATTERN}'
          AND sessions.user_id = planning.user_id
          AND sessions.session_id = substring(
                planning.scope_key
                from '^session:([0-9a-fA-F-]{{36}})'
              )::uuid
        """
    )
    op.execute(
        """
        UPDATE planning_scopes AS planning
        SET ai_instance_id = sessions.ai_instance_id
        FROM chat_sessions AS sessions
        WHERE planning.session_id = sessions.session_id
          AND planning.user_id = sessions.user_id
          AND planning.ai_instance_id IS DISTINCT FROM sessions.ai_instance_id
        """
    )

    with op.get_context().autocommit_block():
        for statement in _INDEXES.values():
            op.execute(statement)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    with op.get_context().autocommit_block():
        for index_name in reversed(tuple(_INDEXES)):
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}")
