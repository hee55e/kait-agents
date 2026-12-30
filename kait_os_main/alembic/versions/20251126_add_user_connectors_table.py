"""add user_connectors table for OAuth token management

Revision ID: 20251126_user_connectors
Revises: 20251121_output_type
Create Date: 2025-11-26

Phase 2: Connector Abstraction Layer 리팩토링

RFC 9700 (2025) 및 MCP 2025 스펙 준수:
- OAuth 토큰을 별도 테이블에 저장 (JSONB 내장 대신)
- expires_at으로 만료 시간 관리
- 토큰 자동 갱신 지원

기존 UserExecutorConfig.custom_settings.oauth_tokens에서 마이그레이션:
1. user_connectors 테이블 생성
2. 기존 oauth_tokens 데이터를 새 테이블로 이전
3. 기존 데이터는 유지 (안전한 롤백 보장)
"""

import json
import logging

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20251126_user_connectors"
down_revision = "20251121_output_type"
branch_labels = None
depends_on = None

logger = logging.getLogger(__name__)


def upgrade() -> None:
    """
    1. user_connectors 테이블 생성
    2. 기존 oauth_tokens 데이터 마이그레이션
    """

    # 1. user_connectors 테이블 생성
    op.create_table(
        "user_connectors",
        sa.Column("connector_instance_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("connector_id", sa.String(100), nullable=False),
        sa.Column("connector_type", sa.String(50), nullable=False, server_default="mcp"),
        sa.Column("display_name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("icon_url", sa.String(500), nullable=True),
        sa.Column("status", sa.String(50), nullable=False, server_default="connected"),
        sa.Column("status_message", sa.Text, nullable=True),
        sa.Column("encrypted_credentials", sa.Text, nullable=True),
        sa.Column("config", postgresql.JSONB, nullable=True, server_default="{}"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_refreshed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    # 2. 유니크 제약조건 추가
    op.create_unique_constraint("uq_user_connectors", "user_connectors", ["user_id", "connector_id"])

    # 3. 인덱스 추가
    op.create_index("idx_user_connectors_user_id", "user_connectors", ["user_id"])
    op.create_index("idx_user_connectors_status", "user_connectors", ["status"])
    op.create_index("idx_user_connectors_expires_at", "user_connectors", ["expires_at"])

    # 4. 기존 oauth_tokens 데이터 마이그레이션
    # 참고: 이 마이그레이션은 온라인으로 실행되며,
    # 기존 custom_settings.oauth_tokens는 유지됨 (롤백 안전성)
    _migrate_existing_tokens()


def _migrate_existing_tokens() -> None:
    """
    UserExecutorConfig.custom_settings.oauth_tokens에서
    user_connectors 테이블로 데이터 이전
    """
    connection = op.get_bind()

    # 기존 토큰 데이터 조회
    result = connection.execute(
        text("""
        SELECT
            user_id,
            custom_settings->'oauth_tokens' as oauth_tokens
        FROM user_executor_configs
        WHERE custom_settings->'oauth_tokens' IS NOT NULL
          AND custom_settings->'oauth_tokens' != 'null'::jsonb
          AND jsonb_typeof(custom_settings->'oauth_tokens') = 'object'
    """)
    )

    migrated_count = 0

    for row in result:
        user_id = row.user_id
        oauth_tokens = row.oauth_tokens

        if not oauth_tokens:
            continue

        # 각 커넥터별로 처리
        for connector_id, token_data in oauth_tokens.items():
            if not isinstance(token_data, dict):
                continue

            # encrypted_credentials JSON 생성
            credentials = {}
            if "access_token" in token_data:
                credentials["access_token"] = token_data["access_token"]
            if "refresh_token" in token_data:
                credentials["refresh_token"] = token_data["refresh_token"]

            encrypted_credentials = json.dumps(credentials) if credentials else None

            # display_name 추출
            display_name = token_data.get("connector_name", connector_id.replace("_", " ").title())

            # created_at 추출 (있으면)
            created_at = token_data.get("created_at")

            # connector_type 결정 (manifest 기반)
            # 참고: 여기서는 기본값 mcp 사용, 실제 타입은 앱에서 결정
            connector_type = "mcp"  # 기본값

            try:
                connection.execute(
                    text("""
                    INSERT INTO user_connectors (
                        connector_instance_id,
                        user_id,
                        connector_id,
                        connector_type,
                        display_name,
                        status,
                        encrypted_credentials,
                        created_at,
                        updated_at
                    ) VALUES (
                        gen_random_uuid(),
                        :user_id,
                        :connector_id,
                        :connector_type,
                        :display_name,
                        'connected',
                        :encrypted_credentials,
                        COALESCE(:created_at::timestamptz, NOW()),
                        NOW()
                    )
                    ON CONFLICT (user_id, connector_id) DO NOTHING
                """),
                    {
                        "user_id": user_id,
                        "connector_id": connector_id,
                        "connector_type": connector_type,
                        "display_name": display_name,
                        "encrypted_credentials": encrypted_credentials,
                        "created_at": created_at,
                    },
                )
                migrated_count += 1
            except Exception as e:
                logger.warning(f"Failed to migrate token for {connector_id}: {e}")
                continue

    logger.info(f"Migrated {migrated_count} OAuth tokens to user_connectors table")


def downgrade() -> None:
    """
    user_connectors 테이블 삭제
    (기존 custom_settings.oauth_tokens는 유지되어 있으므로 롤백 안전)
    """
    op.drop_index("idx_user_connectors_expires_at", "user_connectors")
    op.drop_index("idx_user_connectors_status", "user_connectors")
    op.drop_index("idx_user_connectors_user_id", "user_connectors")
    op.drop_constraint("uq_user_connectors", "user_connectors", type_="unique")
    op.drop_table("user_connectors")
