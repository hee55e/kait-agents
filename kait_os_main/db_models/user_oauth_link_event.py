# 파일명: db_models/user_oauth_link_event.py
# 사용자 소셜 OAuth 링크/언링크 이력(감사) 모델

from __future__ import annotations

import uuid

from sqlalchemy import Column, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import relationship

from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import UUIDType


class UserOAuthLinkEvent(Base):
    """
    사용자 소셜 OAuth 연결 이력/감사 이벤트.

    action/status 조합으로 링크/언링크 성공/실패를 추적한다.
    """

    __tablename__ = "user_oauth_link_events"

    oauth_link_event_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)

    provider = Column(String(50), nullable=False)
    action = Column(String(32), nullable=False)  # link | unlink
    status = Column(String(16), nullable=False)  # success | error

    provider_subject = Column(String(255), nullable=True)
    email = Column(String(320), nullable=True)
    reason = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)

    user = relationship("User", back_populates="oauth_link_events")

    __table_args__ = (
        Index("idx_user_oauth_link_events_user_created_at", "user_id", "created_at"),
        Index("idx_user_oauth_link_events_provider", "provider"),
        Index("idx_user_oauth_link_events_action", "action"),
    )

    def __repr__(self) -> str:
        return (
            f"<UserOAuthLinkEvent(provider='{self.provider}', action='{self.action}', "
            f"status='{self.status}', user_id={str(self.user_id)[:8]}...)>"
        )
