from __future__ import annotations

from uuid import uuid4

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func

from .database import Base
from .types import JSONType, UUIDType


class DelegationQueueItem(Base):
    """Durable sequential queue item for AI Network delegated worker sessions.

    This table owns queue ordering/status only. It does not own live steering
    input-injection semantics and it does not replace ExecutionState as the
    delegated ticket/result ledger.
    """

    __tablename__ = "delegation_queue_items"

    queue_item_id = Column(UUIDType(), primary_key=True, default=uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    parent_session_id = Column(UUIDType(), ForeignKey("chat_sessions.session_id", ondelete="CASCADE"), nullable=False, index=True)
    worker_session_id = Column(UUIDType(), ForeignKey("chat_sessions.session_id", ondelete="CASCADE"), nullable=False, index=True)
    worker_ai_id = Column(UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"), nullable=False, index=True)

    root_ticket_id = Column(UUIDType(), ForeignKey("execution_states.execution_id", ondelete="SET NULL"), nullable=True, index=True)
    after_ticket_id = Column(UUIDType(), ForeignKey("execution_states.execution_id", ondelete="SET NULL"), nullable=True, index=True)
    launched_ticket_id = Column(UUIDType(), ForeignKey("execution_states.execution_id", ondelete="SET NULL"), nullable=True, index=True)

    position = Column(Integer, nullable=False, comment="Monotonic queue position within one worker_session_id.")
    status = Column(String(50), nullable=False, default="queued", index=True)
    instruction = Column(Text, nullable=False)
    attachments = Column(JSONType(), nullable=True)
    item_metadata = Column(JSONType(), nullable=True)
    error_info = Column(JSONType(), nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
    launched_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "worker_session_id",
            "position",
            name="uq_delegation_queue_worker_position",
        ),
        Index("ix_delegation_queue_worker_status_position", "worker_session_id", "status", "position"),
        Index("ix_delegation_queue_parent_created", "parent_session_id", "created_at"),
    )
