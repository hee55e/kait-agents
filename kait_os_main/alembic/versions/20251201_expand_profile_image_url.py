"""expand profile_image_url from VARCHAR(500) to TEXT for base64 support

Revision ID: 20251201_expand_profile_image
Revises: 20251128_json_to_jsonb
Create Date: 2025-12-01 00:00:00.000000

변경 이유:
- profile_image_url에 base64 인코딩된 이미지를 저장하기 위해 VARCHAR(500) 제한 제거
- 2MB 이미지의 base64 인코딩은 약 2.7MB 문자열이 됨
- TEXT 타입은 무제한 문자열 저장 가능

Changed columns:
- users.profile_image_url: VARCHAR(500) → TEXT
- ai_instances.profile_image_url: VARCHAR(500) → TEXT
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20251201_expand_profile_image"
down_revision = "20251128_json_to_jsonb"
branch_labels = None
depends_on = None


def upgrade():
    """
    users, ai_instances 테이블의 profile_image_url 컬럼을 TEXT로 변경
    기존 데이터는 자동으로 유지됨
    """
    # users 테이블
    op.alter_column("users", "profile_image_url", type_=sa.Text(), existing_type=sa.String(500), existing_nullable=True)

    # ai_instances 테이블
    op.alter_column(
        "ai_instances", "profile_image_url", type_=sa.Text(), existing_type=sa.String(500), existing_nullable=True
    )


def downgrade():
    """
    TEXT를 다시 VARCHAR(500)으로 되돌림
    주의: 500자 초과 데이터는 잘림 (데이터 손실 가능)
    """
    # users 테이블
    op.alter_column("users", "profile_image_url", type_=sa.String(500), existing_type=sa.Text(), existing_nullable=True)

    # ai_instances 테이블
    op.alter_column(
        "ai_instances", "profile_image_url", type_=sa.String(500), existing_type=sa.Text(), existing_nullable=True
    )
