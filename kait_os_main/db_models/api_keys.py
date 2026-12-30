# 파일명: db_models/api_keys.py
"""
API 키 데이터베이스 모델

OpenAI API 호환 레이어를 위한 프로그래밍 방식 인증 키 시스템
"""

import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import relationship

from .database import Base
from .types import JSONType, UUIDType


class UserAPIKey(Base):
    """
    사용자 API 키 모델

    OpenAI API 호환 엔드포인트에 접근하기 위한 API 키를 관리합니다.
    보안을 위해 전체 키는 저장하지 않고 해시만 저장합니다.

    키 형식:
    - 프로덕션: kait_live_xxxxxxxxxxxxx
    - 개발: kait_dev_xxxxxxxxxxxxx
    """

    __tablename__ = "user_api_keys"

    # 기본 키
    key_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)

    # 보안 필드
    key_prefix = Column(String(20), nullable=False, index=True)  # "kait_dev_", "kait_live_"
    key_hash = Column(String(255), nullable=False)  # bcrypt 해시

    # 메타데이터
    name = Column(String(100), nullable=False)  # "Cursor Integration", "Immersive Translate"
    description = Column(Text, nullable=True)  # 사용 목적 설명

    # 권한 (선택적 - 향후 확장)
    scopes = Column(JSONType(), nullable=True)  # ["chat", "embeddings", "images"]

    # 사용 추적
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    usage_count = Column(Integer, default=0)  # 사용 횟수

    # 상태 관리
    is_active = Column(Boolean, default=True, nullable=False)

    # 관계
    user = relationship("User", back_populates="api_keys")

    def __repr__(self):
        return f"<UserAPIKey(key_id={self.key_id}, name='{self.name}', prefix='{self.key_prefix}', active={self.is_active})>"
