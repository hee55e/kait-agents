"""Private staged and delivered output for Personal conversations."""

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, LargeBinary, String

from .database import Base
from .types import UUIDType


class ConversationResult(Base):
    __tablename__ = "conversation_results"

    result_id = Column(UUIDType(), primary_key=True)
    message_id = Column(UUIDType(), ForeignKey("chat_messages.message_id", ondelete="CASCADE"))
    execution_id = Column(UUIDType(), ForeignKey("execution_states.execution_id", ondelete="CASCADE"))
    staged_until = Column(DateTime(timezone=True))
    filename = Column(String(160), nullable=False)
    media_type = Column(String(64), nullable=False)
    content_sha256 = Column(String(64), nullable=False)
    byte_count = Column(Integer, nullable=False)
    payload = Column(LargeBinary, nullable=False)
    kind = Column(String(12), nullable=False)

    __table_args__ = (
        CheckConstraint("byte_count > 0 AND byte_count <= 8388608", name="ck_conversation_results_payload_size"),
        CheckConstraint(
            "(kind = 'automatic' AND message_id IS NULL AND execution_id IS NOT NULL AND staged_until IS NOT NULL) OR "
            "(kind IN ('automatic', 'manual') AND message_id IS NOT NULL AND execution_id IS NULL AND staged_until IS NULL)",
            name="ck_conversation_results_ownership",
        ),
        Index("ix_conversation_results_message", "message_id"),
        Index("ix_conversation_results_execution", "execution_id"),
        Index("ix_conversation_results_expiry", "staged_until"),
    )
