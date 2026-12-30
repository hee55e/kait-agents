"""Owner-scoped durable registry for externalized conversation long input.

The byte store owns content bytes only. This table is the authorization and
provenance owner for opaque handles exposed to conversation/model surfaces.
"""

from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, Text

from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import UUIDType


class ConversationLongInputAsset(Base):
    """One immutable registry occurrence for a personal conversation input."""

    __tablename__ = "conversation_long_input_assets"

    asset_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    handle = Column(String(64), nullable=False, unique=True)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    ai_instance_id = Column(
        UUIDType(),
        ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"),
        nullable=False,
    )
    session_id = Column(
        UUIDType(),
        ForeignKey("chat_sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    source_message_id = Column(
        UUIDType(),
        ForeignKey("chat_messages.message_id", ondelete="SET NULL"),
        nullable=True,
    )
    execution_id = Column(String(128), nullable=True)
    turn_id = Column(String(128), nullable=True)

    storage_domain = Column(String(32), nullable=False, default="files")
    storage_key = Column(Text, nullable=False)
    content_sha256 = Column(String(64), nullable=False)
    media_type = Column(String(64), nullable=False, default="text/plain")
    encoding = Column(String(16), nullable=False, default="utf-8")
    revision = Column(Integer, nullable=False, default=1)
    character_count = Column(Integer, nullable=False)
    utf8_byte_count = Column(Integer, nullable=False)
    state = Column(String(24), nullable=False, default="active")
    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)

    __table_args__ = (
        CheckConstraint("revision >= 1", name="ck_conversation_long_input_asset_revision_positive"),
        CheckConstraint("character_count >= 0", name="ck_conversation_long_input_asset_chars_nonnegative"),
        CheckConstraint("utf8_byte_count >= 0", name="ck_conversation_long_input_asset_bytes_nonnegative"),
        CheckConstraint(
            "state IN ('active', 'retired')",
            name="ck_conversation_long_input_asset_state",
        ),
        Index(
            "idx_conversation_long_input_assets_owner_session",
            "user_id",
            "session_id",
            "created_at",
        ),
        Index(
            "idx_conversation_long_input_assets_owner_ai",
            "user_id",
            "ai_instance_id",
        ),
        Index(
            "idx_conversation_long_input_assets_source_message",
            "source_message_id",
        ),
        Index(
            "idx_conversation_long_input_assets_content_hash",
            "content_sha256",
        ),
    )


__all__ = ["ConversationLongInputAsset"]
