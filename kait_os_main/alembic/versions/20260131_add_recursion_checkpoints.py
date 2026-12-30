"""add recursion_checkpoints table

Revision ID: 20260131_recursion_checkpoints
Revises: 20260131_tool_slot_config
Create Date: 2026-01-31
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20260131_recursion_checkpoints"
down_revision = "20260131_tool_slot_config"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "recursion_checkpoints",
        sa.Column("checkpoint_id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ai_instance_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("recursion_id", sa.String(length=64), nullable=False),
        sa.Column("iteration", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("step", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("phase", sa.String(length=64), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    # Indexes
    op.create_index(
        "ix_recursion_checkpoints_session_created",
        "recursion_checkpoints",
        ["session_id", "created_at"],
    )
    op.create_index(
        "ix_recursion_checkpoints_recursion_iter",
        "recursion_checkpoints",
        ["recursion_id", "iteration"],
    )
    op.create_index(
        "ix_recursion_checkpoints_session_id",
        "recursion_checkpoints",
        ["session_id"],
    )
    op.create_index(
        "ix_recursion_checkpoints_ai_instance_id",
        "recursion_checkpoints",
        ["ai_instance_id"],
    )
    op.create_index(
        "ix_recursion_checkpoints_user_id",
        "recursion_checkpoints",
        ["user_id"],
    )
    op.create_index(
        "ix_recursion_checkpoints_phase",
        "recursion_checkpoints",
        ["phase"],
    )

    # Foreign keys
    op.create_foreign_key(
        "fk_recursion_checkpoints_session_id",
        "recursion_checkpoints",
        "chat_sessions",
        ["session_id"],
        ["session_id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_recursion_checkpoints_ai_instance_id",
        "recursion_checkpoints",
        "ai_instances",
        ["ai_instance_id"],
        ["ai_instance_id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_recursion_checkpoints_user_id",
        "recursion_checkpoints",
        "users",
        ["user_id"],
        ["user_id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint("fk_recursion_checkpoints_user_id", "recursion_checkpoints", type_="foreignkey")
    op.drop_constraint("fk_recursion_checkpoints_ai_instance_id", "recursion_checkpoints", type_="foreignkey")
    op.drop_constraint("fk_recursion_checkpoints_session_id", "recursion_checkpoints", type_="foreignkey")

    op.drop_index("ix_recursion_checkpoints_phase", table_name="recursion_checkpoints")
    op.drop_index("ix_recursion_checkpoints_user_id", table_name="recursion_checkpoints")
    op.drop_index("ix_recursion_checkpoints_ai_instance_id", table_name="recursion_checkpoints")
    op.drop_index("ix_recursion_checkpoints_session_id", table_name="recursion_checkpoints")
    op.drop_index("ix_recursion_checkpoints_recursion_iter", table_name="recursion_checkpoints")
    op.drop_index("ix_recursion_checkpoints_session_created", table_name="recursion_checkpoints")

    op.drop_table("recursion_checkpoints")
