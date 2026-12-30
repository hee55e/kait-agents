# 파일명: db_models/auth_oauth_state.py
# OAuth authorization code flow 상태 저장 (DB 기반 단일 진실)

from __future__ import annotations

import uuid

from sqlalchemy import Column, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import JSONType, UUIDType


class AuthOAuthState(Base):
    """
    OAuth state 저장 테이블.

    목적:
    - state/code_verifier/nonce를 DB에 저장해 재시작/멀티프로세스 환경에서도 일관성 유지
    - state replay 방지를 위해 consumed_at으로 단일 사용 보장
    """

    __tablename__ = "auth_oauth_states"

    oauth_state_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    state_token = Column(String(255), nullable=False)

    provider = Column(String(50), nullable=False)
    intent = Column(String(32), nullable=False, default="link")

    redirect_uri = Column(Text, nullable=False)
    code_verifier = Column(Text, nullable=True)
    nonce = Column(String(255), nullable=True)

    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True)
    state_metadata = Column(JSONType(), nullable=True, default=dict)

    expires_at = Column(DateTime(timezone=True), nullable=False)
    consumed_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    user = relationship("User")

    __table_args__ = (
        UniqueConstraint("state_token", name="uq_auth_oauth_states_state_token"),
        Index("idx_auth_oauth_states_provider", "provider"),
        Index("idx_auth_oauth_states_expires_at", "expires_at"),
        Index("idx_auth_oauth_states_consumed_at", "consumed_at"),
    )

    def __repr__(self) -> str:
        return f"<AuthOAuthState(provider='{self.provider}', intent='{self.intent}', state='{self.state_token[:8]}...')>"

