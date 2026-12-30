"""add delegation queue items

Revision ID: 20260622_add_delegation_queue_items
Revises: 20260617_add_shell_process_tree_identity
Create Date: 2026-06-22
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20260622_add_delegation_queue_items"
down_revision = "20260617_add_shell_process_tree_identity"
branch_labels = None
depends_on = None


def _uuid_type():
    return postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "delegation_queue_items",
        sa.Column("queue_item_id", _uuid_type(), nullable=False),
        sa.Column("user_id", _uuid_type(), nullable=False),
        sa.Column("parent_session_id", _uuid_type(), nullable=False),
        sa.Column("worker_session_id", _uuid_type(), nullable=False),
        sa.Column("worker_ai_id", _uuid_type(), nullable=False),
        sa.Column("root_ticket_id", _uuid_type(), nullable=True),
        sa.Column("after_ticket_id", _uuid_type(), nullable=True),
        sa.Column("launched_ticket_id", _uuid_type(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=50), nullable=False),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("attachments", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("item_metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error_info", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("launched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["after_ticket_id"], ["execution_states.execution_id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["launched_ticket_id"], ["execution_states.execution_id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["parent_session_id"], ["chat_sessions.session_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["root_ticket_id"], ["execution_states.execution_id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["worker_ai_id"], ["ai_instances.ai_instance_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["worker_session_id"], ["chat_sessions.session_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("queue_item_id"),
    )
    op.create_index("ix_delegation_queue_items_user_id", "delegation_queue_items", ["user_id"])
    op.create_index("ix_delegation_queue_items_parent_session_id", "delegation_queue_items", ["parent_session_id"])
    op.create_index("ix_delegation_queue_items_worker_session_id", "delegation_queue_items", ["worker_session_id"])
    op.create_index("ix_delegation_queue_items_worker_ai_id", "delegation_queue_items", ["worker_ai_id"])
    op.create_index("ix_delegation_queue_items_root_ticket_id", "delegation_queue_items", ["root_ticket_id"])
    op.create_index("ix_delegation_queue_items_after_ticket_id", "delegation_queue_items", ["after_ticket_id"])
    op.create_index("ix_delegation_queue_items_launched_ticket_id", "delegation_queue_items", ["launched_ticket_id"])
    op.create_index("ix_delegation_queue_items_status", "delegation_queue_items", ["status"])
    op.create_index("ix_delegation_queue_worker_status_position", "delegation_queue_items", ["worker_session_id", "status", "position"])
    op.create_index("ix_delegation_queue_parent_created", "delegation_queue_items", ["parent_session_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_delegation_queue_parent_created", table_name="delegation_queue_items")
    op.drop_index("ix_delegation_queue_worker_status_position", table_name="delegation_queue_items")
    op.drop_index("ix_delegation_queue_items_status", table_name="delegation_queue_items")
    op.drop_index("ix_delegation_queue_items_launched_ticket_id", table_name="delegation_queue_items")
    op.drop_index("ix_delegation_queue_items_after_ticket_id", table_name="delegation_queue_items")
    op.drop_index("ix_delegation_queue_items_root_ticket_id", table_name="delegation_queue_items")
    op.drop_index("ix_delegation_queue_items_worker_ai_id", table_name="delegation_queue_items")
    op.drop_index("ix_delegation_queue_items_worker_session_id", table_name="delegation_queue_items")
    op.drop_index("ix_delegation_queue_items_parent_session_id", table_name="delegation_queue_items")
    op.drop_index("ix_delegation_queue_items_user_id", table_name="delegation_queue_items")
    op.drop_table("delegation_queue_items")
