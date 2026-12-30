"""
User Executor Config Database Model
사용자별 실행기 설정 DB 모델
"""

import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, Text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .database import Base
from .types import JSONType, UUIDType


class UserExecutorConfig(Base):
    """사용자별 실행기 설정"""

    __tablename__ = "user_executor_configs"

    # Primary key
    config_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)

    # Foreign key to user (CASCADE: 사용자 삭제 시 설정도 함께 삭제)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, unique=True)

    # 실행 제한 설정. max_iterations=0은 저장 호환 sentinel이며 runtime safety cap을 선택한다.
    max_iterations = Column(Integer, default=0, nullable=False)
    max_recursive_iterations = Column(Integer, default=0, nullable=False)  # 별도 재귀 깊이: 0 = 무제한
    # 누락되었던 필드 (DB 스키마에 존재): self-invokes 및 미리보기 길이
    max_self_invokes = Column(Integer, default=100, nullable=False)
    max_message_preview_length = Column(Integer, default=200, nullable=False)

    # 메시지 제한 설정 - 사실상 제한 없음
    max_log_summary_length = Column(Integer, default=50000, nullable=False)  # 50KB
    max_tool_result_length = Column(Integer, default=1000000, nullable=False)  # chars; runtime default cap

    # 타임아웃 설정 (0 = 무제한)
    tool_execution_timeout = Column(Integer, default=30, nullable=False)  # seconds, 0 = unlimited
    llm_request_timeout = Column(Integer, default=600, nullable=False)  # seconds, 0 = unlimited

    # 스트리밍 설정
    streaming_chunk_size = Column(Integer, default=100, nullable=False)
    streaming_enabled = Column(Boolean, default=True, nullable=False)  # True = 스트리밍 켜짐 (기본값)

    # 디버깅 설정
    debug_messages = Column(Boolean, default=False, nullable=False)
    debug_tool_calls = Column(Boolean, default=False, nullable=False)
    debug_execution_logs = Column(Boolean, default=False, nullable=False)

    # 첨부파일 파싱 설정
    persist_attachments = Column(Boolean, default=True, nullable=False)  # 첨부파일 자동 파싱 마스터 토글
    save_parsed_to_history = Column(Boolean, default=False, nullable=False)  # 파싱 결과를 히스토리에 저장 여부

    # User Environment Variables (replaces deprecated api_keys column)
    encrypted_secrets = Column(Text, nullable=True)  # AES-256 암호화된 secret 값들
    env_variables = Column(JSONType(), nullable=False, default=dict)  # 일반 환경변수 (비암호화)
    env_metadata = Column(JSONType(), nullable=False, default=dict)  # 메타데이터 (카테고리, 라벨, 타임스탬프 등)

    # 추가 커스텀 설정 (JSONB로 변경 - 연산자 지원)
    custom_settings = Column(JSONType(), nullable=True, default=dict)  # 자유 형식 추가 설정 (parser_settings 포함)

    # Timestamps
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=func.now(),
        server_default=func.now(),
        onupdate=func.now(),
    )

    # Relationships
    user = relationship("User", back_populates="executor_config")
