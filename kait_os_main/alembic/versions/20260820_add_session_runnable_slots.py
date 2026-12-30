"""add DB-enforced session runnable slots and quarantine evidence

Revision ID: 20260820_add_session_runnable_slots
Revises: 20260815_add_parent_snapshot_session_locator
Create Date: 2026-08-20
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

from kait_os_main.db_models.types import JSONType, UUIDType


revision = "20260820_add_session_runnable_slots"
down_revision = "20260815_add_parent_snapshot_session_locator"
branch_labels = None
depends_on = None


_CONTROL_TABLE = "session_runnable_singleflight_control"
_SLOT_TABLE = "session_runnable_slots"
_CONFLICT_TABLE = "session_runnable_slot_conflicts"


def _observed_row_payload(row: sa.RowMapping) -> dict[str, object]:
    return {
        "execution_id": str(row["execution_id"]),
        "status": str(row["status"]),
        "lease_owner": row["lease_owner"],
        "process_generation": row["process_generation"],
        "lease_expires_at": (
            row["lease_expires_at"].isoformat()
            if row["lease_expires_at"] is not None
            else None
        ),
        "recovery_disposition": row["recovery_disposition"],
        "created_at": (
            row["created_at"].isoformat() if row["created_at"] is not None else None
        ),
        "started_at": (
            row["started_at"].isoformat() if row["started_at"] is not None else None
        ),
        "updated_at": (
            row["updated_at"].isoformat() if row["updated_at"] is not None else None
        ),
    }


def upgrade() -> None:
    op.create_table(
        _CONTROL_TABLE,
        sa.Column("singleton_id", sa.Integer(), nullable=False),
        sa.Column("mode", sa.String(length=24), nullable=False),
        sa.Column("migration_run_id", UUIDType(), nullable=True),
        sa.Column("source_revision", sa.String(length=128), nullable=True),
        sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.CheckConstraint(
            "singleton_id = 1",
            name="ck_session_runnable_singleflight_control_singleton",
        ),
        sa.CheckConstraint(
            "mode IN ('hold', 'enforcing')",
            name="ck_session_runnable_singleflight_control_mode",
        ),
        sa.PrimaryKeyConstraint("singleton_id"),
    )

    op.create_table(
        _SLOT_TABLE,
        sa.Column("user_id", UUIDType(), nullable=False),
        sa.Column("session_id", UUIDType(), nullable=False),
        sa.Column("ai_instance_id", UUIDType(), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("owner_execution_id", UUIDType(), nullable=True),
        sa.Column("owner_lease_owner", sa.String(length=255), nullable=True),
        sa.Column("owner_process_generation", sa.String(length=36), nullable=True),
        sa.Column(
            "owner_epoch",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            nullable=False,
            server_default="0",
        ),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.CheckConstraint(
            "owner_epoch >= 0",
            name="ck_session_runnable_slots_owner_epoch_nonnegative",
        ),
        sa.CheckConstraint(
            "state IN ('vacant', 'owned', 'quarantined')",
            name="ck_session_runnable_slots_state",
        ),
        sa.CheckConstraint(
            "((state = 'owned' "
            "AND owner_execution_id IS NOT NULL "
            "AND owner_lease_owner IS NOT NULL "
            "AND owner_process_generation IS NOT NULL "
            "AND owner_epoch > 0 "
            "AND claimed_at IS NOT NULL) "
            "OR (state IN ('vacant', 'quarantined') "
            "AND owner_execution_id IS NULL "
            "AND owner_lease_owner IS NULL "
            "AND owner_process_generation IS NULL))",
            name="ck_session_runnable_slots_owner_consistency",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.user_id"],
            name="fk_session_runnable_slots_user",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["chat_sessions.session_id"],
            name="fk_session_runnable_slots_session",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["ai_instance_id"],
            ["ai_instances.ai_instance_id"],
            name="fk_session_runnable_slots_ai_instance",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["owner_execution_id"],
            ["execution_states.execution_id"],
            name="fk_session_runnable_slots_owner_execution",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("user_id", "session_id", "ai_instance_id"),
        sa.UniqueConstraint(
            "owner_execution_id",
            name="uq_session_runnable_slots_owner_execution_id",
        ),
    )

    op.create_table(
        _CONFLICT_TABLE,
        sa.Column("conflict_id", UUIDType(), nullable=False),
        sa.Column("migration_run_id", UUIDType(), nullable=False),
        sa.Column("user_id", UUIDType(), nullable=False),
        sa.Column("session_id", UUIDType(), nullable=False),
        sa.Column("ai_instance_id", UUIDType(), nullable=False),
        sa.Column(
            "detected_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("observed_execution_ids", JSONType(), nullable=False),
        sa.Column("observed_rows", JSONType(), nullable=False),
        sa.Column("reason", sa.String(length=80), nullable=False),
        sa.Column("resolution_state", sa.String(length=24), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_owner", sa.String(length=255), nullable=True),
        sa.Column("resolution_evidence", JSONType(), nullable=True),
        sa.CheckConstraint(
            "resolution_state IN ('unresolved', 'resolved')",
            name="ck_session_runnable_slot_conflicts_resolution_state",
        ),
        sa.CheckConstraint(
            "((resolution_state = 'unresolved' AND resolved_at IS NULL) "
            "OR (resolution_state = 'resolved' AND resolved_at IS NOT NULL "
            "AND resolution_owner IS NOT NULL))",
            name="ck_session_runnable_slot_conflicts_resolution_consistency",
        ),
        sa.PrimaryKeyConstraint("conflict_id"),
    )
    op.create_index(
        "ix_session_runnable_slot_conflicts_scope_detected",
        _CONFLICT_TABLE,
        ["user_id", "session_id", "ai_instance_id", "detected_at"],
        unique=False,
    )

    bind = op.get_bind()
    metadata = sa.MetaData()
    control = sa.Table(_CONTROL_TABLE, metadata, autoload_with=bind)
    slots = sa.Table(_SLOT_TABLE, metadata, autoload_with=bind)
    conflicts = sa.Table(_CONFLICT_TABLE, metadata, autoload_with=bind)
    executions = sa.Table("execution_states", metadata, autoload_with=bind)

    migration_run_id = uuid4()
    now = datetime.now(UTC)
    bind.execute(
        control.insert().values(
            singleton_id=1,
            mode="hold",
            migration_run_id=migration_run_id,
            source_revision=revision,
            reconciled_at=None,
            updated_at=now,
        )
    )

    running_rows = list(
        bind.execute(
            sa.select(
                executions.c.execution_id,
                executions.c.user_id,
                executions.c.session_id,
                executions.c.ai_instance_id,
                executions.c.status,
                executions.c.lease_owner,
                executions.c.process_generation,
                executions.c.lease_expires_at,
                executions.c.recovery_disposition,
                executions.c.created_at,
                executions.c.started_at,
                executions.c.updated_at,
            )
            .where(
                executions.c.status == "running",
                executions.c.session_id.is_not(None),
            )
            .order_by(
                executions.c.user_id,
                executions.c.session_id,
                executions.c.ai_instance_id,
                executions.c.created_at,
                executions.c.execution_id,
            )
        ).mappings()
    )

    rows_by_scope: dict[tuple[object, object, object], list[sa.RowMapping]] = {}
    for row in running_rows:
        scope = (row["user_id"], row["session_id"], row["ai_instance_id"])
        rows_by_scope.setdefault(scope, []).append(row)

    for (user_id, session_id, ai_instance_id), observed in rows_by_scope.items():
        bind.execute(
            slots.insert().values(
                user_id=user_id,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                state="quarantined",
                owner_execution_id=None,
                owner_lease_owner=None,
                owner_process_generation=None,
                owner_epoch=0,
                claimed_at=None,
                released_at=None,
                updated_at=now,
            )
        )
        reason = (
            "legacy_duplicate_running"
            if len(observed) > 1
            else "legacy_single_owner_unverified"
        )
        bind.execute(
            conflicts.insert().values(
                conflict_id=uuid4(),
                migration_run_id=migration_run_id,
                user_id=user_id,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                detected_at=now,
                observed_execution_ids=[str(row["execution_id"]) for row in observed],
                observed_rows=[_observed_row_payload(row) for row in observed],
                reason=reason,
                resolution_state="unresolved",
                resolved_at=None,
                resolution_owner=None,
                resolution_evidence=None,
            )
        )


def downgrade() -> None:
    bind = op.get_bind()
    metadata = sa.MetaData()
    slots = sa.Table(_SLOT_TABLE, metadata, autoload_with=bind)
    conflicts = sa.Table(_CONFLICT_TABLE, metadata, autoload_with=bind)

    used_slot_count = int(
        bind.scalar(
            sa.select(sa.func.count())
            .select_from(slots)
            .where(slots.c.owner_epoch > 0)
        )
        or 0
    )
    conflict_count = int(
        bind.scalar(sa.select(sa.func.count()).select_from(conflicts)) or 0
    )
    if used_slot_count or conflict_count:
        raise RuntimeError(
            "refusing destructive session runnable-slot downgrade after ownership "
            "or quarantine evidence exists"
        )

    op.drop_index(
        "ix_session_runnable_slot_conflicts_scope_detected",
        table_name=_CONFLICT_TABLE,
    )
    op.drop_table(_CONFLICT_TABLE)
    op.drop_table(_SLOT_TABLE)
    op.drop_table(_CONTROL_TABLE)
