"""Add exclude_from_final_context to processor_units

Revision ID: add_exclude_from_final_context
Revises: add_user_executor_config
Create Date: 2025-01-25

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "add_exclude_from_final_context"
down_revision = "add_artifact_library"
branch_labels = None
depends_on = None


def upgrade():
    # processor_units 테이블에 exclude_from_final_context 필드 추가
    op.add_column(
        "processor_units",
        sa.Column(
            "exclude_from_final_context",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
            comment="True일 경우, 이 프로세서의 출력은 UI에만 표시되고 최종 응답 컨텍스트에서 제외됨",
        ),
    )

    # 기존 레코드에 대해 기본값 설정 (이미 server_default가 있지만 명시적으로)
    op.execute("""
        UPDATE processor_units 
        SET exclude_from_final_context = false 
        WHERE exclude_from_final_context IS NULL
    """)


def downgrade():
    # exclude_from_final_context 필드 제거
    op.drop_column("processor_units", "exclude_from_final_context")
