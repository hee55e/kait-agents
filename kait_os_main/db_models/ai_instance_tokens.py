# 파일명: db_models/ai_instance_tokens.py
"""
AI Instance 전용 토큰 모델

user_api_keys와 완전히 분리된 AI 신분증 토큰 저장소.
"""

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import relationship

from .database import Base
from .types import UUIDType


class AIInstanceToken(Base):
    """AI Instance에 1:1로 바인딩되는 런타임 토큰."""

    __tablename__ = "ai_instance_tokens"

    token_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    ai_instance_id = Column(
        UUIDType(),
        ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    token_prefix = Column(String(20), nullable=False, index=True)  # "kait_ai"
    token_hash = Column(String(255), nullable=False)

    name = Column(String(100), nullable=False)
    description = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    usage_count = Column(Integer, nullable=False, default=0)
    is_active = Column(Boolean, nullable=False, default=True)

    user = relationship("User", back_populates="ai_instance_tokens")
    ai_instance = relationship("AIInstance", back_populates="tokens")

    def __repr__(self) -> str:
        return (
            f"<AIInstanceToken(token_id={self.token_id}, ai_instance_id={self.ai_instance_id}, "
            f"name='{self.name}', active={self.is_active})>"
        )
