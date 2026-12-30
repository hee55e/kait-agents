"""add token_ledger table for session/turn token history

Revision ID: 20260212_add_token_ledger
Revises: 20260206_drop_recursion_checkpoints
Create Date: 2026-02-12
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20260212_add_token_ledger"
down_revision = "20260206_drop_recursion_checkpoints"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "token_ledger",
        sa.Column("ledger_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ai_instance_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("sender_type", sa.String(length=32), nullable=False, server_default="ai"),
        sa.Column("message_order", sa.Integer(), nullable=True),
        sa.Column("turn_index", sa.Integer(), nullable=True),
        sa.Column("iteration", sa.Integer(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cached_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reasoning_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cumulative_input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cumulative_output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cumulative_total_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("token_usage", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("token_grid", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("ledger_id"),
    )

    op.create_index("ix_token_ledger_session_id", "token_ledger", ["session_id"])
    op.create_index("ix_token_ledger_user_id", "token_ledger", ["user_id"])
    op.create_index("ix_token_ledger_ai_instance_id", "token_ledger", ["ai_instance_id"])
    op.create_index("ix_token_ledger_message_id", "token_ledger", ["message_id"])
    op.create_index("ix_token_ledger_turn_index", "token_ledger", ["turn_index"])
    op.create_index("ix_token_ledger_created_at", "token_ledger", ["created_at"])
    op.create_index("ix_token_ledger_session_turn_created", "token_ledger", ["session_id", "turn_index", "created_at"])
    op.create_index("ix_token_ledger_session_created", "token_ledger", ["session_id", "created_at"])
    op.create_index("ix_token_ledger_user_created", "token_ledger", ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_table("token_ledger")
