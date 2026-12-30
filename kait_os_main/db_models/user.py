# 파일명: db_models/user.py

import uuid

# Forward reference를 위한 TYPE_CHECKING
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, Column, DateTime, String, Text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .database import Base
from .types import JSONType, StringArrayType, UUIDType

if TYPE_CHECKING:
    pass


class User(Base):
    """
    KAIT AI OS 사용자 계정 모델
    """

    __tablename__ = "users"

    user_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    email = Column(String, unique=True, index=True, nullable=False)
    username = Column(String, unique=True, index=True, nullable=True)  # 사용자명 (월드 세션 등에서 표시용)
    hashed_password = Column(String, nullable=False)
    full_name = Column(String, nullable=True)
    description = Column(String, nullable=True)  # 사용자 소개/설명
    profile_image_url = Column(Text, nullable=True)  # 프로필 이미지 (URL 또는 base64 data URL)
    profile_image_urls = Column(StringArrayType(), nullable=True)
    is_active = Column(Boolean, default=True)
    is_admin = Column(Boolean, default=False, nullable=False)  # 관리자 권한 플래그
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    profile_data = Column(JSONType(), nullable=True, default=dict)  # AI/사용자 꾸미기 등 메타데이터

    # 관계 정의
    processor_units = relationship("ProcessorUnit", back_populates="user", cascade="all, delete-orphan")
    ai_instances = relationship("AIInstance", back_populates="user", cascade="all, delete-orphan")
    neural_imprints = relationship("NeuralImprint", back_populates="user", cascade="all, delete-orphan")
    executor_config = relationship(
        "UserExecutorConfig", back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    user_tools = relationship("UserTool", back_populates="user", cascade="all, delete-orphan")
    user_skills = relationship("UserSkill", back_populates="user", cascade="all, delete-orphan")
    generate_binding_sets = relationship("GenerateBindingSet", back_populates="user", cascade="all, delete-orphan")
    world_binding_sets = relationship("WorldBindingSet", back_populates="user", cascade="all, delete-orphan")
    tool_templates = relationship("UserToolTemplate", back_populates="user", cascade="all, delete-orphan")
    custom_templates = relationship("CustomTemplate", back_populates="user", cascade="all, delete-orphan")
    connectors = relationship("UserConnector", back_populates="user", cascade="all, delete-orphan")  # 커넥터 연결
    owned_world_sessions = relationship("WorldSession", back_populates="owner", cascade="all, delete-orphan")
    api_keys = relationship("UserAPIKey", back_populates="user", cascade="all, delete-orphan")  # OpenAI 호환 API 키
    oauth_accounts = relationship("UserOAuthAccount", back_populates="user", cascade="all, delete-orphan")
    provider_oauth_profiles = relationship(
        "ProviderOAuthProfile", back_populates="user", cascade="all, delete-orphan"
    )
    oauth_link_events = relationship("UserOAuthLinkEvent", back_populates="user", cascade="all, delete-orphan")
    ai_instance_tokens = relationship("AIInstanceToken", back_populates="user", cascade="all, delete-orphan")
