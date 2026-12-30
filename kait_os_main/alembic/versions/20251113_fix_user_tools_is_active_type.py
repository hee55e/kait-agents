"""fix user_tools is_active column type from varchar to boolean

Revision ID: 20251113_fix_is_active
Revises: 20251113_add_is_on
Create Date: 2025-11-13

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20251113_fix_is_active"
down_revision = "20251113_add_is_on"  # Fixed: link to correct parent
branch_labels = None
depends_on = None


def upgrade() -> None:
    """
    user_tools.is_active 컬럼을 VARCHAR에서 BOOLEAN으로 변경

    문제:
    - DB 모델은 Boolean으로 정의되어 있음
    - 실제 DB 컬럼은 VARCHAR로 생성됨
    - 쿼리 시 타입 불일치 에러 발생: "character varying = boolean"
    """

    # 1. 임시 Boolean 컬럼 추가
    op.add_column("user_tools", sa.Column("is_active_bool", sa.Boolean(), nullable=True))

    # 2. 데이터 변환 (VARCHAR -> BOOLEAN)
    # 'true', 't', '1', 'yes', 'y' -> TRUE
    # 'false', 'f', '0', 'no', 'n', NULL, empty -> FALSE
    op.execute("""
        UPDATE user_tools
        SET is_active_bool = CASE
            WHEN LOWER(is_active::text) IN ('true', 't', '1', 'yes', 'y') THEN TRUE
            ELSE FALSE
        END
    """)

    # 3. 기존 컬럼 삭제
    op.drop_column("user_tools", "is_active")

    # 4. 새 컬럼 이름 변경
    op.alter_column(
        "user_tools", "is_active_bool", new_column_name="is_active", nullable=False, server_default=sa.text("true")
    )

    # 5. 인덱스 재생성 (기존 인덱스가 있다면 자동으로 갱신됨)
    # idx_user_tools_is_active는 이미 정의되어 있으므로 별도 작업 불필요


def downgrade() -> None:
    """
    Rollback: BOOLEAN을 다시 VARCHAR로 변경
    """

    # 1. 임시 VARCHAR 컬럼 추가
    op.add_column("user_tools", sa.Column("is_active_varchar", sa.String(10), nullable=True))

    # 2. 데이터 변환 (BOOLEAN -> VARCHAR)
    op.execute("""
        UPDATE user_tools
        SET is_active_varchar = CASE
            WHEN is_active = TRUE THEN 'true'
            ELSE 'false'
        END
    """)

    # 3. 기존 컬럼 삭제
    op.drop_column("user_tools", "is_active")

    # 4. 새 컬럼 이름 변경
    op.alter_column("user_tools", "is_active_varchar", new_column_name="is_active", nullable=False)
