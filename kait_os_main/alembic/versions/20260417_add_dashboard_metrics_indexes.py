"""add composite indexes for dashboard metrics query paths

Revision ID: 20260417_add_dashboard_metrics_indexes
Revises: 20260417_add_shell_command_sandbox_column
Create Date: 2026-04-17 18:58:00
"""

from __future__ import annotations

from alembic import op


revision = "20260417_add_dashboard_metrics_indexes"
down_revision = "20260417_add_shell_command_sandbox_column"
branch_labels = None
depends_on = None


CHAT_MESSAGE_USER_TIMESTAMP = "idx_chat_messages_user_timestamp"
CHAT_MESSAGE_USER_SENDER_TIMESTAMP = "idx_chat_messages_user_sender_timestamp"
CHAT_SESSION_USER_CREATED_AT = "idx_chat_sessions_user_created_at"


def upgrade() -> None:
    op.create_index(
        CHAT_MESSAGE_USER_TIMESTAMP,
        "chat_messages",
        ["user_id", "timestamp"],
        unique=False,
        if_not_exists=True,
    )
    op.create_index(
        CHAT_MESSAGE_USER_SENDER_TIMESTAMP,
        "chat_messages",
        ["user_id", "sender_type", "timestamp"],
        unique=False,
        if_not_exists=True,
    )
    op.create_index(
        CHAT_SESSION_USER_CREATED_AT,
        "chat_sessions",
        ["user_id", "created_at"],
        unique=False,
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_index(CHAT_SESSION_USER_CREATED_AT, table_name="chat_sessions", if_exists=True)
    op.drop_index(CHAT_MESSAGE_USER_SENDER_TIMESTAMP, table_name="chat_messages", if_exists=True)
    op.drop_index(CHAT_MESSAGE_USER_TIMESTAMP, table_name="chat_messages", if_exists=True)
