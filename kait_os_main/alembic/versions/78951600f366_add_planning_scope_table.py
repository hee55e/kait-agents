"""add_planning_scope_table

Revision ID: 78951600f366
Revises: 20260312_add_execution_event_journal
Create Date: 2026-03-20 05:33:27.887043
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision = "78951600f366"
down_revision = "20260312_add_execution_event_journal"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "planning_scopes",
        sa.Column("scope_key", sa.String(), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("ai_instance_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("execution_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("plan_data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["ai_instance_id"], ["ai_instances.ai_instance_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["execution_id"], ["execution_states.execution_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["chat_sessions.session_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("scope_key"),
    )
    op.create_index(op.f("ix_planning_scopes_user_id"), "planning_scopes", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_planning_scopes_user_id"), table_name="planning_scopes")
    op.drop_table("planning_scopes")
