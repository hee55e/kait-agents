"""Add performance indexes for better query performance

Revision ID: 20250119_performance_indexes
Revises: a1b2c3d4e5f6
Create Date: 2025-01-19 12:00:00

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "20250119_performance_indexes"
down_revision = "a1b2c3d4e5f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 사용자 테이블 인덱스
    op.create_index("idx_users_email", "users", ["email"], unique=True)
    op.create_index("idx_users_created_at", "users", ["created_at"])

    # AI 인스턴스 테이블 인덱스
    op.create_index("idx_ai_instances_user_id", "ai_instances", ["user_id"])
    op.create_index("idx_ai_instances_created_at", "ai_instances", ["created_at"])

    # 프로세서 단위 테이블 인덱스
    op.create_index("idx_processor_units_user_id", "processor_units", ["user_id"])
    op.create_index("idx_processor_units_processor_type", "processor_units", ["processor_type"])
    op.create_index("idx_processor_units_created_at", "processor_units", ["created_at"])

    # 채팅 세션 테이블 인덱스
    op.create_index("idx_chat_sessions_user_id", "chat_sessions", ["user_id"])
    op.create_index("idx_chat_sessions_ai_instance_id", "chat_sessions", ["ai_instance_id"])
    op.create_index("idx_chat_sessions_created_at", "chat_sessions", ["created_at"])
    op.create_index("idx_chat_sessions_updated_at", "chat_sessions", ["updated_at"])

    # 채팅 메모리 테이블 인덱스
    op.create_index("idx_chat_memory_session_id", "chat_memory", ["session_id"])
    op.create_index("idx_chat_memory_role", "chat_memory", ["role"])
    op.create_index("idx_chat_memory_created_at", "chat_memory", ["created_at"])

    # 코퍼스 테이블 인덱스
    op.create_index("idx_corpus_user_id", "corpus", ["user_id"])
    op.create_index("idx_corpus_title", "corpus", ["title"])
    op.create_index("idx_corpus_created_at", "corpus", ["created_at"])

    # 컨텍스트 필터 테이블 인덱스
    op.create_index("idx_context_filters_user_id", "context_filters", ["user_id"])
    op.create_index("idx_context_filters_filter_type", "context_filters", ["filter_type"])

    # 워크스페이스 테이블 인덱스
    op.create_index("idx_workspace_user_id", "workspace", ["user_id"])
    op.create_index("idx_workspace_item_type", "workspace", ["item_type"])
    op.create_index("idx_workspace_created_at", "workspace", ["created_at"])


def downgrade() -> None:
    # 인덱스 제거 (역순)
    op.drop_index("idx_workspace_created_at", "workspace")
    op.drop_index("idx_workspace_item_type", "workspace")
    op.drop_index("idx_workspace_user_id", "workspace")

    op.drop_index("idx_context_filters_filter_type", "context_filters")
    op.drop_index("idx_context_filters_user_id", "context_filters")

    op.drop_index("idx_corpus_created_at", "corpus")
    op.drop_index("idx_corpus_title", "corpus")
    op.drop_index("idx_corpus_user_id", "corpus")

    op.drop_index("idx_chat_memory_created_at", "chat_memory")
    op.drop_index("idx_chat_memory_role", "chat_memory")
    op.drop_index("idx_chat_memory_session_id", "chat_memory")

    op.drop_index("idx_chat_sessions_updated_at", "chat_sessions")
    op.drop_index("idx_chat_sessions_created_at", "chat_sessions")
    op.drop_index("idx_chat_sessions_ai_instance_id", "chat_sessions")
    op.drop_index("idx_chat_sessions_user_id", "chat_sessions")

    op.drop_index("idx_processor_units_created_at", "processor_units")
    op.drop_index("idx_processor_units_processor_type", "processor_units")
    op.drop_index("idx_processor_units_user_id", "processor_units")

    op.drop_index("idx_ai_instances_created_at", "ai_instances")
    op.drop_index("idx_ai_instances_user_id", "ai_instances")

    op.drop_index("idx_users_created_at", "users")
    op.drop_index("idx_users_email", "users")
