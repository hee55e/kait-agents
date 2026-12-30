# 파일명: db_models/user_oauth_account.py
# 사용자 소셜 OAuth 계정 매핑 (선택형 인증 확장)

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import relationship

from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import JSONType, UUIDType


class UserOAuthAccount(Base):
    """
    사용자 <-> 소셜 OAuth 계정 매핑 테이블.

    설계 원칙:
    - provider_subject(provider의 고유 사용자 식별자)를 기준으로 계정 연결을 보장한다.
    - 동일 사용자의 동일 provider 중복 연결을 차단한다.
    - 이메일은 보조 정보이며 식별의 SSOT는 (provider, provider_subject)이다.
    """

    __tablename__ = "user_oauth_accounts"

    oauth_account_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)

    provider = Column(String(50), nullable=False)
    provider_subject = Column(String(255), nullable=False)

    email = Column(String(320), nullable=True)
    email_verified = Column(Boolean, nullable=False, default=False)
    profile_data = Column(JSONType(), nullable=True, default=dict)

    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    user = relationship("User", back_populates="oauth_accounts")

    __table_args__ = (
        UniqueConstraint("provider", "provider_subject", name="uq_user_oauth_accounts_provider_subject"),
        UniqueConstraint("user_id", "provider", name="uq_user_oauth_accounts_user_provider"),
        Index("idx_user_oauth_accounts_user_id", "user_id"),
        Index("idx_user_oauth_accounts_provider", "provider"),
        Index("idx_user_oauth_accounts_email", "email"),
    )

    def __repr__(self) -> str:
        return (
            f"<UserOAuthAccount(provider='{self.provider}', "
            f"subject='{self.provider_subject[:8]}...', user_id={str(self.user_id)[:8]}...)>"
        )

