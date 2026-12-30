# 파일명: db_models/cognitive_architecture.py

import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, String, Text, true
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from kait_os_main.contracts.intelligence_taxonomy import UNCATEGORIZED_CATEGORY

from .database import Base  # 프로젝트의 Base 클래스를 import한다고 가정
from .types import JSONType, StringArrayType, UUIDArrayType, UUIDType


class ProcessorUnit(Base):
    __tablename__ = "processor_units"
    processor_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String, nullable=False)
    description = Column(String)
    processor_type = Column(String, nullable=False)
    config = Column(JSONType(), nullable=False, default=dict)
    # Processor-owned named config snapshots. Runtime continues to consume only `config`.
    config_presets = Column(JSONType(), nullable=False, default=list)
    active_config_preset_id = Column(String(36), nullable=True)
    # [✨ 추가] 인식 파이프라인: 사용할 컨텍스트 필터 ID들의 순서 배열
    perception_pipeline = Column(UUIDArrayType(), nullable=False, default=list)
    # 보조 설정으로 유지
    perception_config = Column(JSONType(), nullable=False, default=dict)
    allowed_tools = Column(StringArrayType(), nullable=False, default=list)
    # [🎯 추가] 최종 컨텍스트에서 제외 옵션
    exclude_from_final_context = Column(Boolean, nullable=False, default=False)
    # [📂 Intelligence Taxonomy] 카테고리 시스템 - 계층 구조 지원 (예: "analysis.strategy")
    category = Column(String, nullable=False, default=UNCATEGORIZED_CATEGORY, index=True)
    # 타임스탬프
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    # 관계 정의
    user = relationship("User", back_populates="processor_units")
    neural_imprints = relationship("NeuralImprint", back_populates="processor", cascade="all, delete-orphan")


class AIInstance(Base):
    __tablename__ = "ai_instances"
    ai_instance_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String, nullable=False)
    description = Column(String)
    purpose = Column(Text, nullable=True)  # model-facing purpose / collaboration hint
    is_active = Column(Boolean, nullable=False, default=True, server_default="true", index=True)
    # Owner-controlled admission gate. Never copied from a graph or trigger definition.
    triggers_enabled = Column(Boolean, nullable=False, default=True, server_default=true())
    trigger_gate_changed_at = Column(DateTime(timezone=True), nullable=True)
    profile_image_url = Column(Text)  # AI Instance 프로필 이미지 (URL 또는 base64 data URL)

    profile_image_urls = Column(StringArrayType(), nullable=False, default=list)  # 최대 5개 ordered gallery
    motion_avatar = Column(JSONType(), nullable=True)  # AI Instance resident sprite atlas display payload
    # cognitive_pipeline: 생성 시 선택적, 나중에 Graph Builder에서 설정
    cognitive_pipeline = Column(
        JSONType(),
        nullable=True,
        default=lambda: {"nodes": {}, "edges": [], "entry_node_id": None},
    )
    # [📂 Intelligence Taxonomy] 카테고리 시스템 - 계층 구조 지원 (예: "business.analysis")
    category = Column(String, nullable=False, default=UNCATEGORIZED_CATEGORY, index=True)
    # [🏷️ Memory System] 태그 - 임베딩 검색 및 필터링용
    tags = Column(StringArrayType(), nullable=False, default=list)
    # 타임스탬프
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    # 관계 정의
    user = relationship("User", back_populates="ai_instances")
    tokens = relationship("AIInstanceToken", back_populates="ai_instance", cascade="all, delete-orphan")
