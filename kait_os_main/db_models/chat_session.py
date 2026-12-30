import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, String, Text, false, func

from .database import Base
from .types import UUIDType


class ChatSession(Base):
    """
    대화 세션 메타데이터 테이블.
    한 세션의 이름, 요약 등 고수준 정보를 보관합니다.
    """

    __tablename__ = "chat_sessions"

    session_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), index=True, nullable=False)
    ai_instance_id = Column(
        UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"), index=True, nullable=False
    )

    name = Column(String, nullable=True)
    summary = Column(Text, nullable=True)
    # Owner-pinned sessions stay at the top of the session list regardless of recency.
    is_pinned = Column(Boolean, nullable=False, default=False, server_default=false())
    pinned_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("idx_chat_sessions_user_created_at", "user_id", "created_at"),
    )
