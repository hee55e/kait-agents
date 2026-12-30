"""Session turn local-search projection model.

This table is a derived read model for local PostgreSQL FTS/trigram search.
It is not conversation-history authority; durable history remains owned by
canonical_turn_transcript/projected chat_messages/journal recovery.
"""

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, Column, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from .database import Base
from .types import JSONType, UUIDType


class SessionTurnSearchDocument(Base):
    """Turn-level searchable document derived from projected chat rows."""

    __tablename__ = "session_turn_search_documents"

    document_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    document_key = Column(String(512), nullable=False)

    user_id = Column(UUIDType(), nullable=False, index=True)
    session_id = Column(UUIDType(), nullable=False, index=True)
    ai_instance_id = Column(UUIDType(), nullable=True, index=True)

    turn_id = Column(String(255), nullable=True)
    execution_id = Column(String(255), nullable=True)
    trace_key = Column(String(512), nullable=True)

    first_message_id = Column(UUIDType(), nullable=True)
    anchor_message_id = Column(UUIDType(), nullable=True)
    first_message_order = Column(Integer, nullable=True)
    last_message_order = Column(Integer, nullable=True)
    first_message_timestamp = Column(DateTime(timezone=True), nullable=True)
    last_message_timestamp = Column(DateTime(timezone=True), nullable=True)
    anchor_message_timestamp = Column(DateTime(timezone=True), nullable=True)

    search_text = Column(Text, nullable=False, default="")
    body_text = Column(Text, nullable=False, default="")
    tool_text = Column(Text, nullable=False, default="")

    sender_types = Column(JSONType(), default=list, nullable=False)
    tools_used = Column(JSONType(), default=list, nullable=False)
    source_message_ids = Column(JSONType(), default=list, nullable=False)
    search_metadata = Column(JSONType(), default=dict, nullable=False)

    has_tool_activity = Column(Boolean, nullable=False, default=False)
    source_version = Column(String(64), nullable=False, default="v1")

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "document_key", name="uq_session_turn_search_user_document_key"),
        Index("idx_session_turn_search_user_updated", "user_id", "updated_at"),
        Index("idx_session_turn_search_user_anchor_ts", "user_id", "anchor_message_timestamp"),

        Index(
            "idx_session_turn_search_user_result_ts",
            "user_id",
            func.coalesce(anchor_message_timestamp, last_message_timestamp, updated_at),
        ),
        Index("idx_session_turn_search_user_session", "user_id", "session_id"),
        Index("idx_session_turn_search_user_ai", "user_id", "ai_instance_id"),
        Index("idx_session_turn_search_turn_id", "turn_id"),
        Index("idx_session_turn_search_execution_id", "execution_id"),
        Index("idx_session_turn_search_trace_key", "trace_key"),
    )
