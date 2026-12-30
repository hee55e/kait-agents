"""Add private results for existing Personal assistant messages."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "20261125_conversation_results"
down_revision = "20261121_user_profile_gallery"
branch_labels = None
depends_on = None


def upgrade():
    uid = sa.CHAR(36).with_variant(UUID(as_uuid=True), "postgresql")
    op.create_table(
        "conversation_results",
        sa.Column("message_id", uid, sa.ForeignKey("chat_messages.message_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("result_id", uid, nullable=False, unique=True),
        sa.Column("filename", sa.String(160), nullable=False),
        sa.Column("media_type", sa.String(64), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("byte_count", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.CheckConstraint("byte_count > 0 AND byte_count <= 65536", name="ck_conversation_result_byte_count"),
    )


def downgrade():
    op.drop_table("conversation_results")
