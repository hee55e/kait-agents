"""Skill revision grants, lifecycle ledger, and user_skills.body_sha256

One migration on purpose: the grant table, the trash/use ledger, and the
``user_skills.body_sha256`` backfill all belong to the same Skill-revision
identity change.  Splitting them would create a second Alembic branch head.

``body_sha256`` is nullable and additive.  Existing rows are backfilled from
``body`` with the dialect's own hash so the digest is computed once, in the
database, rather than by rewriting bodies in Python:

* PostgreSQL: ``encode(sha256(convert_to(body, 'UTF8')), 'hex')``.
* SQLite: row-wise ``hashlib.sha256`` in bounded batches.
* Anything else: the column is added and left NULL.  NULL means "not yet
  digested", never "empty body", so no consumer may treat it as a match.

The backfill only fills NULLs and never rewrites ``body``, so it is idempotent,
re-runnable, and safe on a live table.  No row is deleted and no other column is
touched.  The ORM model and write-path events for this column are owned by the
parent; this migration only establishes the column and the initial digest.

Revision ID: 20261216_skill_lifecycle
Revises: 20261213_session_prompt_pins
Create Date: 2026-12-16
"""

from __future__ import annotations

import hashlib

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261216_skill_lifecycle"
down_revision = "20261213_session_prompt_pins"
branch_labels = None
depends_on = None

_BACKFILL_BATCH = 500


def _uuid_column() -> sa.types.TypeEngine:
    """Native UUID on PostgreSQL, CHAR(36) elsewhere (SQLite test databases)."""
    return sa.CHAR(36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")


def upgrade() -> None:
    uid = _uuid_column()

    # --- explicit account consent for one reviewed artifact -----------------
    op.create_table(
        "skill_revision_grants",
        sa.Column("user_id", uid, nullable=False),
        sa.Column("revision", sa.String(length=64), nullable=False),
        sa.Column("source_id", sa.String(length=64), nullable=False),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("user_id", "revision", "source_id", name="pk_skill_revision_grants"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.user_id"],
            ondelete="CASCADE",
            name="fk_skill_revision_grants_owner",
        ),
    )

    # --- revision block/tombstone record ------------------------------------
    op.create_table(
        "skill_revision_trash",
        sa.Column("user_id", uid, nullable=False),
        sa.Column("revision", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="trashed"),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("use_id", uid, nullable=True),
        sa.Column("skill_id", uid, nullable=True),
        sa.Column("source_updated_at", sa.String(length=64), nullable=True),
        sa.Column("trashed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("restored_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("purge_skipped_reason", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("user_id", "revision", name="pk_skill_revision_trash"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.user_id"],
            ondelete="CASCADE",
            name="fk_skill_revision_trash_owner",
        ),
        sa.CheckConstraint(
            "state IN ('trashed','restored','expired')",
            name="ck_skill_revision_trash_state",
        ),
    )
    op.create_index(
        "idx_skill_revision_trash_owner_state_expiry",
        "skill_revision_trash",
        ["user_id", "state", "expires_at"],
        unique=False,
    )

    # --- post-hoc use evidence ----------------------------------------------
    op.create_table(
        "skill_use_ledger",
        sa.Column("use_id", uid, nullable=False),
        sa.Column("user_id", uid, nullable=False),
        sa.Column("use_key", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("revision", sa.String(length=64), nullable=False),
        sa.Column("processor_id", uid, nullable=True),
        sa.Column("session_id", uid, nullable=True),
        sa.Column("skill_id", uid, nullable=True),
        sa.Column("source_updated_at", sa.String(length=64), nullable=True),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("verdict", sa.String(length=16), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("before_text", sa.Text(), nullable=True),
        sa.Column("after_text", sa.Text(), nullable=True),
        sa.Column("reference", sa.Text(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("evidence_truncated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.PrimaryKeyConstraint("use_id", name="pk_skill_use_ledger"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.user_id"],
            ondelete="CASCADE",
            name="fk_skill_use_ledger_owner",
        ),
        sa.UniqueConstraint("user_id", "use_key", name="uq_skill_use_ledger_owner_key"),
        sa.CheckConstraint(
            "verdict IS NULL OR verdict IN ('keep','reject')",
            name="ck_skill_use_ledger_verdict",
        ),
    )
    op.create_index(
        "idx_skill_use_ledger_owner_used",
        "skill_use_ledger",
        ["user_id", "used_at"],
        unique=False,
    )
    op.create_index(
        "idx_skill_use_ledger_owner_name_used",
        "skill_use_ledger",
        ["user_id", "name", "used_at"],
        unique=False,
    )

    # --- additive body digest ------------------------------------------------
    op.add_column("user_skills", sa.Column("body_sha256", sa.String(length=64), nullable=True))
    _backfill_body_sha256()


def _backfill_body_sha256() -> None:
    """Fill NULL ``body_sha256`` from ``body``.  Never rewrites ``body``."""
    bind = op.get_bind()
    dialect = bind.dialect.name

    if dialect == "postgresql":
        # Check support before UPDATE: PostgreSQL errors abort the transaction.
        if bind.scalar(sa.text("SELECT to_regprocedure('sha256(bytea)') IS NOT NULL")):
            bind.execute(sa.text(
                "UPDATE user_skills SET body_sha256 = encode(sha256(convert_to(body, 'UTF8')), 'hex') "
                "WHERE body_sha256 IS NULL"
            ))
            return

    if dialect not in {"postgresql", "sqlite"}:
        # Unknown dialect: keep NULL rather than guess an encoding.
        return

    while True:
        rows = bind.execute(
            sa.text(
                "SELECT skill_id, body FROM user_skills "
                "WHERE body_sha256 IS NULL LIMIT :limit"
            ),
            {"limit": _BACKFILL_BATCH},
        ).fetchall()
        if not rows:
            return
        for skill_id, body in rows:
            digest = hashlib.sha256((body or "").encode("utf-8")).hexdigest()
            bind.execute(
                sa.text("UPDATE user_skills SET body_sha256 = :digest WHERE skill_id = :skill_id"),
                {"digest": digest, "skill_id": skill_id},
            )


def downgrade() -> None:
    op.drop_column("user_skills", "body_sha256")
    op.drop_index("idx_skill_use_ledger_owner_name_used", table_name="skill_use_ledger")
    op.drop_index("idx_skill_use_ledger_owner_used", table_name="skill_use_ledger")
    op.drop_table("skill_use_ledger")
    op.drop_index("idx_skill_revision_trash_owner_state_expiry", table_name="skill_revision_trash")
    op.drop_table("skill_revision_trash")
    op.drop_table("skill_revision_grants")
