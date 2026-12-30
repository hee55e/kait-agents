"""add native Board aggregate tables

Revision ID: 20260719_add_native_board_tables
Revises: 20260718_delegation_evidence_cohorts
Create Date: 2026-07-19
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20260719_add_native_board_tables"
down_revision = "20260718_delegation_evidence_cohorts"
branch_labels = None
depends_on = None

_UUID = sa.CHAR(length=36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")
_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "boards",
        sa.Column("board_id", _UUID, nullable=False),
        sa.Column("user_id", _UUID, nullable=False),
        sa.Column("ai_instance_id", _UUID, nullable=True),
        sa.Column("session_id", _UUID, nullable=True),
        sa.Column("project_id", sa.String(length=255), nullable=True),
        sa.Column("scope", sa.String(length=20), server_default="session", nullable=False),
        sa.Column("scope_key", sa.String(length=255), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("idempotency_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("profile", sa.String(length=40), server_default="general", nullable=False),
        sa.Column("status", sa.String(length=20), server_default="active", nullable=False),
        sa.Column("active_view", sa.String(length=40), server_default="overview", nullable=False),
        sa.Column("active_frame_id", _UUID, nullable=True),
        sa.Column("brief", sa.Text(), nullable=True),
        sa.Column("settings", _JSON, nullable=False),
        sa.Column("current_revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_by_type", sa.String(length=20), server_default="user", nullable=False),
        sa.Column("created_by_id", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("scope IN ('session', 'ai', 'user', 'project')", name="ck_boards_scope"),
        sa.CheckConstraint("status IN ('active', 'archived')", name="ck_boards_status"),
        sa.CheckConstraint("active_view IN ('overview', 'storyboard', 'flow', 'execution')", name="ck_boards_active_view"),
        sa.CheckConstraint("current_revision >= 1", name="ck_boards_current_revision"),
        sa.CheckConstraint("created_by_type IN ('user', 'ai', 'system')", name="ck_boards_created_by_type"),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["ai_instance_id"], ["ai_instances.ai_instance_id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["session_id"], ["chat_sessions.session_id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("board_id"),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_boards_user_idempotency"),
    )
    for name, columns in (
        ("ix_boards_user_id", ["user_id"]),
        ("ix_boards_ai_instance_id", ["ai_instance_id"]),
        ("ix_boards_session_id", ["session_id"]),
        ("ix_boards_project_id", ["project_id"]),
        ("ix_boards_scope_key", ["scope_key"]),
        ("ix_boards_status", ["status"]),
        ("ix_boards_user_updated", ["user_id", "updated_at"]),
        ("ix_boards_user_ai_updated", ["user_id", "ai_instance_id", "updated_at"]),
        ("ix_boards_user_session_updated", ["user_id", "session_id", "updated_at"]),
        ("ix_boards_user_scope_status_updated", ["user_id", "scope_key", "status", "updated_at"]),
    ):
        op.create_index(name, "boards", columns)

    op.create_table(
        "board_frames",
        sa.Column("frame_id", _UUID, nullable=False),
        sa.Column("board_id", _UUID, nullable=False),
        sa.Column("parent_frame_id", _UUID, nullable=True),
        sa.Column("frame_type", sa.String(length=40), nullable=False),
        sa.Column("custom_type", sa.String(length=80), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("content", _JSON, nullable=False),
        sa.Column("layout", _JSON, nullable=False),
        sa.Column("order_key", sa.String(length=80), nullable=True),
        sa.Column("status", sa.String(length=30), server_default="active", nullable=False),
        sa.Column("entity_revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("entity_revision >= 1", name="ck_board_frames_entity_revision"),
        sa.ForeignKeyConstraint(["board_id"], ["boards.board_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["parent_frame_id"], ["board_frames.frame_id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("frame_id"),
    )
    for name, columns in (
        ("ix_board_frames_board_id", ["board_id"]),
        ("ix_board_frames_parent_frame_id", ["parent_frame_id"]),
        ("ix_board_frames_order_key", ["order_key"]),
        ("ix_board_frames_board_order", ["board_id", "order_key", "created_at"]),
        ("ix_board_frames_board_type", ["board_id", "frame_type"]),
    ):
        op.create_index(name, "board_frames", columns)

    op.create_table(
        "board_relations",
        sa.Column("relation_id", _UUID, nullable=False),
        sa.Column("board_id", _UUID, nullable=False),
        sa.Column("source_frame_id", _UUID, nullable=False),
        sa.Column("target_frame_id", _UUID, nullable=False),
        sa.Column("relation_type", sa.String(length=40), nullable=False),
        sa.Column("custom_type", sa.String(length=80), nullable=True),
        sa.Column("label", sa.String(length=255), nullable=True),
        sa.Column("metadata", _JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("source_frame_id <> target_frame_id", name="ck_board_relations_distinct_frames"),

        sa.CheckConstraint(
            "(relation_type = 'custom' AND custom_type IS NOT NULL AND length(trim(custom_type)) > 0) "
            "OR (relation_type <> 'custom' AND custom_type IS NULL)",
            name="ck_board_relations_custom_type",
        ),
        sa.ForeignKeyConstraint(["board_id"], ["boards.board_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_frame_id"], ["board_frames.frame_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["target_frame_id"], ["board_frames.frame_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("relation_id"),
        sa.UniqueConstraint("board_id", "source_frame_id", "target_frame_id", "relation_type", "custom_type", name="uq_board_relations_identity"),
    )
    for name, columns in (
        ("ix_board_relations_board_id", ["board_id"]),
        ("ix_board_relations_source_frame_id", ["source_frame_id"]),
        ("ix_board_relations_target_frame_id", ["target_frame_id"]),
        ("ix_board_relations_board_source_target", ["board_id", "source_frame_id", "target_frame_id"]),
    ):
        op.create_index(name, "board_relations", columns)

    op.create_table(
        "board_attachments",
        sa.Column("attachment_id", _UUID, nullable=False),
        sa.Column("board_id", _UUID, nullable=False),
        sa.Column("frame_id", _UUID, nullable=True),
        sa.Column("attachment_kind", sa.String(length=40), nullable=False),
        sa.Column("role", sa.String(length=40), nullable=False),
        sa.Column("ref_id", sa.String(length=512), nullable=False),
        sa.Column("ref_version", sa.String(length=80), server_default="", nullable=False),
        sa.Column("media_type", sa.String(length=120), nullable=True),
        sa.Column("label", sa.String(length=255), nullable=True),
        sa.Column("caption", sa.Text(), nullable=True),
        sa.Column("metadata", _JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["board_id"], ["boards.board_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["frame_id"], ["board_frames.frame_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("attachment_id"),
        sa.UniqueConstraint("board_id", "frame_id", "attachment_kind", "role", "ref_id", "ref_version", name="uq_board_attachments_identity"),
    )
    for name, columns in (
        ("ix_board_attachments_board_id", ["board_id"]),
        ("ix_board_attachments_frame_id", ["frame_id"]),
        ("ix_board_attachments_board_kind", ["board_id", "attachment_kind"]),
    ):
        op.create_index(name, "board_attachments", columns)

    op.create_table(
        "board_revisions",
        sa.Column("revision_id", _UUID, nullable=False),
        sa.Column("board_id", _UUID, nullable=False),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("parent_revision", sa.Integer(), nullable=True),
        sa.Column("revision_kind", sa.String(length=30), server_default="mutation", nullable=False),
        sa.Column("actor_type", sa.String(length=20), server_default="user", nullable=False),
        sa.Column("actor_id", sa.String(length=255), nullable=True),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("operations", _JSON, nullable=False),
        sa.Column("change_summary", _JSON, nullable=False),
        sa.Column("canonical_snapshot", _JSON, nullable=True),
        sa.Column("snapshot_asset_ref", sa.String(length=512), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("revision_number >= 1", name="ck_board_revisions_number"),
        sa.CheckConstraint("revision_kind IN ('mutation', 'checkpoint', 'restore', 'snapshot_link', 'system')", name="ck_board_revisions_kind"),
        sa.CheckConstraint("actor_type IN ('user', 'ai', 'system')", name="ck_board_revisions_actor_type"),
        sa.ForeignKeyConstraint(["board_id"], ["boards.board_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("revision_id"),
        sa.UniqueConstraint("board_id", "revision_number", name="uq_board_revisions_number"),
    )
    op.create_index("ix_board_revisions_board_id", "board_revisions", ["board_id"])
    op.create_index("ix_board_revisions_board_created", "board_revisions", ["board_id", "created_at"])

    op.create_table(
        "board_mutation_receipts",
        sa.Column("receipt_id", _UUID, nullable=False),
        sa.Column("user_id", _UUID, nullable=False),
        sa.Column("board_id", _UUID, nullable=False),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("receipt", _JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["board_id"], ["boards.board_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("receipt_id"),
        sa.UniqueConstraint(
            "user_id",
            "board_id",
            "action",
            "idempotency_key",
            name="uq_board_mutation_receipts_scope_key",
        ),
    )
    op.create_index("ix_board_mutation_receipts_user_id", "board_mutation_receipts", ["user_id"])
    op.create_index("ix_board_mutation_receipts_board_id", "board_mutation_receipts", ["board_id"])
    op.create_index(
        "ix_board_mutation_receipts_board_created",
        "board_mutation_receipts",
        ["board_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_board_mutation_receipts_board_created", table_name="board_mutation_receipts")
    op.drop_index("ix_board_mutation_receipts_board_id", table_name="board_mutation_receipts")
    op.drop_index("ix_board_mutation_receipts_user_id", table_name="board_mutation_receipts")
    op.drop_table("board_mutation_receipts")

    op.drop_index("ix_board_revisions_board_created", table_name="board_revisions")
    op.drop_index("ix_board_revisions_board_id", table_name="board_revisions")
    op.drop_table("board_revisions")

    op.drop_index("ix_board_attachments_board_kind", table_name="board_attachments")
    op.drop_index("ix_board_attachments_frame_id", table_name="board_attachments")
    op.drop_index("ix_board_attachments_board_id", table_name="board_attachments")
    op.drop_table("board_attachments")

    op.drop_index("ix_board_relations_board_source_target", table_name="board_relations")
    op.drop_index("ix_board_relations_target_frame_id", table_name="board_relations")
    op.drop_index("ix_board_relations_source_frame_id", table_name="board_relations")
    op.drop_index("ix_board_relations_board_id", table_name="board_relations")
    op.drop_table("board_relations")

    op.drop_index("ix_board_frames_board_type", table_name="board_frames")
    op.drop_index("ix_board_frames_board_order", table_name="board_frames")
    op.drop_index("ix_board_frames_order_key", table_name="board_frames")
    op.drop_index("ix_board_frames_parent_frame_id", table_name="board_frames")
    op.drop_index("ix_board_frames_board_id", table_name="board_frames")
    op.drop_table("board_frames")

    op.drop_index("ix_boards_user_scope_status_updated", table_name="boards")
    op.drop_index("ix_boards_user_session_updated", table_name="boards")
    op.drop_index("ix_boards_user_ai_updated", table_name="boards")
    op.drop_index("ix_boards_user_updated", table_name="boards")
    op.drop_index("ix_boards_status", table_name="boards")
    op.drop_index("ix_boards_scope_key", table_name="boards")
    op.drop_index("ix_boards_project_id", table_name="boards")
    op.drop_index("ix_boards_session_id", table_name="boards")
    op.drop_index("ix_boards_ai_instance_id", table_name="boards")
    op.drop_index("ix_boards_user_id", table_name="boards")
    op.drop_table("boards")
