"""Add sparse personal-session prompt snapshots; no backfill or default change."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261213_session_prompt_pins"
down_revision = "20261208_rag_scope_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    uid = sa.CHAR(36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")
    op.create_table(
        "chat_session_prompt_pins",
        sa.Column("session_id", uid, primary_key=True),
        sa.Column("updated_by_user_id", uid, nullable=False),
        sa.Column("ai_instance_id", uid, nullable=False),
        sa.Column("schema_version", sa.SmallInteger(), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.Column("document", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["session_id"], ["chat_sessions.session_id"], ondelete="CASCADE", name="fk_prompt_pins_session"
        ),
        sa.ForeignKeyConstraint(
            ["updated_by_user_id"], ["users.user_id"], ondelete="CASCADE", name="fk_prompt_pins_editor"
        ),
        sa.ForeignKeyConstraint(
            ["ai_instance_id"], ["ai_instances.ai_instance_id"], ondelete="CASCADE", name="fk_prompt_pins_ai"
        ),
        sa.CheckConstraint("schema_version = 1", name="ck_session_prompt_pins_schema_v1"),
        sa.CheckConstraint("revision >= 1", name="ck_session_prompt_pins_revision_positive"),
    )


def downgrade() -> None:
    op.drop_table("chat_session_prompt_pins")
