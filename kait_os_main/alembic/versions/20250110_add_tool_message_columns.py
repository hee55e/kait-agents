"""add tool_calls and tool_call_id columns to chat_messages

Revision ID: 20250110_tool_cols
Revises: 1adfa2235fc8
Create Date: 2025-01-10 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20250110_tool_cols"
down_revision = "1adfa2235fc8"  # ✅ Fixed: 존재하는 리비전으로 변경
branch_labels = None
depends_on = None


def upgrade():
    """
    chat_messages 테이블에 도구 사용 메시지 지원을 위한 컬럼 추가

    - tool_calls: assistant 메시지가 도구를 호출할 때 사용 (JSONB 배열)
    - tool_call_id: tool 메시지가 어떤 도구 호출에 대한 응답인지 추적 (TEXT)
    """
    # tool_calls 컬럼 추가 (assistant 메시지용)
    op.add_column("chat_messages", sa.Column("tool_calls", postgresql.JSONB(astext_type=sa.Text()), nullable=True))

    # tool_call_id 컬럼 추가 (tool 메시지용)
    op.add_column("chat_messages", sa.Column("tool_call_id", sa.String(length=255), nullable=True))

    # 인덱스 추가 (tool_call_id로 빠른 검색 가능)
    op.create_index(
        "ix_chat_messages_tool_call_id",
        "chat_messages",
        ["tool_call_id"],
        unique=False,
        postgresql_where=sa.text("tool_call_id IS NOT NULL"),
    )


def downgrade():
    """롤백 시 추가된 컬럼과 인덱스 제거"""
    op.drop_index("ix_chat_messages_tool_call_id", table_name="chat_messages")
    op.drop_column("chat_messages", "tool_call_id")
    op.drop_column("chat_messages", "tool_calls")
