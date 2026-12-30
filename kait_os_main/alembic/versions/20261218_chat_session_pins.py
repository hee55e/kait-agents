"""Add owner-pinned session state; existing sessions default to unpinned."""

import sqlalchemy as sa

from alembic import op

revision = "20261218_chat_session_pins"
down_revision = "20261217_ai_trigger_gate"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "chat_sessions",
        sa.Column("is_pinned", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("chat_sessions", sa.Column("pinned_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("chat_sessions", "pinned_at")
    op.drop_column("chat_sessions", "is_pinned")
