# 파일명: db_models/user_tools.py
# 사용자별 커스텀 도구 저장 (UTCP JSON 정의만, API 키는 저장 안 함)

import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from kait_os_main.config.tool_output_type import DEFAULT_TOOL_OUTPUT_TYPE, normalize_tool_output_type
from kait_os_main.db_models.database import Base
from kait_os_main.utils.datetime_utils import get_utc_now

from .types import JSONType, UUIDType


class UserTool(Base):
    """
    사용자별 커스텀 도구 정의

    OS 철학:
    - 시스템 도구 (/utcp/categories/) = 모든 사용자 공유
    - 사용자 도구 (이 테이블) = 사용자별 개인 도구

    중요: API 키나 토큰은 저장하지 않음!
    - 도구 정의(JSON)만 저장
    - 실행시 client_secrets 또는 환경변수로 제공
    """

    __tablename__ = "user_tools"

    # 기본 필드
    tool_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)

    # 도구 정보
    name = Column(String(255), nullable=False)  # 도구 이름 (user.my_tool 형태로 사용)
    display_name = Column(String(255))  # UI 표시용 이름
    description = Column(Text)  # 도구 설명
    category = Column(String(100), default="custom")  # 카테고리 (custom, api, automation 등)
    icon_url = Column(String(500))  # 커넥터 아이콘 URL (이미지 경로 또는 외부 URL)

    # UTCP 정의 (API 키 없이!)
    # JSONB: PostgreSQL-optimized binary JSON format
    # - Supports GIN indexing for fast queries
    # - Enables @>, ->, #> operators
    # - Better read performance than json type
    definition = Column(JSONType(), nullable=False)
    """
    definition 예시:
    {
        "name": "my_scraper",
        "description": "웹 스크래핑 도구",
        "inputs": {
            "type": "object",
            "properties": {
                "url": {"type": "string"}
            }
        },
        "tool_provider": {
            "provider_type": "http",
            "url_template": "https://api.example.com/scrape",
            "headers": {
                "Authorization": "Bearer ${SCRAPER_API_KEY}"  # 변수만 저장, 실제 키 X
            }
        }
    }
    """

    # 메타데이터
    tags = Column(JSONType(), nullable=False, default=list)  # 태그 리스트 ["web", "scraping"]
    is_active = Column(Boolean, default=True, nullable=False)  # 활성화 여부
    usage_count = Column(Integer, default=0, nullable=False)  # 사용 횟수 (통계용)
    output_type = Column(String(50), nullable=False, default=DEFAULT_TOOL_OUTPUT_TYPE)  # tool output type (canonical)
    slot_config = Column(JSONType(), nullable=True)  # 도구 렌더링 슬롯 설정 (tool_call/skeleton/tool_output)

    # 타임스탬프
    created_at = Column(DateTime(timezone=True), default=get_utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now, nullable=False)

    # 관계
    user = relationship("User", back_populates="user_tools")

    # 인덱스 & 제약
    __table_args__ = (
        # 사용자별로 도구 이름은 유니크
        UniqueConstraint("user_id", "name", name="uq_user_tools_user_name"),
        # 빠른 조회를 위한 인덱스
        Index("idx_user_tools_user_id", "user_id"),
        Index("idx_user_tools_category", "category"),
        Index("idx_user_tools_is_active", "is_active"),
    )

    def to_utcp_manual(self):
        """UTCP 매뉴얼 형식으로 변환"""
        manual = self.definition.copy() if self.definition else {}

        # 필수 필드 확인 및 추가
        manual["name"] = self.name  # user. 접두사 제거

        # description이 없으면 추가
        if "description" not in manual:
            manual["description"] = self.description or self.display_name or self.name

        # parameters가 없으면 빈 스키마 추가
        if "parameters" not in manual and "inputs" not in manual:
            manual["parameters"] = {"type": "object", "properties": {}, "required": []}

        # 메타데이터 추가
        manual["_source"] = "user_tool"
        manual["_tool_id"] = str(self.tool_id)
        manual["_user_id"] = str(self.user_id)
        manual["_display_name"] = self.display_name
        normalized_output_type = normalize_tool_output_type(
            self.output_type,
            fallback=DEFAULT_TOOL_OUTPUT_TYPE,
        )
        manual["_output_type"] = normalized_output_type
        metadata = manual.setdefault("metadata", {})
        if isinstance(metadata, dict):
            metadata.setdefault("output_type", normalized_output_type)

        return manual

    def __repr__(self):
        return f"<UserTool(name='{self.name}', user_id={self.user_id})>"
