"""add social auth link audit events table

Revision ID: 20260214_add_social_auth_link_events
Revises: 20260214_merge_auth_social_ai_instance_heads
Create Date: 2026-02-14
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20260214_add_social_auth_link_events"
down_revision = "20260214_merge_auth_social_ai_instance_heads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_oauth_link_events",
        sa.Column("oauth_link_event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=50), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("provider_subject", sa.String(length=255), nullable=True),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("oauth_link_event_id"),
    )
    op.create_index(
        "idx_user_oauth_link_events_user_created_at",
        "user_oauth_link_events",
        ["user_id", "created_at"],
    )
    op.create_index("idx_user_oauth_link_events_provider", "user_oauth_link_events", ["provider"])
    op.create_index("idx_user_oauth_link_events_action", "user_oauth_link_events", ["action"])


def downgrade() -> None:
    op.drop_index("idx_user_oauth_link_events_action", table_name="user_oauth_link_events")
    op.drop_index("idx_user_oauth_link_events_provider", table_name="user_oauth_link_events")
    op.drop_index("idx_user_oauth_link_events_user_created_at", table_name="user_oauth_link_events")
    op.drop_table("user_oauth_link_events")
