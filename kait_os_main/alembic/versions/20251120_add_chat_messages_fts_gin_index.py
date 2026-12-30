"""Add GIN index for FTS on chat_messages content

Revision ID: 20251120_fts_gin
Revises: (자동으로 head에서 연결)
Create Date: 2025-11-20

PostgreSQL Full-Text Search를 위한 GIN 인덱스 추가.
chat_messages.content (JSONB)를 텍스트로 변환하여 인덱싱합니다.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "20251120_fts_gin"
down_revision = "7b2f49396f90"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """
    chat_messages 테이블에 FTS용 GIN 인덱스 추가.

    content가 UCF(JSONB List) 형식이므로, jsonb_path_query_array를 사용하여
    text 타입의 요소만 추출한 후 tsvector를 생성합니다.

    UCF 구조: [{"type": "text", "text": "..."}, {"type": "image", ...}]
    """
    # 1. 먼저 텍스트 추출 함수 생성 (재사용성 및 인덱스 성능)
    op.execute("""
        CREATE OR REPLACE FUNCTION extract_text_from_ucf(content JSONB)
        RETURNS TEXT AS $$
        DECLARE
            result TEXT := '';
            elem JSONB;
        BEGIN
            -- content가 배열인 경우
            IF jsonb_typeof(content) = 'array' THEN
                FOR elem IN SELECT * FROM jsonb_array_elements(content)
                LOOP
                    IF elem->>'type' = 'text' THEN
                        result := result || ' ' || COALESCE(elem->>'text', '');
                    END IF;
                END LOOP;
            -- content가 객체인 경우 (fallback)
            ELSIF jsonb_typeof(content) = 'object' THEN
                result := COALESCE(content->>'text', content::text);
            ELSE
                result := content::text;
            END IF;

            -- 1MB 제한 방지: 최대 500KB로 자르기
            RETURN LEFT(result, 500000);
        END;
        $$ LANGUAGE plpgsql IMMUTABLE;
    """)

    # 2. GIN 인덱스 생성 (추출된 텍스트에 대해)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_chat_messages_content_fts
        ON chat_messages
        USING GIN (to_tsvector('english', extract_text_from_ucf(content)))
    """)

    # 추가 인덱스: user_id + timestamp 복합 인덱스 (검색 성능 향상)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_chat_messages_user_timestamp
        ON chat_messages (user_id, timestamp DESC)
    """)


def downgrade() -> None:
    """인덱스 및 함수 제거"""
    op.execute("DROP INDEX IF EXISTS idx_chat_messages_content_fts")
    op.execute("DROP INDEX IF EXISTS idx_chat_messages_user_timestamp")
    op.execute("DROP FUNCTION IF EXISTS extract_text_from_ucf(JSONB)")
