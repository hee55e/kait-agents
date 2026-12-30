"""DEPRECATED: This migration was immediately reverted.

⚠️ DO NOT USE - Kept for historical reference only.
Original intent: Rename enable_streaming → disable_streaming (inverted logic)
This change was immediately rolled back in revert_to_streaming_enabled.py

📌 CURRENT STATE (2025-01-24):
- Active field name: streaming_enabled (positive logic, default=True)
- Location: user_executor_configs.streaming_enabled (Boolean)
- Migration history: enable_streaming → disable_streaming → streaming_enabled

🔄 Migration Timeline:
1. [add_user_executor_config.py] Created enable_streaming column
2. [rename_streaming_column.py] ❌ Mistakenly renamed to disable_streaming (inverted logic)
3. [revert_to_streaming_enabled.py] ✅ Corrected to streaming_enabled (positive logic)

✅ No action needed - current state is correct.

Revision ID: rename_streaming_column
Revises: add_save_tool_history
Create Date: 2024-12-28

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers
revision = "rename_streaming_column"
down_revision = "add_save_tool_history"
branch_labels = None
depends_on = None


def upgrade():
    # 1. 새 컬럼 추가
    op.add_column("user_executor_configs", sa.Column("disable_streaming", sa.Boolean(), nullable=True))

    # 2. 데이터 마이그레이션 (enable_streaming의 반대값)
    op.execute("""
        UPDATE user_executor_configs 
        SET disable_streaming = NOT enable_streaming
    """)

    # 3. NOT NULL 제약 추가
    op.alter_column("user_executor_configs", "disable_streaming", nullable=False, server_default="false")

    # 4. 기존 컬럼 삭제
    op.drop_column("user_executor_configs", "enable_streaming")


def downgrade():
    # 1. 기존 컬럼 복원
    op.add_column("user_executor_configs", sa.Column("enable_streaming", sa.Boolean(), nullable=True))

    # 2. 데이터 복원
    op.execute("""
        UPDATE user_executor_configs 
        SET enable_streaming = NOT disable_streaming
    """)

    # 3. NOT NULL 제약 추가
    op.alter_column("user_executor_configs", "enable_streaming", nullable=False, server_default="true")

    # 4. 새 컬럼 삭제
    op.drop_column("user_executor_configs", "disable_streaming")
