"""Add the per-session harness thread identity; no backfill or default change."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261218_chat_session_harness_threads"
down_revision = "20261218_chat_session_pins"
branch_labels = None
depends_on = None


def upgrade() -> None:
    uid = sa.CHAR(36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")
    op.create_table(
        "chat_session_harness_threads",
        sa.Column("session_id", uid, primary_key=True),
        sa.Column("processor_id", uid, primary_key=True),
        sa.Column("user_id", uid, nullable=False),
        sa.Column("ai_instance_id", uid, nullable=False),
        sa.Column("thread_id", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["session_id"], ["chat_sessions.session_id"], ondelete="CASCADE", name="fk_harness_thread_session"
        ),
        sa.ForeignKeyConstraint(
            ["processor_id"], ["processor_units.processor_id"], ondelete="CASCADE", name="fk_harness_thread_processor"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.user_id"], ondelete="CASCADE", name="fk_harness_thread_owner"
        ),
        sa.ForeignKeyConstraint(
            ["ai_instance_id"], ["ai_instances.ai_instance_id"], ondelete="CASCADE", name="fk_harness_thread_ai"
        ),
    )
    op.create_index("idx_harness_thread_owner", "chat_session_harness_threads", ["user_id"])


def downgrade() -> None:
    op.drop_index("idx_harness_thread_owner", table_name="chat_session_harness_threads")
    op.drop_table("chat_session_harness_threads")
