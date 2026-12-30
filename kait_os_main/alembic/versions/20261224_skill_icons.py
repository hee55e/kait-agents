"""add skill_icons table for account-scoped Skill presentation icons

One row per ``(user_id, name)``. The icon is presentation metadata only: it is
never part of the runtime Skill manifest, the request-snapshot fingerprint, or
any admission/binding/invocation decision. Keying by Skill name lets the
account put an icon on any visible Skill, including file-backed packages that
have no ``user_skills`` row.

Revision ID: 20261224_skill_icons
Revises: 20261223_skill_ratings
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261224_skill_icons"
down_revision = "20261223_skill_ratings"
branch_labels = None
depends_on = None


def _uuid_column() -> sa.types.TypeEngine:
    """Native UUID on PostgreSQL, CHAR(36) elsewhere (SQLite test databases)."""
    return sa.CHAR(36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")


def upgrade() -> None:
    uid = _uuid_column()

    op.create_table(
        "skill_icons",
        sa.Column("user_id", uid, nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("icon_url", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("user_id", "name", name="pk_skill_icons"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.user_id"],
            ondelete="CASCADE",
            name="fk_skill_icons_user_id_users",
        ),
    )


def downgrade() -> None:
    op.drop_table("skill_icons")
