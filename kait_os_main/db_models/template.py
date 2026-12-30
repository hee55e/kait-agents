# 파일명: db_models/template.py
"""
AI Template & Pattern Models

Phase 3: Template & Pattern System
성공적인 AI Instance를 재사용 가능한 템플릿으로 저장하고,
고품질 패턴을 자동으로 추출합니다.
"""

import uuid

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .database import Base
from .types import JSONType, StringArrayType, UUIDType


class AITemplate(Base):
    """
    AI Instance 템플릿

    성공적인 AI Instance를 재사용 가능한 템플릿으로 저장.
    품질 메트릭과 함께 저장되어 추천 시스템에 활용됩니다.
    """

    __tablename__ = "ai_templates"

    # 기본 식별자
    template_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)

    # 메타데이터
    name = Column(String(255), nullable=False, index=True)
    description = Column(Text, nullable=True)
    category = Column(String(100), nullable=False, index=True)
    # category 예: "customer_support", "data_processing", "content_generation"

    tags = Column(StringArrayType(), nullable=False, default=list)
    # ["faq", "multilingual", "24/7"]

    # 템플릿 구조
    cognitive_pipeline = Column(
        JSONType(),
        nullable=False,
        default=lambda: {"nodes": {}, "edges": [], "entry_node_id": None},
    )
    # {
    #   "nodes": {...},
    #   "edges": [...],
    #   "entry_node_id": "..."
    # }

    processor_configs = Column(JSONType(), nullable=False, default=dict)
    # {
    #   "node_id": {
    #     "processor_type": "llm",
    #     "config": {...}
    #   }
    # }

    # 품질 메트릭 (원본 AI Instance 기준)
    avg_quality_score = Column(Float, nullable=False, default=0.0)
    avg_success_rate = Column(Float, nullable=False, default=0.0)
    avg_latency_ms = Column(Float, nullable=False, default=0.0)

    # 사용 통계
    use_count = Column(Integer, nullable=False, default=0)
    instantiation_count = Column(Integer, nullable=False, default=0)

    # 원본 추적
    source_ai_instance_id = Column(
        UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_by = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)

    # 가시성
    is_public = Column(Boolean, nullable=False, default=False)
    # True: 모든 사용자 사용 가능
    # False: 생성자만 사용 가능

    # 버전 관리
    version = Column(Integer, nullable=False, default=1)
    parent_template_id = Column(UUIDType(), ForeignKey("ai_templates.template_id", ondelete="SET NULL"), nullable=True)

    # 타임스탬프
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    # 관계 정의
    # passive_deletes=True: DB가 CASCADE/SET NULL을 처리하도록 함
    # SQLAlchemy가 relationship을 먼저 sync하려는 것을 방지
    source_ai_instance = relationship(
        "AIInstance",
        foreign_keys=[source_ai_instance_id],
        backref="derived_templates",
        passive_deletes=True,  # ondelete="SET NULL"을 DB가 처리
    )
    creator = relationship(
        "User",
        foreign_keys=[created_by],
        backref="created_templates",
        passive_deletes=True,  # ondelete="CASCADE"를 DB가 처리
    )
    parent_template = relationship(
        "AITemplate", remote_side=[template_id], backref="child_templates", passive_deletes=True
    )


class TemplatePattern(Base):
    """
    추출된 패턴

    여러 템플릿에서 공통으로 발견되는 성공 패턴.
    Pattern Mining 서비스가 자동으로 생성합니다.
    """

    __tablename__ = "template_patterns"

    # 기본 식별자
    pattern_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)

    # 메타데이터
    name = Column(String(255), nullable=False, index=True)
    description = Column(Text, nullable=True)

    # 패턴 구조 (그래프의 일부)
    pattern_structure = Column(JSONType(), nullable=False)
    # {
    #   "nodes": {"classifier": {...}, "responder": {...}},
    #   "edges": [{"source": "classifier", "target": "responder", ...}],
    #   "entry_node": "classifier",
    #   "exit_nodes": ["responder"]
    # }

    # 적용 조건
    applicable_categories = Column(StringArrayType(), nullable=False, default=list)
    # ["customer_support", "content_generation"]

    # 품질 통계
    avg_quality_improvement = Column(Float, nullable=False, default=0.0)
    # 이 패턴을 사용한 AI들의 평균 품질 향상

    usage_count = Column(Integer, nullable=False, default=0)

    # 발견 소스
    discovered_from_templates = Column(JSONType(), nullable=False, default=list)
    # [template_id1, template_id2, ...]

    # 타임스탬프
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
