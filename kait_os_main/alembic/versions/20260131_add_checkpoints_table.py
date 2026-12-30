"""add checkpoints table for unified snapshot/resume

Revision ID: 20260131_checkpoints
Revises: 20251204_memory_fields
Create Date: 2026-01-31
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20260131_checkpoints"
down_revision = "20260131_recursion_checkpoints"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "checkpoints",
        sa.Column("checkpoint_id", sa.String(length=64), primary_key=True),
        sa.Column("namespace", sa.String(length=32), nullable=False, index=True),
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chat_sessions.session_id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column(
            "ai_instance_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("ai_instances.ai_instance_id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.user_id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("metadata", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    op.create_index(
        "ix_checkpoints_namespace_session_created",
        "checkpoints",
        ["namespace", "session_id", "created_at"],
        postgresql_using="btree",
    )
    op.create_index(
        "ix_checkpoints_namespace_user_created",
        "checkpoints",
        ["namespace", "user_id", "created_at"],
        postgresql_using="btree",
    )

    # Optional: migrate existing recursion checkpoints
    conn = op.get_bind()
    try:
        conn.execute(
            sa.text(
                """
                INSERT INTO checkpoints (
                    checkpoint_id,
                    namespace,
                    session_id,
                    ai_instance_id,
                    user_id,
                    payload,
                    metadata,
                    created_at
                )
                SELECT
                    checkpoint_id::text,
                    'recursion',
                    session_id,
                    ai_instance_id,
                    user_id,
                    payload,
                    NULL,
                    created_at
                FROM recursion_checkpoints
                """
            )
        )
    except Exception:
        # Non-fatal: recursion_checkpoints may not exist or may be empty in some envs
        pass


def downgrade():
    op.drop_index("ix_checkpoints_namespace_user_created", table_name="checkpoints")
    op.drop_index("ix_checkpoints_namespace_session_created", table_name="checkpoints")
    op.drop_table("checkpoints")
