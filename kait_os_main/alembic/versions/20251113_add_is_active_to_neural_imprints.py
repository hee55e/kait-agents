"""add is_on to neural_imprints

⚠️ NOTE: 파일명과 내용 불일치 - 파일명은 'add_is_active'이지만 실제로는 'is_on' 컬럼 추가
         프론트엔드 호환성을 위해 is_on 필드명 사용 (is_active 대신)
         파일명 변경은 alembic_version 테이블 불일치 위험으로 주석으로만 표시

Revision ID: 20251113_add_is_on
Revises: 20250110_add_gin_index
Create Date: 2025-11-13 09:20:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20251113_add_is_on"
down_revision = "20250110_add_gin_index"  # ✅ Fixed: 최신 마이그레이션 체인 끝으로 변경
branch_labels = None
depends_on = None


def upgrade():
    """
    neural_imprints 테이블에 is_on 컬럼 추가
    프론트엔드 호환성을 위해 is_on 필드명 사용 (is_active 대신)
    기본값은 false로 설정하여 기존 데이터는 비활성 상태로 유지
    """
    # is_on 컬럼 추가 (nullable=False, 기본값 false)
    op.add_column("neural_imprints", sa.Column("is_on", sa.Boolean(), nullable=False, server_default=sa.text("false")))

    # 인덱스 추가 (활성화된 각인 조회 성능 향상)
    op.create_index("ix_neural_imprints_is_on", "neural_imprints", ["is_on"], unique=False)

    # 복합 인덱스 추가 (user_id + processor_id + is_on 조회 최적화)
    op.create_index(
        "ix_neural_imprints_user_processor_on", "neural_imprints", ["user_id", "processor_id", "is_on"], unique=False
    )


def downgrade():
    """
    is_on 컬럼 및 관련 인덱스 제거
    """
    # 인덱스 제거
    op.drop_index("ix_neural_imprints_user_processor_on", table_name="neural_imprints")
    op.drop_index("ix_neural_imprints_is_on", table_name="neural_imprints")

    # 컬럼 제거
    op.drop_column("neural_imprints", "is_on")
