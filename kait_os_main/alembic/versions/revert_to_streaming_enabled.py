"""Revert to streaming_enabled (FINAL VERSION)

✅ This migration corrects the previous rename_streaming_column.py mistake.
Final field name: streaming_enabled (positive logic, default=True)

📌 CURRENT STATE (2025-01-24):
- Active field name: streaming_enabled (positive logic, default=True)
- Location: user_executor_configs.streaming_enabled (Boolean)
- Default value: True (streaming ON by default)

🔄 What this migration does:
Handles 3 scenarios to ensure consistent field naming:
1. disable_streaming exists → convert to streaming_enabled (inverted logic)
2. enable_streaming exists → rename to streaming_enabled
3. streaming_enabled exists → no-op

✅ Migration completed successfully - current state is correct.

Revision ID: revert_to_streaming_enabled
Revises: rename_streaming_column
Create Date: 2024-12-28

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers
revision = "revert_to_streaming_enabled"
down_revision = "rename_streaming_column"
branch_labels = None
depends_on = None


def upgrade():
    """disable_streaming을 다시 streaming_enabled로 변경"""

    # 현재 컬럼 확인을 위한 쿼리
    conn = op.get_bind()
    result = conn.execute(
        sa.text("""
        SELECT column_name 
        FROM information_schema.columns 
        WHERE table_name = 'user_executor_configs' 
        AND column_name IN ('streaming_enabled', 'disable_streaming', 'enable_streaming')
    """)
    )
    existing_columns = [row[0] for row in result]

    # disable_streaming이 있고 streaming_enabled가 없으면 변경
    if "disable_streaming" in existing_columns and "streaming_enabled" not in existing_columns:
        # 1. 새 컬럼 추가
        op.add_column("user_executor_configs", sa.Column("streaming_enabled", sa.Boolean(), nullable=True))

        # 2. 데이터 변환 (disable_streaming의 반대값)
        op.execute("""
            UPDATE user_executor_configs 
            SET streaming_enabled = NOT disable_streaming
        """)

        # 3. NOT NULL 제약 추가
        op.alter_column("user_executor_configs", "streaming_enabled", nullable=False, server_default="true")

        # 4. 기존 컬럼 삭제
        op.drop_column("user_executor_configs", "disable_streaming")

        print("✅ Reverted from disable_streaming to streaming_enabled")

    # enable_streaming이 있으면 streaming_enabled로 이름 변경
    elif "enable_streaming" in existing_columns and "streaming_enabled" not in existing_columns:
        op.alter_column("user_executor_configs", "enable_streaming", new_column_name="streaming_enabled")
        print("✅ Renamed enable_streaming to streaming_enabled")

    else:
        print("ℹ️ streaming_enabled already exists or no changes needed")


def downgrade():
    """되돌리기 - streaming_enabled를 disable_streaming으로"""
    # 1. 새 컬럼 추가
    op.add_column("user_executor_configs", sa.Column("disable_streaming", sa.Boolean(), nullable=True))

    # 2. 데이터 변환
    op.execute("""
        UPDATE user_executor_configs 
        SET disable_streaming = NOT streaming_enabled
    """)

    # 3. NOT NULL 제약 추가
    op.alter_column("user_executor_configs", "disable_streaming", nullable=False, server_default="false")

    # 4. 기존 컬럼 삭제
    op.drop_column("user_executor_configs", "streaming_enabled")
