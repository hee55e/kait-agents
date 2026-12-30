"""add output_type column to user_tools

Revision ID: 20251121_output_type
Revises: 20251120_fts_gin
Create Date: 2025-11-21

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20251121_output_type"
down_revision = "20251120_fts_gin"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """
    user_tools 테이블에 output_type 컬럼 추가

    목적:
    - 도구의 출력 타입을 지정 (text, image_generation, audio, video)
    - image_generation 타입 도구는 cognitiveSegments에 이미지 메타데이터 저장
    - Gemini imagen처럼 히스토리에서 이미지 복원 가능
    """

    # output_type 컬럼 추가 (기본값: 'text')
    op.add_column(
        "user_tools", sa.Column("output_type", sa.String(50), nullable=False, server_default=sa.text("'text'"))
    )


def downgrade() -> None:
    """
    Rollback: output_type 컬럼 제거
    """
    op.drop_column("user_tools", "output_type")
