"""add Board compaction handoff associations

Revision ID: 20260719_add_board_compaction_handoffs
Revises: 20260719_add_native_board_tables
Create Date: 2026-07-19
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20260719_add_board_compaction_handoffs"
down_revision = "20260719_add_native_board_tables"
branch_labels = None
depends_on = None

_UUID = sa.CHAR(length=36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")
_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "board_compaction_handoffs",
        sa.Column("handoff_id", _UUID, nullable=False),
        sa.Column("board_id", _UUID, nullable=False),
        sa.Column("user_id", _UUID, nullable=False),
        sa.Column("session_id", _UUID, nullable=False),
        sa.Column("snapshot_id", sa.String(length=255), nullable=False),
        sa.Column("basis_revision", sa.Integer(), nullable=False),
        sa.Column("detail", sa.String(length=20), nullable=False),
        sa.Column("selected_frame_ids", _JSON, nullable=False),
        sa.Column("selection_digest", sa.String(length=64), nullable=False),
        sa.Column("projection_digest", sa.String(length=64), nullable=False),
        sa.Column("descriptor_digest", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "basis_revision >= 1",
            name="ck_board_compaction_handoffs_basis_revision",
        ),
        sa.CheckConstraint(
            "detail IN ('brief', 'active', 'selected')",
            name="ck_board_compaction_handoffs_detail",
        ),
        sa.ForeignKeyConstraint(["board_id"], ["boards.board_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["chat_sessions.session_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("handoff_id"),
        sa.UniqueConstraint(
            "board_id",
            "snapshot_id",
            "descriptor_digest",
            name="uq_board_compaction_handoffs_snapshot_descriptor",
        ),
    )
    op.create_index(
        "ix_board_compaction_handoffs_board_id",
        "board_compaction_handoffs",
        ["board_id"],
    )
    op.create_index(
        "ix_board_compaction_handoffs_user_id",
        "board_compaction_handoffs",
        ["user_id"],
    )
    op.create_index(
        "ix_board_compaction_handoffs_session_id",
        "board_compaction_handoffs",
        ["session_id"],
    )
    op.create_index(
        "ix_board_compaction_handoffs_session_created",
        "board_compaction_handoffs",
        ["session_id", "created_at"],
    )
    op.create_index(
        "ix_board_compaction_handoffs_board_snapshot",
        "board_compaction_handoffs",
        ["board_id", "snapshot_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_board_compaction_handoffs_board_snapshot",
        table_name="board_compaction_handoffs",
    )
    op.drop_index(
        "ix_board_compaction_handoffs_session_created",
        table_name="board_compaction_handoffs",
    )
    op.drop_index(
        "ix_board_compaction_handoffs_session_id",
        table_name="board_compaction_handoffs",
    )
    op.drop_index(
        "ix_board_compaction_handoffs_user_id",
        table_name="board_compaction_handoffs",
    )
    op.drop_index(
        "ix_board_compaction_handoffs_board_id",
        table_name="board_compaction_handoffs",
    )
    op.drop_table("board_compaction_handoffs")
