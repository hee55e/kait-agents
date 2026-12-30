"""add runtime recovery and model-history hot-path indexes

The graph-worker minutely recovery sweep and model-context history reader use
narrow predicates over large JSONB-backed rows. Without matching indexes,
zero-candidate recovery still detoasts thousands of execution rows while
holding the fleet-wide recovery advisory lock, and compaction lookup scans the
whole session history.

Revision ID: 20260830_runtime_recovery_history_indexes
Revises: 20260828_delegation_activity_parent_index
Create Date: 2026-08-30
"""

from __future__ import annotations

from alembic import op

revision = "20260830_runtime_recovery_history_indexes"
down_revision = "20260828_delegation_activity_parent_index"
branch_labels = None
depends_on = None

_INDEXES = {
    "ix_execution_states_worker_fact_continuation_retry": """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_execution_states_worker_fact_continuation_retry
        ON execution_states (updated_at, created_at, execution_id)
        WHERE (input_data ->> 'source') = 'worker_fact_terminal_parent_continuation'
          AND (
            (status = 'failed'
             AND (error_info ->> 'code') = 'WORKER_FACT_CONTINUATION_ENQUEUE_FAILED')
            OR
            (status = 'pending'
             AND (error_info ->> 'code') = 'WORKER_FACT_CONTINUATION_ENQUEUE_RETRYING')
          )
    """,
    "ix_execution_states_restart_worker_fact_reconciliation": """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_execution_states_restart_worker_fact_reconciliation
        ON execution_states (completed_at, updated_at, created_at, execution_id)
        WHERE status = 'interrupted'
          AND (input_data ->> 'source') = 'agent_delegate_tool'
          AND (error_info ->> 'code') = 'EXECUTION_INTERRUPTED_BY_BACKEND_RESTART'
          AND (input_data -> 'metadata' -> 'result_delivery' ->> 'expected_primary_surface') = 'parent_worker_fact'
          AND (
            (input_data -> 'metadata' -> 'restart_interrupted_worker_fact_reconciliation' ->> 'state') IS NULL
            OR
            (input_data -> 'metadata' -> 'restart_interrupted_worker_fact_reconciliation' ->> 'state')
              NOT IN ('reconciled', 'rejected')
          )
    """,
    "ix_execution_event_journal_background_created": """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_execution_event_journal_background_created
        ON execution_event_journal (created_at DESC, journal_id DESC)
        INCLUDE (execution_id, event_type)
        WHERE event_type IN ('tool_background_task', 'shell_background_task')
    """,
    "ix_chat_messages_session_order": """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_chat_messages_session_order
        ON chat_messages (session_id, message_order)
    """,
    "ix_chat_messages_compaction_summary": """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_chat_messages_compaction_summary
        ON chat_messages (session_id, message_order DESC)
        WHERE (message_metadata ->> 'session_compaction_snapshot_id') IS NOT NULL
    """,
}


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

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
