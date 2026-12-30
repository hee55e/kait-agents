"""add covering index for dashboard activity metrics

Revision ID: 20260417_add_dashboard_activity_cover_index
Revises: 20260417_add_dashboard_metrics_indexes
Create Date: 2026-04-17 19:25:00
"""

from __future__ import annotations

from alembic import op


revision = "20260417_add_dashboard_activity_cover_index"
down_revision = "20260417_add_dashboard_metrics_indexes"
branch_labels = None
depends_on = None


INDEX_NAME = "idx_chat_messages_dashboard_activity_cover"


def upgrade() -> None:
    op.create_index(
        INDEX_NAME,
        "chat_messages",
        ["user_id", "timestamp"],
        unique=False,
        if_not_exists=True,
        postgresql_include=["session_id", "ai_instance_id", "processing_time_ms"],
    )


def downgrade() -> None:
    op.drop_index(INDEX_NAME, table_name="chat_messages", if_exists=True)
