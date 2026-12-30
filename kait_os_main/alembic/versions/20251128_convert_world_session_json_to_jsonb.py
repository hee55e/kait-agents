"""convert world_session JSON columns to JSONB for better performance

Revision ID: 20251128_json_to_jsonb
Revises: 20251126_add_user_connectors_table
Create Date: 2025-11-28 00:00:00.000000

Performance Benefits:
- JSONB는 바이너리 형식으로 저장되어 파싱 오버헤드 없음
- GIN 인덱스 사용 가능 (향후 확장성)
- 중복 키 제거 및 키 정렬로 효율성 향상

Changed columns:
- world_sessions.private_config: JSON → JSONB
- world_sessions.public_config: JSON → JSONB
- world_sessions.session_metadata: JSON → JSONB
- session_participants.permissions: JSON → JSONB
- session_participants.ai_config: JSON → JSONB
- world_session_messages.content: JSON → JSONB
- world_session_history.session_metadata: JSON → JSONB
- world_session_history.participants: JSON → JSONB
"""

from alembic import op
from sqlalchemy.dialects.postgresql import JSON, JSONB

# revision identifiers, used by Alembic.
revision = "20251128_json_to_jsonb"
down_revision = "20251126_user_connectors"
branch_labels = None
depends_on = None


def upgrade():
    """
    world_session 관련 테이블의 JSON 컬럼을 JSONB로 변환
    기존 데이터는 자동으로 변환됨 (PostgreSQL 내부 처리)
    """

    # world_sessions 테이블
    op.alter_column(
        "world_sessions",
        "private_config",
        type_=JSONB,
        existing_type=JSON,
        existing_nullable=True,
        postgresql_using="private_config::jsonb",
    )

    op.alter_column(
        "world_sessions",
        "public_config",
        type_=JSONB,
        existing_type=JSON,
        existing_nullable=True,
        postgresql_using="public_config::jsonb",
    )

    op.alter_column(
        "world_sessions",
        "session_metadata",
        type_=JSONB,
        existing_type=JSON,
        existing_nullable=True,
        postgresql_using="session_metadata::jsonb",
    )

    # session_participants 테이블
    op.alter_column(
        "session_participants",
        "permissions",
        type_=JSONB,
        existing_type=JSON,
        existing_nullable=True,
        postgresql_using="permissions::jsonb",
    )

    op.alter_column(
        "session_participants",
        "ai_config",
        type_=JSONB,
        existing_type=JSON,
        existing_nullable=True,
        postgresql_using="ai_config::jsonb",
    )

    # world_session_messages 테이블
    op.alter_column(
        "world_session_messages",
        "content",
        type_=JSONB,
        existing_type=JSON,
        existing_nullable=False,
        postgresql_using="content::jsonb",
    )

    # world_session_history 테이블
    op.alter_column(
        "world_session_history",
        "session_metadata",
        type_=JSONB,
        existing_type=JSON,
        existing_nullable=True,
        postgresql_using="session_metadata::jsonb",
    )

    op.alter_column(
        "world_session_history",
        "participants",
        type_=JSONB,
        existing_type=JSON,
        existing_nullable=False,
        postgresql_using="participants::jsonb",
    )


def downgrade():
    """
    JSONB를 다시 JSON으로 되돌림
    데이터 손실 없음 (단, 성능 최적화는 상실)
    """

    # world_sessions 테이블
    op.alter_column(
        "world_sessions",
        "private_config",
        type_=JSON,
        existing_type=JSONB,
        existing_nullable=True,
        postgresql_using="private_config::json",
    )

    op.alter_column(
        "world_sessions",
        "public_config",
        type_=JSON,
        existing_type=JSONB,
        existing_nullable=True,
        postgresql_using="public_config::json",
    )

    op.alter_column(
        "world_sessions",
        "session_metadata",
        type_=JSON,
        existing_type=JSONB,
        existing_nullable=True,
        postgresql_using="session_metadata::json",
    )

    # session_participants 테이블
    op.alter_column(
        "session_participants",
        "permissions",
        type_=JSON,
        existing_type=JSONB,
        existing_nullable=True,
        postgresql_using="permissions::json",
    )

    op.alter_column(
        "session_participants",
        "ai_config",
        type_=JSON,
        existing_type=JSONB,
        existing_nullable=True,
        postgresql_using="ai_config::json",
    )

    # world_session_messages 테이블
    op.alter_column(
        "world_session_messages",
        "content",
        type_=JSON,
        existing_type=JSONB,
        existing_nullable=False,
        postgresql_using="content::json",
    )

    # world_session_history 테이블
    op.alter_column(
        "world_session_history",
        "session_metadata",
        type_=JSON,
        existing_type=JSONB,
        existing_nullable=True,
        postgresql_using="session_metadata::json",
    )

    op.alter_column(
        "world_session_history",
        "participants",
        type_=JSON,
        existing_type=JSONB,
        existing_nullable=False,
        postgresql_using="participants::json",
    )
