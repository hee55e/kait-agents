"""add corpus projection reconciliation work items

Revision ID: 20260713_add_corpus_projection_work_items
Revises: 20260712_add_provider_oauth_affinity_insights
Create Date: 2026-07-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260713_add_corpus_projection_work_items"
down_revision = "20260712_add_provider_oauth_affinity_insights"
branch_labels = None
depends_on = None


def _uuid_type():
    return postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "corpus_projection_work_items",
        sa.Column("work_id", _uuid_type(), nullable=False),
        sa.Column("user_id", _uuid_type(), nullable=False),
        sa.Column("processor_id", _uuid_type(), nullable=False),
        sa.Column("imprint_id", _uuid_type(), nullable=True),
        sa.Column("projection_type", sa.String(length=40), server_default="search", nullable=False),
        sa.Column("operation", sa.String(length=40), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("work_id"),
    )
    op.create_index(
        "ix_corpus_projection_work_items_user_id",
        "corpus_projection_work_items",
        ["user_id"],
    )
    op.create_index(
        "ix_corpus_projection_work_items_processor_id",
        "corpus_projection_work_items",
        ["processor_id"],
    )
    op.create_index(
        "ix_corpus_projection_work_items_imprint_id",
        "corpus_projection_work_items",
        ["imprint_id"],
    )
    op.create_index(
        "ix_corpus_projection_work_pending",
        "corpus_projection_work_items",
        ["projection_type", "status", "created_at"],
    )
    op.create_index(
        "ix_corpus_projection_work_scope",
        "corpus_projection_work_items",
        ["user_id", "processor_id", "status"],
    )


def downgrade() -> None:
    op.drop_index("ix_corpus_projection_work_scope", table_name="corpus_projection_work_items")
    op.drop_index("ix_corpus_projection_work_pending", table_name="corpus_projection_work_items")
    op.drop_index("ix_corpus_projection_work_items_imprint_id", table_name="corpus_projection_work_items")
    op.drop_index("ix_corpus_projection_work_items_processor_id", table_name="corpus_projection_work_items")
    op.drop_index("ix_corpus_projection_work_items_user_id", table_name="corpus_projection_work_items")
    op.drop_table("corpus_projection_work_items")
