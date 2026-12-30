# 파일명: db_models/modification.py
"""
Graph Modification Model

Phase 5: Self-Modification
AI가 자신의 구조를 수정한 이력을 추적합니다.
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, String, Text
from sqlalchemy.orm import relationship

from kait_os_main.db_models.database import Base

from .types import JSONType, UUIDType


class GraphModification(Base):
    """
    그래프 수정 이력

    AI가 자신의 cognitive_pipeline을 수정할 때마다 기록됩니다.
    롤백, 품질 추적, 감사 로그에 사용됩니다.
    """

    __tablename__ = "graph_modifications"

    modification_id = Column(
        UUIDType(),
        primary_key=True,
        default=uuid.uuid4,
    )

    ai_instance_id = Column(
        UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"), nullable=False, index=True
    )

    # 수정 타입
    modification_type = Column(String(50), nullable=False)
    # add_node, remove_node, update_node, add_edge, remove_edge,
    # update_edge, update_config, clone_from_template, bulk_update

    # 수정 상태
    status = Column(String(20), nullable=False, default="pending", index=True)
    # pending: 제안됨
    # sandbox_testing: 샌드박스 테스트 중
    # approved: 승인됨 (적용 대기)
    # applied: 적용됨
    # rejected: 거부됨
    # rolled_back: 롤백됨

    # 수정 내용
    before_state = Column(JSONType(), nullable=False)  # 수정 전 cognitive_pipeline
    after_state = Column(JSONType(), nullable=False)  # 수정 후 cognitive_pipeline
    modification_delta = Column(JSONType(), nullable=False)  # 변경 내용만 (diff)

    # 수정 이유
    reason = Column(Text, nullable=False)
    suggested_by = Column(String(50), nullable=False, default="ai")
    # ai: AI 자체 제안
    # user: 사용자 요청
    # system: 시스템 자동 (품질 기반)

    # 품질 메트릭
    quality_before = Column(Float, nullable=True)  # 수정 전 품질 점수
    quality_after_sandbox = Column(Float, nullable=True)  # 샌드박스 테스트 결과
    quality_after_production = Column(Float, nullable=True)  # 실제 적용 후 (나중에 업데이트)

    # 샌드박스 테스트 결과
    sandbox_test_results = Column(JSONType(), nullable=True)
    # {
    #   "passed": 5,
    #   "failed": 1,
    #   "skipped": 0,
    #   "errors": ["..."],
    #   "test_cases": [...]
    # }

    # 승인 정보
    approved_by = Column(UUIDType(), nullable=True)  # user_id (수동 승인 시)
    approval_method = Column(String(20), nullable=True)
    # auto: 자동 승인 (품질 유지/향상)
    # manual: 관리자 수동 승인
    # hitl: HITL 노드 통한 승인

    approval_note = Column(Text, nullable=True)  # 승인/거부 사유

    # 롤백 정보
    reverted = Column(Boolean, default=False)
    reverted_at = Column(DateTime, nullable=True)
    revert_reason = Column(Text, nullable=True)
    reverted_by = Column(UUIDType(), nullable=True)  # user_id or None (자동)

    # 연관 수정 (체인 롤백용)
    parent_modification_id = Column(
        UUIDType(), ForeignKey("graph_modifications.modification_id", ondelete="SET NULL"), nullable=True
    )

    # 타임스탬프
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    applied_at = Column(DateTime, nullable=True)

    # 관계
    ai_instance = relationship("AIInstance", backref="modifications")

    def __repr__(self):
        return f"<GraphModification(id={self.modification_id}, type={self.modification_type}, status={self.status})>"

    def to_dict(self):
        """API 응답용 딕셔너리 변환"""
        return {
            "modification_id": str(self.modification_id),
            "ai_instance_id": str(self.ai_instance_id),
            "modification_type": self.modification_type,
            "status": self.status,
            "reason": self.reason,
            "suggested_by": self.suggested_by,
            "quality_before": self.quality_before,
            "quality_after_sandbox": self.quality_after_sandbox,
            "quality_after_production": self.quality_after_production,
            "reverted": self.reverted,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "applied_at": self.applied_at.isoformat() if self.applied_at else None,
        }

    @property
    def quality_change(self) -> float:
        """품질 변화량 (음수: 하락, 양수: 향상)"""
        if self.quality_before is None:
            return 0.0
        quality_after = self.quality_after_production or self.quality_after_sandbox
        if quality_after is None:
            return 0.0
        return quality_after - self.quality_before


class ModificationPolicy(Base):
    """
    수정 정책

    AI Instance별 수정 허용 범위와 자동 승인 조건을 정의합니다.
    """

    __tablename__ = "modification_policies"

    policy_id = Column(
        UUIDType(),
        primary_key=True,
        default=uuid.uuid4,
    )

    ai_instance_id = Column(
        UUIDType(),
        ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"),
        nullable=False,
        unique=True,  # 1:1 관계
    )

    # 자동 승인 조건
    auto_approve_on_improvement = Column(Boolean, default=True)
    auto_approve_on_maintain = Column(Boolean, default=True)
    auto_reject_on_degradation = Column(Boolean, default=True)
    quality_threshold = Column(Float, default=0.1)  # 10% 이상 하락 시 거부

    # 허용된 수정 타입
    allowed_modification_types = Column(JSONType(), default=list)
    # ["update_config", "add_node"] - 빈 리스트면 모두 허용

    # 제한 사항
    max_modifications_per_day = Column(Float, default=10)  # 일일 수정 제한
    require_sandbox_test = Column(Boolean, default=True)
    require_human_approval = Column(Boolean, default=False)

    # 자동 롤백 조건
    auto_rollback_enabled = Column(Boolean, default=True)
    auto_rollback_threshold = Column(Float, default=0.15)  # 15% 품질 하락

    # 타임스탬프
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"<ModificationPolicy(ai_instance_id={self.ai_instance_id})>"
