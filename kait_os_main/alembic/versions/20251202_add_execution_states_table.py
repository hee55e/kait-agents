"""add execution_states table for async task queue

Revision ID: 20251202_execution_states
Revises: 20251201_expand_profile_image
Create Date: 2025-12-02

Purpose:
- 비동기 그래프 실행 상태를 추적하기 위한 테이블 생성
- arq 작업 큐와 연동하여 클라이언트 연결과 독립적인 실행 지원
- Redis Pub/Sub 이벤트 채널과 함께 사용

Fields:
- execution_id: 고유 실행 ID (즉시 클라이언트에 반환)
- status: pending, running, completed, failed, interrupted, timeout
- input_data: 원본 요청 데이터 (JSONB)
- run_cache: 실행 중 캐시 데이터 (JSONB)
- final_output: 최종 결과 (JSONB)
- error_info: 에러 정보 (JSONB)
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20251202_execution_states"
down_revision = "20251201_expand_profile_image"
branch_labels = None
depends_on = None


def upgrade():
    """Create execution_states table with indexes"""
    op.create_table(
        "execution_states",
        # Primary Key
        sa.Column(
            "execution_id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            comment="고유 실행 ID (클라이언트에게 즉시 반환)",
        ),
        # Foreign Keys
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chat_sessions.session_id", ondelete="SET NULL"),
            nullable=True,
            index=True,
            comment="연관된 채팅 세션 ID",
        ),
        sa.Column(
            "ai_instance_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"),
            nullable=False,
            index=True,
            comment="실행 대상 AI 인스턴스 ID",
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.user_id", ondelete="CASCADE"),
            nullable=False,
            index=True,
            comment="실행 요청 사용자 ID",
        ),
        # Execution Status
        sa.Column(
            "status",
            sa.String(50),
            nullable=False,
            default="pending",
            index=True,
            comment="실행 상태: pending, running, completed, failed, interrupted, timeout",
        ),
        sa.Column("current_node_id", sa.String(255), nullable=True, comment="현재 실행 중인 노드 ID"),
        sa.Column("current_step", sa.Integer, default=0, comment="현재 실행 단계 번호"),
        sa.Column("total_steps", sa.Integer, default=0, comment="예상 총 단계 수"),
        # Data Storage (JSONB)
        sa.Column("input_data", postgresql.JSONB, nullable=False, comment="원본 요청 데이터 (ConversationTurnRequest)"),
        sa.Column(
            "run_cache", postgresql.JSONB, nullable=True, default={}, comment="실행 중 캐시 데이터 (노드 출력 등)"
        ),
        sa.Column("final_output", postgresql.JSONB, nullable=True, comment="최종 실행 결과"),
        sa.Column("error_info", postgresql.JSONB, nullable=True, comment="에러 발생 시 상세 정보"),
        # Timestamps
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
            comment="실행 요청 시간",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
            comment="마지막 상태 업데이트 시간",
        ),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), nullable=True, comment="실제 실행 시작 시간 (워커 픽업 시)"
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True, comment="실행 완료 시간"),
    )

    # Composite indexes for common queries
    op.create_index(
        "ix_execution_states_user_created", "execution_states", ["user_id", "created_at"], postgresql_using="btree"
    )
    op.create_index(
        "ix_execution_states_status_created", "execution_states", ["status", "created_at"], postgresql_using="btree"
    )
    op.create_index(
        "ix_execution_states_ai_instance_created",
        "execution_states",
        ["ai_instance_id", "created_at"],
        postgresql_using="btree",
    )


def downgrade():
    """Drop execution_states table and indexes"""
    op.drop_index("ix_execution_states_ai_instance_created", table_name="execution_states")
    op.drop_index("ix_execution_states_status_created", table_name="execution_states")
    op.drop_index("ix_execution_states_user_created", table_name="execution_states")
    op.drop_table("execution_states")
