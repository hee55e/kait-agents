"""add corpus revision state read model

Revision ID: 20260626_add_corpus_revision_states
Revises: 20260622_add_delegation_queue_items
Create Date: 2026-06-26
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20260626_add_corpus_revision_states"
down_revision = "20260622_add_delegation_queue_items"
branch_labels = None
depends_on = None


def _uuid_type():
    return postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "corpus_revision_states",
        sa.Column("user_id", _uuid_type(), nullable=False),
        sa.Column("processor_id", _uuid_type(), nullable=False),
        sa.Column("content_revision", sa.String(length=128), server_default="content:v1:0:init", nullable=False),
        sa.Column(
            "embedding_index_revision",
            sa.String(length=128),
            server_default="embedding:v1:0:init",
            nullable=False,
        ),
        sa.Column(
            "search_projection_revision",
            sa.String(length=128),
            server_default="search:v1:0:init",
            nullable=False,
        ),
        sa.Column("content_event_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("embedding_event_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("search_event_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_content_event_id", _uuid_type(), nullable=True),
        sa.Column("last_embedding_event_id", _uuid_type(), nullable=True),
        sa.Column("last_search_event_id", _uuid_type(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "processor_id"),
    )
    op.create_index(
        "ix_corpus_revision_states_user_processor",
        "corpus_revision_states",
        ["user_id", "processor_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_corpus_revision_states_user_processor", table_name="corpus_revision_states")
    op.drop_table("corpus_revision_states")
