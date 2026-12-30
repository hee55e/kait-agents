# 파일명: db_models/user_connector.py
# 사용자별 커넥터 연결 정보 (OAuth 토큰, 상태 관리)

"""
UserConnector 테이블

RFC 9700 (2025) 및 MCP 2025 스펙 준수:
- 토큰은 별도 테이블에 영구 저장 (JSONB 내장 대신)
- expires_at으로 만료 관리
- refresh_token으로 자동 갱신 지원
- 상태 관리 (connected, error, expired)

기존 UserExecutorConfig.custom_settings.oauth_tokens에서 이전됨.
"""

import uuid
from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import JSONType, UUIDType


class UserConnector(Base):
    """
    사용자별 ConnectorInstance 상태

    책임:
    1. manifest ConnectorDefinition에 대한 사용자 연결 인스턴스 식별
    2. connector-scoped canonical credential 저장 (암호화)
    3. 연결 상태 및 토큰 만료/갱신 추적
    4. 사용자 선택 auth mode와 사용자 정의 커넥터 설정 저장
    """

    __tablename__ = "user_connectors"

    # Primary Key
    connector_instance_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)

    # Foreign Key to User
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)

    # 커넥터 식별
    connector_id = Column(String(100), nullable=False)
    # manifest 커넥터: "google_drive", "slack", "github"
    # 사용자 정의: "user-mcp-xxx-12345678"

    connector_type = Column(String(50), nullable=False, default="mcp")
    # "mcp", "rest", "oauth1", "api_key"

    # 표시 정보 (사용자 정의 커넥터용)
    display_name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    icon_url = Column(String(500), nullable=True)

    # 연결 상태
    status = Column(String(50), nullable=False, default="connected")
    # "connected": 정상 연결
    # "error": 인증 오류 발생
    # "expired": 토큰 만료 (갱신 필요)
    # "pending": 연결 진행 중

    status_message = Column(Text, nullable=True)
    # 오류 메시지 등 상세 정보

    # 인증 정보 (암호화됨)
    encrypted_credentials = Column(Text, nullable=True)
    # JSON 형식, AES-256 암호화:
    # {
    #   "access_token": "...",
    #   "refresh_token": "...",
    #   "token_type": "Bearer"
    # }

    # 추가 설정 (비암호화)
    # MCP: server_config, env 등
    # REST: base_url, headers 등
    # 사용자 정의: mcp_server_url 등
    config = Column(JSONType(), nullable=True, default=dict)

    # 토큰 관리
    expires_at = Column(DateTime(timezone=True), nullable=True)
    # access_token 만료 시간 (UTC)

    last_refreshed_at = Column(DateTime(timezone=True), nullable=True)
    # 마지막 토큰 갱신 시간

    last_used_at = Column(DateTime(timezone=True), nullable=True)
    # 마지막 도구 실행 시간

    # 타임스탬프
    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    # 관계
    user = relationship("User", back_populates="connectors")

    # 인덱스 & 제약
    __table_args__ = (
        # 현재 API는 사용자별 definition당 단일 instance를 유지한다.
        # 복수 계정 지원은 connector_instance_id route 전환 후 별도 migration으로 수행한다.
        UniqueConstraint("user_id", "connector_id", name="uq_user_connectors"),
        # 빠른 조회를 위한 인덱스
        Index("idx_user_connectors_user_id", "user_id"),
        Index("idx_user_connectors_status", "status"),
        Index("idx_user_connectors_expires_at", "expires_at"),
    )

    def is_token_expired(self) -> bool:
        """토큰 만료 여부 확인"""
        if not self.expires_at:
            return False  # 만료 시간 없으면 만료 안 됨으로 간주
        return datetime.now(self.expires_at.tzinfo) >= self.expires_at

    def is_token_expiring_soon(self, minutes: int = 5) -> bool:
        """토큰이 곧 만료되는지 확인 (기본 5분 이내)"""
        if not self.expires_at:
            return False
        from datetime import timedelta

        threshold = datetime.now(self.expires_at.tzinfo) + timedelta(minutes=minutes)
        return threshold >= self.expires_at

    def __repr__(self):
        return (
            f"<UserConnector("
            f"connector_id='{self.connector_id}', "
            f"user_id={str(self.user_id)[:8]}..., "
            f"status='{self.status}'"
            f")>"
        )
