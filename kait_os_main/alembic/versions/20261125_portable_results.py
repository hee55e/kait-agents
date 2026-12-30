"""Support private binary snapshots, multiple results, and pre-terminal staging."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "20261125_portable_results"
down_revision = "20261125_conversation_results"
branch_labels = None
depends_on = None


def upgrade():
    uid = sa.CHAR(36).with_variant(UUID(as_uuid=True), "postgresql")
    # Create a replacement under a new name; PostgreSQL keeps the former PK index
    # name on rename, so do not reuse it until the former table is dropped.
    op.create_table(
        "conversation_results_next",
        sa.Column("result_id", uid, primary_key=True),
        sa.Column("message_id", uid, sa.ForeignKey("chat_messages.message_id", ondelete="CASCADE")),
        sa.Column("execution_id", uid, sa.ForeignKey("execution_states.execution_id", ondelete="CASCADE")),
        sa.Column("staged_until", sa.DateTime(timezone=True)),
        sa.Column("filename", sa.String(160), nullable=False),
        sa.Column("media_type", sa.String(64), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("byte_count", sa.Integer(), nullable=False),
        sa.Column("payload", sa.LargeBinary(), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.CheckConstraint("byte_count > 0 AND byte_count <= 8388608", name="ck_conversation_results_payload_size"),
        sa.CheckConstraint(
            "(kind = 'automatic' AND message_id IS NULL AND execution_id IS NOT NULL AND staged_until IS NOT NULL) OR "
            "(kind IN ('automatic', 'manual') AND message_id IS NOT NULL AND execution_id IS NULL AND staged_until IS NULL)",
            name="ck_conversation_results_ownership",
        ),
    )
    dialect = op.get_context().dialect.name
    binary_expr = "convert_to(text, 'UTF8')" if dialect == "postgresql" else "CAST(text AS BLOB)"
    op.execute(sa.text(
        "INSERT INTO conversation_results_next (result_id, message_id, filename, media_type, "
        "content_sha256, byte_count, payload, kind) SELECT result_id, message_id, filename, media_type, "
        f"content_sha256, byte_count, {binary_expr}, 'manual' FROM conversation_results"
    ))
    op.drop_table("conversation_results")
    op.rename_table("conversation_results_next", "conversation_results")
    for key, field in (("message", "message_id"), ("execution", "execution_id"), ("expiry", "staged_until")):
        op.create_index(f"ix_conversation_results_{key}", "conversation_results", [field])


def downgrade():
    # Binaries and multiple results cannot be represented by the prior schema.
    if op.get_bind().execute(sa.text("SELECT 1 FROM conversation_results WHERE kind = 'automatic' LIMIT 1")).first():
        raise RuntimeError("Portable results exist; use an approved backup/forward fix, not a lossy downgrade.")
    uid = sa.CHAR(36).with_variant(UUID(as_uuid=True), "postgresql")
    op.create_table(
        "conversation_results_legacy",
        sa.Column("message_id", uid, sa.ForeignKey("chat_messages.message_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("result_id", uid, nullable=False, unique=True),
        sa.Column("filename", sa.String(160), nullable=False),
        sa.Column("media_type", sa.String(64), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("byte_count", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.CheckConstraint("byte_count > 0 AND byte_count <= 65536", name="ck_conversation_result_byte_count"),
    )
    text_expr = "convert_from(payload, 'UTF8')" if op.get_context().dialect.name == "postgresql" else "CAST(payload AS TEXT)"
    op.execute(sa.text(
        "INSERT INTO conversation_results_legacy (message_id, result_id, filename, media_type, content_sha256, byte_count, text) "
        f"SELECT message_id, result_id, filename, media_type, content_sha256, byte_count, {text_expr} FROM conversation_results"
    ))
    op.drop_table("conversation_results")
    op.rename_table("conversation_results_legacy", "conversation_results")
