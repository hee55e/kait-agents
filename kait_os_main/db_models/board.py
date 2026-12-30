from __future__ import annotations

from uuid import uuid4

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)

from kait_os_main.db_models.database import Base

from .types import JSONType, UUIDType


class Board(Base):
    __tablename__ = "boards"

    board_id = Column(UUIDType(), primary_key=True, default=uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    ai_instance_id = Column(
        UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="SET NULL"), nullable=True, index=True
    )
    session_id = Column(
        UUIDType(), ForeignKey("chat_sessions.session_id", ondelete="SET NULL"), nullable=True, index=True
    )
    project_id = Column(String(255), nullable=True, index=True)

    scope = Column(String(20), nullable=False, default="session", server_default="session")
    scope_key = Column(String(255), nullable=False, index=True)
    idempotency_key = Column(String(255), nullable=True)
    idempotency_fingerprint = Column(String(64), nullable=True)

    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    profile = Column(String(40), nullable=False, default="general", server_default="general")
    status = Column(String(20), nullable=False, default="active", server_default="active", index=True)
    active_view = Column(String(40), nullable=False, default="overview", server_default="overview")
    active_frame_id = Column(UUIDType(), nullable=True)
    brief = Column(Text, nullable=True)
    settings = Column(JSONType(), nullable=False, default=dict)
    current_revision = Column(Integer, nullable=False, default=1, server_default="1")

    created_by_type = Column(String(20), nullable=False, default="user", server_default="user")
    created_by_id = Column(String(255), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
    archived_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_boards_user_idempotency"),
        CheckConstraint("scope IN ('session', 'ai', 'user', 'project')", name="ck_boards_scope"),
        CheckConstraint("status IN ('active', 'archived')", name="ck_boards_status"),
        CheckConstraint(
            "active_view IN ('overview', 'storyboard', 'flow', 'execution')",
            name="ck_boards_active_view",
        ),
        CheckConstraint("current_revision >= 1", name="ck_boards_current_revision"),
        CheckConstraint("created_by_type IN ('user', 'ai', 'system')", name="ck_boards_created_by_type"),
        Index("ix_boards_user_updated", "user_id", "updated_at"),
        Index("ix_boards_user_ai_updated", "user_id", "ai_instance_id", "updated_at"),
        Index("ix_boards_user_session_updated", "user_id", "session_id", "updated_at"),
        Index("ix_boards_user_scope_status_updated", "user_id", "scope_key", "status", "updated_at"),
    )


class BoardFrame(Base):
    __tablename__ = "board_frames"

    frame_id = Column(UUIDType(), primary_key=True, default=uuid4)
    board_id = Column(UUIDType(), ForeignKey("boards.board_id", ondelete="CASCADE"), nullable=False, index=True)
    parent_frame_id = Column(
        UUIDType(), ForeignKey("board_frames.frame_id", ondelete="SET NULL"), nullable=True, index=True
    )
    frame_type = Column(String(40), nullable=False)
    custom_type = Column(String(80), nullable=True)
    title = Column(String(255), nullable=False)
    summary = Column(Text, nullable=True)
    content = Column(JSONType(), nullable=False, default=dict)
    layout = Column(JSONType(), nullable=False, default=dict)
    order_key = Column(String(80), nullable=True, index=True)
    status = Column(String(30), nullable=False, default="active", server_default="active")
    entity_revision = Column(Integer, nullable=False, default=1, server_default="1")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint("entity_revision >= 1", name="ck_board_frames_entity_revision"),
        Index("ix_board_frames_board_order", "board_id", "order_key", "created_at"),
        Index("ix_board_frames_board_type", "board_id", "frame_type"),
    )


class BoardRelation(Base):
    __tablename__ = "board_relations"

    relation_id = Column(UUIDType(), primary_key=True, default=uuid4)
    board_id = Column(UUIDType(), ForeignKey("boards.board_id", ondelete="CASCADE"), nullable=False, index=True)
    source_frame_id = Column(
        UUIDType(), ForeignKey("board_frames.frame_id", ondelete="CASCADE"), nullable=False, index=True
    )
    target_frame_id = Column(
        UUIDType(), ForeignKey("board_frames.frame_id", ondelete="CASCADE"), nullable=False, index=True
    )
    relation_type = Column(String(40), nullable=False)
    custom_type = Column(String(80), nullable=True)
    label = Column(String(255), nullable=True)
    relation_metadata = Column("metadata", JSONType(), nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint(
            "board_id",
            "source_frame_id",
            "target_frame_id",
            "relation_type",
            "custom_type",
            name="uq_board_relations_identity",
        ),
        CheckConstraint("source_frame_id <> target_frame_id", name="ck_board_relations_distinct_frames"),

        CheckConstraint(
            "(relation_type = 'custom' AND custom_type IS NOT NULL AND length(trim(custom_type)) > 0) "
            "OR (relation_type <> 'custom' AND custom_type IS NULL)",
            name="ck_board_relations_custom_type",
        ),
        Index("ix_board_relations_board_source_target", "board_id", "source_frame_id", "target_frame_id"),
    )


