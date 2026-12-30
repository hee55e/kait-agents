"""add embed control columns to neural_imprints

Revision ID: f7e8d9c0b1a2
Revises: 98ee544aaa39
Create Date: 2025-12-19 20:00:00.000000

임베딩 활성화 제어 기능 추가:
- embed_enabled: 이 노드를 임베딩할지 여부
- embed_inherited: 부모 설정을 상속받았는지 (False면 명시적 오버라이드)
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "f7e8d9c0b1a2"
down_revision = "98ee544aaa39"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # embed_enabled: 임베딩 활성화 여부 (기본값 True)
    op.add_column(
        "neural_imprints", sa.Column("embed_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False)
    )

    # embed_inherited: 부모 설정 상속 여부 (기본값 True)
    op.add_column(
        "neural_imprints", sa.Column("embed_inherited", sa.Boolean(), server_default=sa.text("true"), nullable=False)
    )


def downgrade() -> None:
    op.drop_column("neural_imprints", "embed_inherited")
    op.drop_column("neural_imprints", "embed_enabled")
