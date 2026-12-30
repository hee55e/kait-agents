"""add Skill creator and editor attribution

Revision ID: 20260822_add_skill_authorship
Revises: 20260821_add_ai_instance_is_active
Create Date: 2026-08-22
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260822_add_skill_authorship"
down_revision = "20260821_add_ai_instance_is_active"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "user_skills",
        sa.Column("creation_origin", sa.String(length=64), nullable=False, server_default="legacy_unknown"),
    )
    op.add_column(
        "user_skills",
        sa.Column("creator_actor_kind", sa.String(length=32), nullable=False, server_default="unknown"),
    )
    op.add_column(
        "user_skills",
        sa.Column("creator_ai_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column("user_skills", sa.Column("creator_display_name", sa.String(length=255), nullable=True))
    op.add_column("user_skills", sa.Column("last_modified_actor_kind", sa.String(length=32), nullable=True))
    op.add_column(
        "user_skills",
        sa.Column("last_modified_ai_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column("user_skills", sa.Column("last_modified_display_name", sa.String(length=255), nullable=True))
    op.add_column(
        "user_skills",
        sa.Column("authorship_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_foreign_key(
        "fk_user_skills_creator_ai_id_ai_instances",
        "user_skills",
        "ai_instances",
        ["creator_ai_id"],
        ["ai_instance_id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_user_skills_last_modified_ai_id_ai_instances",
        "user_skills",
        "ai_instances",
        ["last_modified_ai_id"],
        ["ai_instance_id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "idx_user_skills_creator_ai_id",
        "user_skills",
        ["user_id", "creator_ai_id", "is_active"],
        unique=False,
    )
    op.create_index(
        "idx_user_skills_creation_origin",
        "user_skills",
        ["user_id", "creation_origin", "is_active"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_user_skills_creation_origin", table_name="user_skills")
    op.drop_index("idx_user_skills_creator_ai_id", table_name="user_skills")
    op.drop_constraint("fk_user_skills_last_modified_ai_id_ai_instances", "user_skills", type_="foreignkey")
    op.drop_constraint("fk_user_skills_creator_ai_id_ai_instances", "user_skills", type_="foreignkey")
    op.drop_column("user_skills", "authorship_verified")
    op.drop_column("user_skills", "last_modified_display_name")
    op.drop_column("user_skills", "last_modified_ai_id")
    op.drop_column("user_skills", "last_modified_actor_kind")
    op.drop_column("user_skills", "creator_display_name")
    op.drop_column("user_skills", "creator_ai_id")
    op.drop_column("user_skills", "creator_actor_kind")
    op.drop_column("user_skills", "creation_origin")
