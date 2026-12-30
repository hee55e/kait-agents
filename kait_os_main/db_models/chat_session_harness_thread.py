"""Durable harness thread identity owned by one personal chat session.

An external harness (Codex app-server) keeps the conversation inside its own
thread. This row remembers which thread belongs to a (session, processor) pair so
a later KAIT execution in the same session continues that thread instead of
starting a new one. It is a locator, never authority: the session's user/AI
binding is re-checked on every read.
"""

from sqlalchemy import Column, DateTime, ForeignKey, String, func

from .database import Base
from .types import UUIDType


class ChatSessionHarnessThread(Base):
    __tablename__ = "chat_session_harness_threads"

    session_id = Column(
        UUIDType(),
        ForeignKey("chat_sessions.session_id", ondelete="CASCADE"),
        primary_key=True,
    )
    processor_id = Column(
        UUIDType(),
        ForeignKey("processor_units.processor_id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id = Column(
        UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True
    )
    ai_instance_id = Column(
        UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"), nullable=False
    )
    thread_id = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
