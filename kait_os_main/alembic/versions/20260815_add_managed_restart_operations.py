"""add durable managed restart operation admission fence

Revision ID: 20260815_add_managed_restart_operations
Revises: 20260814_add_recursion_hitl_parked_disposition
Create Date: 2026-08-15
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from kait_os_main.db_models.types import JSONType, UUIDType


revision = "20260815_add_managed_restart_operations"
down_revision = "20260814_add_recursion_hitl_parked_disposition"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "managed_restart_operations",
        sa.Column("operation_id", UUIDType(), nullable=False),
        sa.Column("request_id", UUIDType(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=160), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column(
            "admission_generation",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            sa.Identity(start=1),
            nullable=False,
            autoincrement=True,
        ),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("active_slot", sa.Integer(), nullable=True),
        sa.Column("caller_execution_id", UUIDType(), nullable=True),
        sa.Column("manifest_payload", JSONType(), nullable=True),
        sa.Column("manifest_digest", sa.String(length=64), nullable=True),
        sa.Column("request_digest", sa.String(length=64), nullable=True),
        sa.Column("dispatch_id", UUIDType(), nullable=True),
        sa.Column("dispatch_binding", JSONType(), nullable=True),
        sa.Column("dispatch_binding_digest", sa.String(length=64), nullable=True),
        sa.Column("status_detail", JSONType(), nullable=True),
        sa.Column("successor_evidence", JSONType(), nullable=True),
        sa.Column("successor_evidence_digest", sa.String(length=64), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "admission_generation > 0",
            name="ck_managed_restart_operations_generation_positive",
        ),
        sa.CheckConstraint(
            "length(request_fingerprint) = 64",
            name="ck_managed_restart_operations_fingerprint_length",
        ),
        sa.CheckConstraint(
            "manifest_digest IS NULL OR length(manifest_digest) = 64",
            name="ck_managed_restart_operations_manifest_digest_length",
        ),
        sa.CheckConstraint(
            "request_digest IS NULL OR length(request_digest) = 64",
            name="ck_managed_restart_operations_request_digest_length",
        ),
        sa.CheckConstraint(
            "dispatch_binding_digest IS NULL OR length(dispatch_binding_digest) = 64",
            name="ck_managed_restart_operations_dispatch_digest_length",
        ),
        sa.CheckConstraint(
            "active_slot IS NULL OR active_slot = 1",
            name="ck_managed_restart_operations_active_slot",
        ),
        sa.CheckConstraint(
            "((status IN ('fenced', 'requesting', 'awaiting_acks', "
            "'precommit_verified', 'dispatching', 'dispatched', "
            "'awaiting_successor', 'verification_required')) AND active_slot = 1 "
            "AND completed_at IS NULL) "
            "OR ((status = 'completed') AND active_slot IS NULL "
            "AND completed_at IS NOT NULL AND successor_evidence IS NOT NULL "
            "AND successor_evidence_digest IS NOT NULL) "
            "OR ((status = 'failed') AND active_slot IS NULL "
            "AND completed_at IS NOT NULL)",
            name="ck_managed_restart_operations_status_active_slot",
        ),
        sa.CheckConstraint(
            "successor_evidence_digest IS NULL OR length(successor_evidence_digest) = 64",
            name="ck_managed_restart_operations_successor_digest_length",
        ),
        sa.PrimaryKeyConstraint("admission_generation"),
        sa.UniqueConstraint(
            "operation_id",
            name="uq_managed_restart_operations_operation_id",
        ),
        sa.UniqueConstraint(
            "request_id",
            name="uq_managed_restart_operations_request_id",
        ),
        sa.UniqueConstraint(
            "idempotency_key",
            name="uq_managed_restart_operations_idempotency_key",
        ),
        sa.UniqueConstraint(
            "active_slot",
            name="uq_managed_restart_operations_active_slot",
        ),
        sa.UniqueConstraint(
            "dispatch_id",
            name="uq_managed_restart_operations_dispatch_id",
        ),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_managed_restart_operations_status_updated",
        "managed_restart_operations",
        ["status", "updated_at"],
        unique=False,
    )

    op.create_table(
        "managed_restart_request_aliases",
        sa.Column("request_id", UUIDType(), nullable=False),
        sa.Column("operation_id", UUIDType(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["operation_id"],
            ["managed_restart_operations.operation_id"],
            name="fk_managed_restart_request_aliases_operation",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("request_id"),
    )
    op.create_index(
        "ix_managed_restart_request_aliases_operation",
        "managed_restart_request_aliases",
        ["operation_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "managed_restart_successor_component_evidence",
        sa.Column("evidence_id", UUIDType(), nullable=False),
        sa.Column("operation_id", UUIDType(), nullable=False),
        sa.Column("component", sa.String(length=120), nullable=False),
        sa.Column("dispatch_id", UUIDType(), nullable=False),
        sa.Column("successor_process_generation", UUIDType(), nullable=False),
        sa.Column("ready", sa.Boolean(), nullable=False),
        sa.Column("evidence_payload", JSONType(), nullable=False),
        sa.Column("evidence_digest", sa.String(length=64), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "ready = true",
            name="ck_managed_restart_successor_component_ready",
        ),
        sa.CheckConstraint(
            "length(evidence_digest) = 64",
            name="ck_managed_restart_successor_component_digest_length",
        ),
        sa.ForeignKeyConstraint(
            ["operation_id"],
            ["managed_restart_operations.operation_id"],
            name="fk_managed_restart_successor_component_operation",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("evidence_id"),
        sa.UniqueConstraint(
            "operation_id",
            "component",
            name="uq_managed_restart_successor_component",
        ),
    )
    op.create_index(
        "ix_managed_restart_successor_component_operation",
        "managed_restart_successor_component_evidence",
        ["operation_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_managed_restart_successor_component_operation",
        table_name="managed_restart_successor_component_evidence",
    )
    op.drop_table("managed_restart_successor_component_evidence")
    op.drop_index(
        "ix_managed_restart_request_aliases_operation",
        table_name="managed_restart_request_aliases",
    )
    op.drop_table("managed_restart_request_aliases")
    op.drop_index(
        "ix_managed_restart_operations_status_updated",
        table_name="managed_restart_operations",
    )
    op.drop_table("managed_restart_operations")