class BoardAttachment(Base):
    __tablename__ = "board_attachments"

    attachment_id = Column(UUIDType(), primary_key=True, default=uuid4)
    board_id = Column(UUIDType(), ForeignKey("boards.board_id", ondelete="CASCADE"), nullable=False, index=True)
    frame_id = Column(
        UUIDType(), ForeignKey("board_frames.frame_id", ondelete="CASCADE"), nullable=True, index=True
    )
    attachment_kind = Column(String(40), nullable=False)
    role = Column(String(40), nullable=False)
    ref_id = Column(String(512), nullable=False)
    ref_version = Column(String(80), nullable=False, default="", server_default="")
    media_type = Column(String(120), nullable=True)
    label = Column(String(255), nullable=True)
    caption = Column(Text, nullable=True)
    attachment_metadata = Column("metadata", JSONType(), nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint(
            "board_id",
            "frame_id",
            "attachment_kind",
            "role",
            "ref_id",
            "ref_version",
            name="uq_board_attachments_identity",
        ),
        Index("ix_board_attachments_board_kind", "board_id", "attachment_kind"),
    )


class BoardMutationReceiptRecord(Base):
    __tablename__ = "board_mutation_receipts"

    receipt_id = Column(UUIDType(), primary_key=True, default=uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    board_id = Column(UUIDType(), ForeignKey("boards.board_id", ondelete="CASCADE"), nullable=False, index=True)
    action = Column(String(80), nullable=False)
    idempotency_key = Column(String(255), nullable=False)
    request_fingerprint = Column(String(64), nullable=False)
    receipt = Column(JSONType(), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "board_id",
            "action",
            "idempotency_key",
            name="uq_board_mutation_receipts_scope_key",
        ),
        Index("ix_board_mutation_receipts_board_created", "board_id", "created_at"),
    )


class BoardCompactionHandoff(Base):
    __tablename__ = "board_compaction_handoffs"

    handoff_id = Column(UUIDType(), primary_key=True, default=uuid4)
    board_id = Column(UUIDType(), ForeignKey("boards.board_id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    session_id = Column(
        UUIDType(), ForeignKey("chat_sessions.session_id", ondelete="CASCADE"), nullable=False, index=True
    )
    snapshot_id = Column(String(255), nullable=False)
    basis_revision = Column(Integer, nullable=False)
    detail = Column(String(20), nullable=False)
    selected_frame_ids = Column(JSONType(), nullable=False, default=list)
    selection_digest = Column(String(64), nullable=False)
    projection_digest = Column(String(64), nullable=False)
    descriptor_digest = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint(
            "board_id",
            "snapshot_id",
            "descriptor_digest",
            name="uq_board_compaction_handoffs_snapshot_descriptor",
        ),
        CheckConstraint("basis_revision >= 1", name="ck_board_compaction_handoffs_basis_revision"),
        CheckConstraint(
            "detail IN ('brief', 'active', 'selected')",
            name="ck_board_compaction_handoffs_detail",
        ),
        Index("ix_board_compaction_handoffs_session_created", "session_id", "created_at"),
        Index("ix_board_compaction_handoffs_board_snapshot", "board_id", "snapshot_id"),
    )


class BoardRevision(Base):
    __tablename__ = "board_revisions"

    revision_id = Column(UUIDType(), primary_key=True, default=uuid4)
    board_id = Column(UUIDType(), ForeignKey("boards.board_id", ondelete="CASCADE"), nullable=False, index=True)
    revision_number = Column(Integer, nullable=False)
    parent_revision = Column(Integer, nullable=True)
    revision_kind = Column(String(30), nullable=False, default="mutation", server_default="mutation")
    actor_type = Column(String(20), nullable=False, default="user", server_default="user")
    actor_id = Column(String(255), nullable=True)
    action = Column(String(80), nullable=False)
    operations = Column(JSONType(), nullable=False, default=list)
    change_summary = Column(JSONType(), nullable=False, default=dict)
    canonical_snapshot = Column(JSONType(), nullable=True)
    snapshot_asset_ref = Column(String(512), nullable=True)
    message = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("board_id", "revision_number", name="uq_board_revisions_number"),
        CheckConstraint("revision_number >= 1", name="ck_board_revisions_number"),
        CheckConstraint(
            "revision_kind IN ('mutation', 'checkpoint', 'restore', 'snapshot_link', 'system')",
            name="ck_board_revisions_kind",
        ),
        CheckConstraint("actor_type IN ('user', 'ai', 'system')", name="ck_board_revisions_actor_type"),
        Index("ix_board_revisions_board_created", "board_id", "created_at"),
    )
