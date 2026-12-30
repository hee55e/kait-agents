"""add ordered AI instance profile image galleries

Revision ID: 20260812_add_ai_profile_image_urls
Revises: 20260810_add_generate_terminal_notifications
Create Date: 2026-08-12
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20260812_add_ai_profile_image_urls"
down_revision = "20260810_add_generate_terminal_notifications"
branch_labels = None
depends_on = None


def _gallery_type(connection):
    if connection.dialect.name == "postgresql":
        return postgresql.ARRAY(sa.Text())
    return sa.JSON()


def _server_default(connection):
    if connection.dialect.name == "postgresql":
        return sa.text("'{}'::text[]")
    return sa.text("'[]'")


def _ai_instance_id_type(connection):
    if connection.dialect.name == "postgresql":
        return postgresql.UUID(as_uuid=True)
    return sa.String()


def upgrade() -> None:
    connection = op.get_bind()
    gallery_type = _gallery_type(connection)

    with op.batch_alter_table("ai_instances") as batch_op:
        batch_op.add_column(
            sa.Column(
                "profile_image_urls",
                gallery_type,
                nullable=False,
                server_default=_server_default(connection),
            )
        )

    ai_instances = sa.table(
        "ai_instances",
        sa.column("ai_instance_id", _ai_instance_id_type(connection)),
        sa.column("profile_image_url", sa.Text()),
        sa.column("profile_image_urls", gallery_type),
    )
    rows = connection.execute(
        sa.select(ai_instances.c.ai_instance_id, ai_instances.c.profile_image_url)
    ).all()
    for ai_instance_id, profile_image_url in rows:
        primary = str(profile_image_url).strip() if profile_image_url is not None else ""
        connection.execute(
            ai_instances.update()
            .where(ai_instances.c.ai_instance_id == ai_instance_id)
            .values(profile_image_urls=[primary] if primary else [])
        )


def downgrade() -> None:
    with op.batch_alter_table("ai_instances") as batch_op:
        batch_op.drop_column("profile_image_urls")
