"""Give the RAG scopes a settings owner.

The three RAG scopes (corpus/session/repo) had no place to store a decision:
their write/search switches were environment variables and the embedding
identity was one process-wide value. That is why the settings surface could only
report them, and why per-scope model mapping was impossible rather than merely
unimplemented.

``rag_scope_settings`` is keyed by ``(scope, scope_key)`` where ``scope_key`` is
``process``, ``ai:<uuid>`` or ``user:<uuid>`` — the three axes the scopes already
use. An absent row means "inherit the global default", so creating this table
changes no behaviour and no collection name. That matters: the live corpus
collection ``kait_corpus_431bd6ce`` is derived from the global embedding identity,
and a different fingerprint would orphan 69,958 vectors behind a new name.

``write_enabled``/``search_enabled`` are nullable so ``NULL`` (inherit) stays
distinguishable from ``False`` (deliberately off).

``downgrade`` drops the table. It is lossless in the sense that the previous
state had no rows to lose: before this migration the settings existed only as
environment variables, which this table never writes.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261208_rag_scope_settings"
down_revision = "20261203_login_accounts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "rag_scope_settings",
        sa.Column("setting_id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "owner_user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.user_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("scope_key", sa.String(length=120), nullable=False),
        sa.Column("write_enabled", sa.Boolean(), nullable=True),
        sa.Column("search_enabled", sa.Boolean(), nullable=True),
        sa.Column("embedding_provider", sa.String(length=64), nullable=True),
        sa.Column("embedding_model", sa.String(length=200), nullable=True),
        sa.Column("embedding_dimension", sa.Integer(), nullable=True),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("scope", "scope_key", name="uq_rag_scope_settings_scope_key"),
    )
    op.create_index(
        "ix_rag_scope_settings_owner_user_id",
        "rag_scope_settings",
        ["owner_user_id"],
    )
    op.create_index("ix_rag_scope_settings_scope", "rag_scope_settings", ["scope"])


def downgrade():
    op.drop_index("ix_rag_scope_settings_scope", table_name="rag_scope_settings")
    op.drop_index("ix_rag_scope_settings_owner_user_id", table_name="rag_scope_settings")
    op.drop_table("rag_scope_settings")
