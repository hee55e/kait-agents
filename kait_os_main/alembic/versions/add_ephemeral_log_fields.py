"""Add fields to ephemeral_task_context_logs

Revision ID: add_ephemeral_fields
Revises:
Create Date: 2025-08-21

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers
revision = "add_ephemeral_fields"
down_revision = "20250119_performance_indexes"
branch_labels = None
depends_on = None


def upgrade():
    # tool_call_id를 nullable로 변경
    op.alter_column("ephemeral_task_context_logs", "tool_call_id", existing_type=sa.String(), nullable=True)

    # status를 nullable로 변경하고 기본값 설정
    op.alter_column(
        "ephemeral_task_context_logs", "status", existing_type=sa.String(), nullable=True, server_default="completed"
    )

    # 새 컬럼 추가
    op.add_column(
        "ephemeral_task_context_logs", sa.Column("is_ai_response", sa.Boolean(), nullable=False, server_default="false")
    )

    op.add_column(
        "ephemeral_task_context_logs", sa.Column("iteration", sa.Integer(), nullable=False, server_default="0")
    )

    op.add_column(
        "ephemeral_task_context_logs",
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )


def downgrade():
    op.drop_column("ephemeral_task_context_logs", "created_at")
    op.drop_column("ephemeral_task_context_logs", "iteration")
    op.drop_column("ephemeral_task_context_logs", "is_ai_response")

    op.alter_column(
        "ephemeral_task_context_logs", "status", existing_type=sa.String(), nullable=False, server_default=None
    )

    op.alter_column("ephemeral_task_context_logs", "tool_call_id", existing_type=sa.String(), nullable=False)
