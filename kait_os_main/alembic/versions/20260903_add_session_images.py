"""add session_images table

Revision ID: 20260903_add_session_images
Revises: 20260903_repair_planning_scope_session_identity
Create Date: 2026-09-03

This is an additive schema migration. It does not discover, move, rename, or
backfill image files or rows from another store.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20260903_add_session_images"
down_revision = "20260903_repair_planning_scope_session_identity"
branch_labels = None
depends_on = None


def _uuid_type(bind):
    if bind.dialect.name == "postgresql":
        return postgresql.UUID(as_uuid=True)
    return sa.String(length=36)


def upgrade() -> None:
    bind = op.get_bind()
    uuid_type = _uuid_type(bind)
    op.create_table(
        "session_images",
        sa.Column("image_id", uuid_type, nullable=False),
        sa.Column("session_id", uuid_type, nullable=False),
        sa.Column("user_id", uuid_type, nullable=True),
        sa.Column("filename", sa.String(), nullable=True),
        sa.Column("mime", sa.String(), nullable=True),
        sa.Column("image_base64", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("image_id"),
    )
    op.create_index(op.f("ix_session_images_session_id"), "session_images", ["session_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_session_images_session_id"), table_name="session_images")
    op.drop_table("session_images")
