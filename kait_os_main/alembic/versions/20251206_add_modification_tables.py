"""add modification tables for self-modification (Phase 5)

Revision ID: 20251206_modification_tables
Revises: 20251204_memory_fields
Create Date: 2025-12-06

Purpose:
- AI의 자기 수정 이력을 추적하기 위한 테이블 생성
- 샌드박스 테스트, 품질 게이트, 롤백 기능 지원
- Phase 5: Self-Modification 기능 구현

Tables:
- graph_modifications: AI 그래프 수정 이력
- modification_policies: AI별 수정 정책
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20251206_modification_tables"
down_revision = "20251204_memory_fields"
branch_labels = None
depends_on = None


def upgrade():
    """Create graph_modifications and modification_policies tables."""

    # 1. graph_modifications 테이블 생성
    op.create_table(
        "graph_modifications",
        # Primary Key
        sa.Column(
            "modification_id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
            comment="고유 수정 ID",
        ),
        # Foreign Key - AI Instance
        sa.Column(
            "ai_instance_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"),
            nullable=False,
            index=True,
            comment="수정 대상 AI 인스턴스 ID",
        ),
        # Modification Type & Status
        sa.Column(
            "modification_type",
            sa.String(50),
            nullable=False,
            comment="수정 타입: add_node, remove_node, update_node, add_edge, remove_edge, update_edge, update_config",
        ),
        sa.Column(
            "status",
            sa.String(20),
            nullable=False,
            default="pending",
            index=True,
            comment="수정 상태: pending, sandbox_testing, approved, applied, rejected, rolled_back",
        ),
        # Modification Content (JSONB)
        sa.Column("before_state", postgresql.JSONB, nullable=False, comment="수정 전 cognitive_pipeline 상태"),
        sa.Column("after_state", postgresql.JSONB, nullable=False, comment="수정 후 cognitive_pipeline 상태"),
        sa.Column("modification_delta", postgresql.JSONB, nullable=False, comment="변경 내용만 (diff)"),
        # Reason & Suggester
        sa.Column("reason", sa.Text, nullable=False, comment="수정 이유"),
        sa.Column("suggested_by", sa.String(50), nullable=False, default="ai", comment="제안자: ai, user, system"),
        # Quality Metrics
        sa.Column("quality_before", sa.Float, nullable=True, comment="수정 전 품질 점수"),
        sa.Column("quality_after_sandbox", sa.Float, nullable=True, comment="샌드박스 테스트 후 품질 점수"),
        sa.Column("quality_after_production", sa.Float, nullable=True, comment="실제 적용 후 품질 점수"),
        # Sandbox Test Results
        sa.Column("sandbox_test_results", postgresql.JSONB, nullable=True, comment="샌드박스 테스트 결과 상세"),
        # Approval Info
        sa.Column("approved_by", postgresql.UUID(as_uuid=True), nullable=True, comment="승인자 user_id (수동 승인 시)"),
        sa.Column("approval_method", sa.String(20), nullable=True, comment="승인 방법: auto, manual, hitl"),
        sa.Column("approval_note", sa.Text, nullable=True, comment="승인/거부 사유"),
        # Rollback Info
        sa.Column("reverted", sa.Boolean, default=False, comment="롤백 여부"),
        sa.Column("reverted_at", sa.DateTime(timezone=True), nullable=True, comment="롤백 시간"),
        sa.Column("revert_reason", sa.Text, nullable=True, comment="롤백 사유"),
        sa.Column(
            "reverted_by", postgresql.UUID(as_uuid=True), nullable=True, comment="롤백 수행자 user_id (None: 자동)"
        ),
        # Parent Modification (for chain rollback)
        sa.Column(
            "parent_modification_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("graph_modifications.modification_id", ondelete="SET NULL"),
            nullable=True,
            comment="부모 수정 ID (체인 롤백용)",
        ),
        # Timestamps
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
            comment="생성 시간",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
            comment="마지막 업데이트 시간",
        ),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True, comment="적용 시간"),
    )

    # 2. modification_policies 테이블 생성
    op.create_table(
        "modification_policies",
        # Primary Key
        sa.Column(
            "policy_id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
            comment="고유 정책 ID",
        ),
        # Foreign Key - AI Instance (1:1 관계)
        sa.Column(
            "ai_instance_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
            comment="정책 대상 AI 인스턴스 ID",
        ),
        # Auto-approval Conditions
        sa.Column("auto_approve_on_improvement", sa.Boolean, default=True, comment="품질 향상 시 자동 승인"),
        sa.Column("auto_approve_on_maintain", sa.Boolean, default=True, comment="품질 유지 시 자동 승인"),
        sa.Column("auto_reject_on_degradation", sa.Boolean, default=True, comment="품질 하락 시 자동 거부"),
        sa.Column("quality_threshold", sa.Float, default=0.1, comment="품질 하락 임계값 (0.1 = 10%)"),
        # Allowed Modifications
        sa.Column(
            "allowed_modification_types",
            postgresql.JSONB,
            nullable=True,
            server_default="[]",
            comment="허용된 수정 타입 목록 (빈 배열: 모두 허용)",
        ),
        # Limits
        sa.Column("max_modifications_per_day", sa.Float, default=10, comment="일일 최대 수정 횟수"),
        sa.Column("require_sandbox_test", sa.Boolean, default=True, comment="샌드박스 테스트 필수 여부"),
        sa.Column("require_human_approval", sa.Boolean, default=False, comment="인간 승인 필수 여부"),
        # Auto-rollback
        sa.Column("auto_rollback_enabled", sa.Boolean, default=True, comment="자동 롤백 활성화"),
        sa.Column("auto_rollback_threshold", sa.Float, default=0.15, comment="자동 롤백 임계값 (0.15 = 15% 품질 하락)"),
        # Timestamps
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
            comment="생성 시간",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
            comment="마지막 업데이트 시간",
        ),
    )

    # 3. 인덱스 생성
    # graph_modifications 인덱스
    op.create_index(
        "ix_graph_modifications_ai_created",
        "graph_modifications",
        ["ai_instance_id", "created_at"],
        postgresql_using="btree",
    )
    op.create_index(
        "ix_graph_modifications_status_created",
        "graph_modifications",
        ["status", "created_at"],
        postgresql_using="btree",
    )
    op.create_index(
        "ix_graph_modifications_reverted",
        "graph_modifications",
        ["ai_instance_id", "reverted"],
        postgresql_using="btree",
    )


def downgrade():
    """Drop graph_modifications and modification_policies tables."""

    # 인덱스 삭제
    op.drop_index("ix_graph_modifications_reverted", table_name="graph_modifications")
    op.drop_index("ix_graph_modifications_status_created", table_name="graph_modifications")
    op.drop_index("ix_graph_modifications_ai_created", table_name="graph_modifications")

    # 테이블 삭제
    op.drop_table("modification_policies")
    op.drop_table("graph_modifications")
