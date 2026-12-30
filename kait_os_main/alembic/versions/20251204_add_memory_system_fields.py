"""add memory system fields (tags, retry tracking)

Revision ID: 20251204_memory_fields
Revises: 65411a1a14da
Create Date: 2025-12-04

Purpose:
- AIInstance에 tags 필드 추가 (Memory System 검색/필터링용)
- ExecutionState에 retry_count, retry_of 필드 추가 (재시도 추적용)

Fields:
- ai_instances.tags: ARRAY(TEXT) - 임베딩 검색 및 필터링용 태그
- execution_states.retry_count: INTEGER - 재시도 횟수
- execution_states.retry_of: UUID (FK) - 재시도 원본 실행 ID
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20251204_memory_fields"
down_revision = "65411a1a14da"
branch_labels = None
depends_on = None


def upgrade():
    """Add memory system fields to ai_instances and execution_states tables."""

    # 1. ai_instances.tags - 태그 배열 추가
    op.add_column(
        "ai_instances",
        sa.Column(
            "tags",
            postgresql.ARRAY(sa.String()),
            nullable=False,
            server_default="{}",
            comment="검색 및 필터링용 태그 (Memory System)",
        ),
    )

    # 2. execution_states.retry_count - 재시도 횟수
    op.add_column(
        "execution_states",
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0", comment="재시도 횟수"),
    )

    # 3. execution_states.retry_of - 재시도 원본 참조
    op.add_column(
        "execution_states",
        sa.Column(
            "retry_of",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("execution_states.execution_id", ondelete="SET NULL"),
            nullable=True,
            comment="재시도 원본 실행 ID (이 실행이 재시도인 경우)",
        ),
    )

    # 4. tags 검색을 위한 GIN 인덱스 추가
    op.create_index("ix_ai_instances_tags_gin", "ai_instances", ["tags"], postgresql_using="gin")


def downgrade():
    """Remove memory system fields."""

    # 인덱스 먼저 삭제
    op.drop_index("ix_ai_instances_tags_gin", table_name="ai_instances")

    # 컬럼 삭제
    op.drop_column("execution_states", "retry_of")
    op.drop_column("execution_states", "retry_count")
    op.drop_column("ai_instances", "tags")
