"""add user executor config

Revision ID: add_user_executor_config
Revises:
Create Date: 2025-01-21

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "add_user_executor_config"
down_revision = "add_ephemeral_fields"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Create user_executor_configs table
    op.create_table(
        "user_executor_configs",
        sa.Column("config_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("max_iterations", sa.Integer(), nullable=False),
        sa.Column("max_recursive_iterations", sa.Integer(), nullable=False),
        sa.Column("max_self_invokes", sa.Integer(), nullable=False),
        sa.Column("max_message_preview_length", sa.Integer(), nullable=False),
        sa.Column("max_log_summary_length", sa.Integer(), nullable=False),
        sa.Column("max_tool_result_length", sa.Integer(), nullable=False),
        sa.Column("tool_execution_timeout", sa.Integer(), nullable=False),
        sa.Column("llm_request_timeout", sa.Integer(), nullable=False),
        sa.Column("streaming_chunk_size", sa.Integer(), nullable=False),
        sa.Column("enable_streaming", sa.Boolean(), nullable=False),
        sa.Column("debug_messages", sa.Boolean(), nullable=False),
        sa.Column("debug_tool_calls", sa.Boolean(), nullable=False),
        sa.Column("debug_ephemeral_logs", sa.Boolean(), nullable=False),
        sa.Column("api_keys", sa.JSON(), nullable=True),
        sa.Column("custom_settings", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.user_id"],
        ),
        sa.PrimaryKeyConstraint("config_id"),
        sa.UniqueConstraint("user_id"),
    )

    # Create index on user_id for faster lookups
    op.create_index(op.f("ix_user_executor_configs_user_id"), "user_executor_configs", ["user_id"], unique=True)


def downgrade() -> None:
    op.drop_index(op.f("ix_user_executor_configs_user_id"), table_name="user_executor_configs")
    op.drop_table("user_executor_configs")
