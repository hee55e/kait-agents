"""drop chat_messages.processor_pipeline

Revision ID: 20260415_drop_chat_messages_processor_pipeline
Revises: 1adfa2235fc8, 20250110_add_gin_index, 20250110_tool_cols, 20251113_add_is_on, 78951600f366, b1234567890a
Create Date: 2026-04-15 07:04:00
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "20260415_drop_chat_messages_processor_pipeline"
down_revision = (
    "1adfa2235fc8",
    "20250110_add_gin_index",
    "20250110_tool_cols",
    "20251113_add_is_on",
    "78951600f366",
    "b1234567890a",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("chat_messages", "processor_pipeline")


def downgrade() -> None:
    op.add_column(
        "chat_messages",
        sa.Column("processor_pipeline", sa.JSON(), nullable=True),
    )
