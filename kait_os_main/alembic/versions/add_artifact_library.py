"""Add artifact library table

Revision ID: add_artifact_library
Revises:
Create Date: 2025-01-08
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers
revision = "add_artifact_library"
down_revision = "remove_has_corpus_access"
branch_labels = None
depends_on = None


def upgrade():
    # artifact_type enum already exists, just create the table
    # The enum was likely created during a previous migration or model import

    # Create artifact_library table
    op.create_table(
        "artifact_library",
        sa.Column("artifact_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "artifact_type",
            sa.Enum("image", "audio", "video", "document", "code", "other", name="artifacttype"),
            nullable=False,
        ),
        sa.Column("artifact_url", sa.Text(), nullable=False),
        sa.Column("thumbnail_url", sa.Text(), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=True),
        sa.Column("tool_name", sa.String(length=255), nullable=True),
        sa.Column("processor_name", sa.String(length=255), nullable=True),
        sa.Column("ai_instance_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("file_size", sa.Integer(), nullable=True),
        sa.Column("mime_type", sa.String(length=100), nullable=True),
        sa.Column("extra_metadata", sa.JSON(), nullable=True),
        sa.Column("tags", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.user_id"],
        ),
        sa.PrimaryKeyConstraint("artifact_id"),
    )

    # Create indexes
    op.create_index("idx_artifact_user_id", "artifact_library", ["user_id"])
    op.create_index("idx_artifact_type", "artifact_library", ["artifact_type"])
    op.create_index("idx_artifact_created_at", "artifact_library", ["created_at"])


def downgrade():
    op.drop_index("idx_artifact_created_at", table_name="artifact_library")
    op.drop_index("idx_artifact_type", table_name="artifact_library")
    op.drop_index("idx_artifact_user_id", table_name="artifact_library")
    op.drop_table("artifact_library")

    # Don't drop the enum type as it might be used elsewhere
