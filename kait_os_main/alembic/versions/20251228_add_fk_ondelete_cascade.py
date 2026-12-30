"""add ondelete CASCADE to FK constraints

Revision ID: 20251228_fk_cascade
Revises: f7e8d9c0b1a2
Create Date: 2025-12-28

Purpose:
- NeuralImprint, UserExecutorConfig, UserAPIKey, WorldSession 테이블의
  FK 제약 조건에 ondelete='CASCADE' 정책을 추가합니다.
- 부모 레코드(users, processor_units) 삭제 시 자식 레코드가 함께 삭제되도록 합니다.
- 기존에 ondelete 정책이 없던 FK들이 기본값(RESTRICT)으로 동작하여
  부모 삭제가 불가능했던 문제를 해결합니다.

Affected Tables:
1. neural_imprints.user_id -> users.user_id (CASCADE)
2. neural_imprints.processor_id -> processor_units.processor_id (CASCADE)
3. user_executor_configs.user_id -> users.user_id (CASCADE)
4. user_api_keys.user_id -> users.user_id (CASCADE)
5. world_sessions.owner_id -> users.user_id (CASCADE)

Note:
- 이 마이그레이션은 기존 데이터에 영향을 주지 않습니다.
- FK 제약 조건을 DROP 후 새로 CREATE 합니다.
- PostgreSQL 전용입니다 (SQLite는 FK CASCADE가 다르게 동작).
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "20251228_fk_cascade"
down_revision = "f7e8d9c0b1a2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ondelete CASCADE to FK constraints"""

    # 1. neural_imprints.user_id -> users.user_id
    op.drop_constraint("neural_imprints_user_id_fkey", "neural_imprints", type_="foreignkey")
    op.create_foreign_key(
        "neural_imprints_user_id_fkey", "neural_imprints", "users", ["user_id"], ["user_id"], ondelete="CASCADE"
    )

    # 2. neural_imprints.processor_id -> processor_units.processor_id
    op.drop_constraint("neural_imprints_processor_id_fkey", "neural_imprints", type_="foreignkey")
    op.create_foreign_key(
        "neural_imprints_processor_id_fkey",
        "neural_imprints",
        "processor_units",
        ["processor_id"],
        ["processor_id"],
        ondelete="CASCADE",
    )

    # 3. user_executor_configs.user_id -> users.user_id
    op.drop_constraint("user_executor_configs_user_id_fkey", "user_executor_configs", type_="foreignkey")
    op.create_foreign_key(
        "user_executor_configs_user_id_fkey",
        "user_executor_configs",
        "users",
        ["user_id"],
        ["user_id"],
        ondelete="CASCADE",
    )

    # 4. user_api_keys.user_id -> users.user_id
    op.drop_constraint("user_api_keys_user_id_fkey", "user_api_keys", type_="foreignkey")
    op.create_foreign_key(
        "user_api_keys_user_id_fkey", "user_api_keys", "users", ["user_id"], ["user_id"], ondelete="CASCADE"
    )

    # 5. world_sessions.owner_id -> users.user_id
    op.drop_constraint("world_sessions_owner_id_fkey", "world_sessions", type_="foreignkey")
    op.create_foreign_key(
        "world_sessions_owner_id_fkey", "world_sessions", "users", ["owner_id"], ["user_id"], ondelete="CASCADE"
    )


def downgrade() -> None:
    """Remove ondelete CASCADE (revert to RESTRICT/NO ACTION)"""

    # 5. world_sessions.owner_id
    op.drop_constraint("world_sessions_owner_id_fkey", "world_sessions", type_="foreignkey")
    op.create_foreign_key(
        "world_sessions_owner_id_fkey",
        "world_sessions",
        "users",
        ["owner_id"],
        ["user_id"],
        # No ondelete = default RESTRICT
    )

    # 4. user_api_keys.user_id
    op.drop_constraint("user_api_keys_user_id_fkey", "user_api_keys", type_="foreignkey")
    op.create_foreign_key("user_api_keys_user_id_fkey", "user_api_keys", "users", ["user_id"], ["user_id"])

    # 3. user_executor_configs.user_id
    op.drop_constraint("user_executor_configs_user_id_fkey", "user_executor_configs", type_="foreignkey")
    op.create_foreign_key(
        "user_executor_configs_user_id_fkey", "user_executor_configs", "users", ["user_id"], ["user_id"]
    )

    # 2. neural_imprints.processor_id
    op.drop_constraint("neural_imprints_processor_id_fkey", "neural_imprints", type_="foreignkey")
    op.create_foreign_key(
        "neural_imprints_processor_id_fkey", "neural_imprints", "processor_units", ["processor_id"], ["processor_id"]
    )

    # 1. neural_imprints.user_id
    op.drop_constraint("neural_imprints_user_id_fkey", "neural_imprints", type_="foreignkey")
    op.create_foreign_key("neural_imprints_user_id_fkey", "neural_imprints", "users", ["user_id"], ["user_id"])
