"""add atomic cost evidence imports and allocation scopes

Revision ID: 20260731_add_cost_import_batch
Revises: 20260731_add_cost_control_ledger
Create Date: 2026-07-31
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20260731_add_cost_import_batch"
down_revision = "20260731_add_cost_control_ledger"
branch_labels = None
depends_on = None

_UUID = sa.String(length=36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")


def upgrade() -> None:
    op.create_table(
        "cost_evidence_import_batches",
        sa.Column("import_batch_id", _UUID, primary_key=True),
        sa.Column("user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("import_key", sa.String(length=255), nullable=False),
        sa.Column("import_kind", sa.String(length=30), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("source_name", sa.String(length=120), nullable=False),
        sa.Column("source_ref", sa.Text(), nullable=False),
        sa.Column("source_file_name", sa.String(length=255)),
        sa.Column("source_sha256", sa.String(length=64), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("created_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reused_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("imported_by_user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("period_end > period_start", name="ck_cost_evidence_import_period"),
        sa.CheckConstraint(
            "import_kind IN ('provider_billing', 'operating_cost')",
            name="ck_cost_evidence_import_kind",
        ),
        sa.CheckConstraint("row_count > 0", name="ck_cost_evidence_import_row_count"),
        sa.CheckConstraint(
            "created_count >= 0 AND updated_count >= 0 AND reused_count >= 0",
            name="ck_cost_evidence_import_counts_nonnegative",
        ),
        sa.CheckConstraint(
            "created_count + updated_count + reused_count = row_count",
            name="ck_cost_evidence_import_counts_total",
        ),
        sa.UniqueConstraint("user_id", "import_key", name="uq_cost_evidence_import_user_key"),
    )
    op.create_index(
        "ix_cost_evidence_import_batches_user_id",
        "cost_evidence_import_batches",
        ["user_id"],
    )
    op.create_index(
        "ix_cost_evidence_import_user_period",
        "cost_evidence_import_batches",
        ["user_id", "period_start", "period_end"],
    )

    with op.batch_alter_table("provider_billing_statements") as batch_op:
        batch_op.add_column(sa.Column("import_batch_id", _UUID, nullable=True))
        batch_op.create_foreign_key(
            "fk_provider_billing_import_batch",
            "cost_evidence_import_batches",
            ["import_batch_id"],
            ["import_batch_id"],
            ondelete="SET NULL",
        )
        batch_op.create_index(
            "ix_provider_billing_statements_import_batch_id",
            ["import_batch_id"],
        )

    with op.batch_alter_table("operating_cost_entries") as batch_op:
        batch_op.add_column(sa.Column("import_batch_id", _UUID, nullable=True))
        batch_op.add_column(sa.Column("allocation_scope_type", sa.String(length=30), nullable=True))
        batch_op.add_column(sa.Column("allocation_scope_key", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("allocation_scope_label", sa.String(length=255), nullable=True))
        batch_op.create_foreign_key(
            "fk_operating_cost_import_batch",
            "cost_evidence_import_batches",
            ["import_batch_id"],
            ["import_batch_id"],
            ondelete="SET NULL",
        )
        batch_op.create_check_constraint(
            "ck_operating_cost_allocation_scope_type",
            "allocation_scope_type IS NULL OR allocation_scope_type IN "
            "('user', 'institution', 'course', 'project', 'student', 'task', 'session')",
        )
        batch_op.create_check_constraint(
            "ck_operating_cost_allocation_scope_pair",
            "(allocation_scope_type IS NULL AND allocation_scope_key IS NULL) OR "
            "(allocation_scope_type IS NOT NULL AND allocation_scope_key IS NOT NULL)",
        )
        batch_op.create_index(
            "ix_operating_cost_entries_import_batch_id",
            ["import_batch_id"],
        )
        batch_op.create_index(
            "ix_operating_cost_user_allocation",
            ["user_id", "allocation_scope_type", "allocation_scope_key", "period_start"],
        )


def downgrade() -> None:
    with op.batch_alter_table("operating_cost_entries") as batch_op:
        batch_op.drop_index("ix_operating_cost_user_allocation")
        batch_op.drop_index("ix_operating_cost_entries_import_batch_id")
        batch_op.drop_constraint("ck_operating_cost_allocation_scope_pair", type_="check")
        batch_op.drop_constraint("ck_operating_cost_allocation_scope_type", type_="check")
        batch_op.drop_constraint("fk_operating_cost_import_batch", type_="foreignkey")
        batch_op.drop_column("allocation_scope_label")
        batch_op.drop_column("allocation_scope_key")
        batch_op.drop_column("allocation_scope_type")
        batch_op.drop_column("import_batch_id")

    with op.batch_alter_table("provider_billing_statements") as batch_op:
        batch_op.drop_index("ix_provider_billing_statements_import_batch_id")
        batch_op.drop_constraint("fk_provider_billing_import_batch", type_="foreignkey")
        batch_op.drop_column("import_batch_id")

    op.drop_index("ix_cost_evidence_import_user_period", table_name="cost_evidence_import_batches")
    op.drop_index("ix_cost_evidence_import_batches_user_id", table_name="cost_evidence_import_batches")
    op.drop_table("cost_evidence_import_batches")
