"""Add independent private-by-default AI Portfolio (four new tables only).
Revision ID: 20261102_ai_portfolio
Revises: 20261028_feedback_inbox

No data backfill, grants, profile rewrite, publication, or remote calls.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261102_ai_portfolio"
down_revision = "20261028_feedback_inbox"
branch_labels = None
depends_on = None
U = sa.CHAR(36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")
J = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade():
    op.create_table(
        "ai_portfolio_collections",
        sa.Column(
            "ai_instance_id", U, sa.ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("user_id", U, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("featured_work_id", U, nullable=True),
        sa.CheckConstraint("version >= 1", name="ck_portfolio_version"),
    )
    op.create_table(
        "ai_portfolio_works",
        sa.Column("id", U, primary_key=True),
        sa.Column(
            "ai_instance_id", U, sa.ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("user_id", U, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("category", sa.String(80), nullable=False),
        sa.Column("content", J, nullable=False),
        sa.Column("visibility", sa.String(16), nullable=False),
        sa.Column("archived", sa.Boolean(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("order", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(120), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("ai_instance_id", "idempotency_key", name="uq_portfolio_create_key"),
        sa.CheckConstraint("revision >= 1", name="ck_portfolio_revision"),
        sa.CheckConstraint("visibility IN ('private','published')", name="ck_portfolio_visibility"),
    )
    op.create_index("ix_portfolio_ai_order", "ai_portfolio_works", ["ai_instance_id", "order"])
    op.create_table(
        "ai_portfolio_revisions",
        sa.Column("work_id", U, sa.ForeignKey("ai_portfolio_works.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("snapshot", J, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "ai_portfolio_assets",
        sa.Column("id", U, primary_key=True),
        sa.Column(
            "ai_instance_id", U, sa.ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("user_id", U, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("filename", sa.String(160), nullable=False),
        sa.Column("mime_type", sa.String(80), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("body", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("byte_size > 0 AND byte_size <= 8388608", name="ck_portfolio_asset_size"),
    )
    op.create_index("ix_ai_portfolio_assets_ai_instance_id", "ai_portfolio_assets", ["ai_instance_id"])
    if op.get_bind().dialect.name == "sqlite":
        op.execute(
            "CREATE TRIGGER ai_portfolio_revision_immutable BEFORE UPDATE ON ai_portfolio_revisions BEGIN SELECT RAISE(ABORT, 'Portfolio revisions are immutable'); END"
        )
    elif op.get_bind().dialect.name == "postgresql":
        op.execute(
            "CREATE OR REPLACE FUNCTION ai_portfolio_revision_immutable_fn() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'Portfolio revisions are immutable'; END $$"
        )
        op.execute(
            "CREATE TRIGGER ai_portfolio_revision_immutable BEFORE UPDATE ON ai_portfolio_revisions FOR EACH ROW EXECUTE FUNCTION ai_portfolio_revision_immutable_fn()"
        )


def downgrade():
    # Deliberate destructive rollback is never run by Portfolio activation tooling.
    op.drop_table("ai_portfolio_assets")
    op.drop_table("ai_portfolio_revisions")
    op.drop_table("ai_portfolio_works")
    op.drop_table("ai_portfolio_collections")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION IF EXISTS ai_portfolio_revision_immutable_fn()")
