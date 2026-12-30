from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.session_runnable_slot import (
    SessionRunnableSingleflightControl,
    SessionRunnableSlot,
)

SESSION_RUNNABLE_CONTROL_SINGLETON_ID = 1
SESSION_RUNNABLE_CONTROL_MODE_HOLD = "hold"
SESSION_RUNNABLE_CONTROL_MODE_ENFORCING = "enforcing"
SESSION_RUNNABLE_SLOT_STATE_VACANT = "vacant"
SESSION_RUNNABLE_SLOT_STATE_OWNED = "owned"
SESSION_RUNNABLE_SLOT_STATE_QUARANTINED = "quarantined"

SESSION_RUNNABLE_ADMISSION_CONTROL_MISSING = "session_runnable_control_missing"
SESSION_RUNNABLE_ADMISSION_CONTROL_HOLD = "session_runnable_control_hold"
SESSION_RUNNABLE_ADMISSION_CONTROL_INVALID = "session_runnable_control_invalid"
SESSION_RUNNABLE_ADMISSION_SLOT_QUARANTINED = "session_runnable_slot_quarantined"

_SESSION_RUNNABLE_ROLLOUT_BLOCK_REASONS = frozenset(
    {
        SESSION_RUNNABLE_ADMISSION_CONTROL_MISSING,
        SESSION_RUNNABLE_ADMISSION_CONTROL_HOLD,
        SESSION_RUNNABLE_ADMISSION_CONTROL_INVALID,
        SESSION_RUNNABLE_ADMISSION_SLOT_QUARANTINED,
    }
)


@dataclass(frozen=True)
class SessionRunnableSlotReceipt:
    user_id: UUID
    session_id: UUID
    ai_instance_id: UUID
    execution_id: UUID
    lease_owner: str
    process_generation: str
    owner_epoch: int


@dataclass(frozen=True)
class SessionRunnableAdmissionSnapshot:
    """Read-only rollout state for one session runnable scope.

    An occupied healthy slot is intentionally *not* a rollout blocker. It can be
    the expected result of a duplicate worker claim or a same-session execution
    that is still settling, so callers must preserve their existing loser/defer
    semantics for that case.
    """

    control_mode: str | None
    slot_state: str | None
    reason: str | None

    @property
    def rollout_blocked(self) -> bool:
        return self.reason in _SESSION_RUNNABLE_ROLLOUT_BLOCK_REASONS


class SessionRunnableAdmissionBlockedError(RuntimeError):
    """Raised before durable admission when the slot rollout is unavailable."""

    def __init__(self, snapshot: SessionRunnableAdmissionSnapshot) -> None:
        if not snapshot.rollout_blocked:
            raise ValueError("snapshot does not describe a rollout blocker")
        self.snapshot = snapshot
        self.detail = {
            "reason": snapshot.reason,
            "control_mode": snapshot.control_mode,
            "slot_state": snapshot.slot_state,
            "retryable": True,
        }
        super().__init__(str(snapshot.reason))


_CURRENT_SESSION_RUNNABLE_SLOT_RECEIPT: ContextVar[
    SessionRunnableSlotReceipt | None
] = ContextVar(
    "kait_current_session_runnable_slot_receipt",
    default=None,
)


def bind_session_runnable_slot_receipt(
    receipt: SessionRunnableSlotReceipt,
) -> Token[SessionRunnableSlotReceipt | None]:
    if not isinstance(receipt, SessionRunnableSlotReceipt):
        raise TypeError("receipt must be a SessionRunnableSlotReceipt")
    return _CURRENT_SESSION_RUNNABLE_SLOT_RECEIPT.set(receipt)


def get_bound_session_runnable_slot_receipt() -> SessionRunnableSlotReceipt | None:
    return _CURRENT_SESSION_RUNNABLE_SLOT_RECEIPT.get()


def match_bound_session_runnable_slot_receipt(
    *,
    user_id: Any,
    session_id: Any,
    ai_instance_id: Any,
    execution_id: Any,
    lease_owner: str,
    process_generation: str,
) -> SessionRunnableSlotReceipt | None:
    receipt = get_bound_session_runnable_slot_receipt()
    if receipt is None:
        return None
    owner, generation = _normalize_owner_identity(
        lease_owner=lease_owner,
        process_generation=process_generation,
    )
    expected = (
        _normalize_uuid(user_id, field="user_id"),
        _normalize_uuid(session_id, field="session_id"),
        _normalize_uuid(ai_instance_id, field="ai_instance_id"),
        _normalize_uuid(execution_id, field="execution_id"),
        owner,
        generation,
    )
    observed = (
        receipt.user_id,
        receipt.session_id,
        receipt.ai_instance_id,
        receipt.execution_id,
        receipt.lease_owner,
        receipt.process_generation,
    )
    return receipt if observed == expected else None


def reset_session_runnable_slot_receipt(
    token: Token[SessionRunnableSlotReceipt | None],
) -> None:
    _CURRENT_SESSION_RUNNABLE_SLOT_RECEIPT.reset(token)


def _normalize_uuid(value: Any, *, field: str) -> UUID:
    try:
        return UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        raise ValueError(f"{field} must be a UUID") from None


def _normalize_owner_identity(
    *,
    lease_owner: str,
    process_generation: str,
) -> tuple[str, str]:
    owner = str(lease_owner or "").strip()
    if not owner:
        raise ValueError("lease_owner is required")
    generation = str(_normalize_uuid(process_generation, field="process_generation"))
    return owner, generation


async def ensure_session_runnable_control_row(
    db: AsyncSession,
    *,
    mode: str = SESSION_RUNNABLE_CONTROL_MODE_HOLD,
) -> SessionRunnableSingleflightControl:
    """Create the singleton control row idempotently for fresh create-all databases."""

    normalized_mode = str(mode or "").strip().lower()
    if normalized_mode not in {
        SESSION_RUNNABLE_CONTROL_MODE_HOLD,
        SESSION_RUNNABLE_CONTROL_MODE_ENFORCING,
    }:
        raise ValueError("unsupported session runnable control mode")

    dialect_name = db.get_bind().dialect.name
    values = {
        "singleton_id": SESSION_RUNNABLE_CONTROL_SINGLETON_ID,
        "mode": normalized_mode,
        "updated_at": datetime.now(UTC),
    }
    if dialect_name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    elif dialect_name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as dialect_insert
    else:
        raise RuntimeError(
            f"session runnable control bootstrap unsupported for dialect {dialect_name!r}"
        )

    await db.execute(
        dialect_insert(SessionRunnableSingleflightControl)
        .values(**values)
        .on_conflict_do_nothing(index_elements=["singleton_id"])
    )
    control = await db.get(
        SessionRunnableSingleflightControl,
        SESSION_RUNNABLE_CONTROL_SINGLETON_ID,
        populate_existing=True,
    )
    if control is None:
        raise RuntimeError("session runnable control row was not materialized")
    return control


def _sqlite_observed_running_payload(row: Any) -> dict[str, Any]:
    def _timestamp(value: Any) -> str | None:
        if value is None:
            return None
        isoformat = getattr(value, "isoformat", None)
        return isoformat() if callable(isoformat) else str(value)

    return {
        "execution_id": str(row["execution_id"]),
        "status": str(row["status"]),
        "lease_owner": row["lease_owner"],
        "process_generation": row["process_generation"],
        "lease_expires_at": _timestamp(row["lease_expires_at"]),
        "recovery_disposition": row["recovery_disposition"],
        "created_at": _timestamp(row["created_at"]),
        "started_at": _timestamp(row["started_at"]),
        "updated_at": _timestamp(row["updated_at"]),
    }


async def ensure_sqlite_session_runnable_slot_bootstrap(conn: Any) -> str:
    """Materialize a safe local SQLite rollout state after ``create_all``.

    Fresh databases can enforce immediately. Existing session-bound RUNNING rows
    remain untouched and their scopes are quarantined with append-only evidence.
    If slot/conflict evidence exists while the singleton control row is missing,
    the database is internally inconsistent and is restored in global ``hold``.
    """

    if conn.dialect.name != "sqlite":
        raise RuntimeError("SQLite session runnable bootstrap requires SQLite")

    control_result = await conn.execute(
        select(SessionRunnableSingleflightControl.mode).where(
            SessionRunnableSingleflightControl.singleton_id
            == SESSION_RUNNABLE_CONTROL_SINGLETON_ID
        )
    )
    existing_mode = control_result.scalar_one_or_none()
    if existing_mode is not None:
        return str(existing_mode)

    slot_count = int(
        await conn.scalar(select(func.count()).select_from(SessionRunnableSlot))
        or 0
    )
    from kait_os_main.db_models.session_runnable_slot import (
        SessionRunnableSlotConflict,
    )

    conflict_count = int(
        await conn.scalar(
            select(func.count()).select_from(SessionRunnableSlotConflict)
        )
        or 0
    )
    now_ts = datetime.now(UTC)
    bootstrap_run_id = uuid4()
    source_revision = "sqlite_create_all_session_runnable_bootstrap_20260820"

    control_mode = SESSION_RUNNABLE_CONTROL_MODE_ENFORCING
    running_rows: list[Any] = []
    execution_columns_result = await conn.exec_driver_sql(
        "PRAGMA table_info(execution_states)"
    )
    execution_columns = {str(row[1]) for row in execution_columns_result.fetchall()}
    required_scope_columns = {
        "execution_id",
        "user_id",
        "session_id",
        "ai_instance_id",
        "status",
    }

    if slot_count or conflict_count or not required_scope_columns.issubset(
        execution_columns
    ):
        control_mode = SESSION_RUNNABLE_CONTROL_MODE_HOLD
    else:
        optional_columns = (
            "lease_owner",
            "process_generation",
            "lease_expires_at",
            "recovery_disposition",
            "created_at",
            "started_at",
            "updated_at",
        )
        projection = [
            "execution_id",
            "user_id",
            "session_id",
            "ai_instance_id",
            "status",
        ]
        projection.extend(
            column if column in execution_columns else f"NULL AS {column}"
            for column in optional_columns
        )
        running_result = await conn.exec_driver_sql(
            "SELECT "
            + ", ".join(projection)
            + " FROM execution_states "
            "WHERE lower(status) = 'running' AND session_id IS NOT NULL "
            "ORDER BY user_id, session_id, ai_instance_id, execution_id"
        )
        running_rows = list(running_result.mappings().all())

    if running_rows:
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        rows_by_scope: dict[tuple[UUID, UUID, UUID], list[Any]] = {}
        for row in running_rows:
            scope = (
                _normalize_uuid(row["user_id"], field="user_id"),
                _normalize_uuid(row["session_id"], field="session_id"),
                _normalize_uuid(row["ai_instance_id"], field="ai_instance_id"),
            )
            rows_by_scope.setdefault(scope, []).append(row)

        for (user_id, session_id, ai_instance_id), observed in rows_by_scope.items():
            await conn.execute(
                sqlite_insert(SessionRunnableSlot)
                .values(
                    user_id=user_id,
                    session_id=session_id,
                    ai_instance_id=ai_instance_id,
                    state=SESSION_RUNNABLE_SLOT_STATE_QUARANTINED,
                    owner_execution_id=None,
                    owner_lease_owner=None,
                    owner_process_generation=None,
                    owner_epoch=0,
                    claimed_at=None,
                    released_at=None,
                    updated_at=now_ts,
                )
                .on_conflict_do_nothing(
                    index_elements=["user_id", "session_id", "ai_instance_id"]
                )
            )
            await conn.execute(
                sqlite_insert(SessionRunnableSlotConflict).values(
                    conflict_id=uuid4(),
                    migration_run_id=bootstrap_run_id,
                    user_id=user_id,
                    session_id=session_id,
                    ai_instance_id=ai_instance_id,
                    detected_at=now_ts,
                    observed_execution_ids=[
                        str(row["execution_id"]) for row in observed
                    ],
                    observed_rows=[
                        _sqlite_observed_running_payload(row) for row in observed
                    ],
                    reason=(
                        "legacy_duplicate_running"
                        if len(observed) > 1
                        else "legacy_single_owner_unverified"
                    ),
                    resolution_state="unresolved",
                    resolved_at=None,
                    resolution_owner=None,
                    resolution_evidence=None,
                )
            )

    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    await conn.execute(
        sqlite_insert(SessionRunnableSingleflightControl)
        .values(
            singleton_id=SESSION_RUNNABLE_CONTROL_SINGLETON_ID,
            mode=control_mode,
            migration_run_id=bootstrap_run_id,
            source_revision=source_revision,
            reconciled_at=(
                now_ts
                if control_mode == SESSION_RUNNABLE_CONTROL_MODE_ENFORCING
                else None
            ),
            updated_at=now_ts,
        )
        .on_conflict_do_nothing(index_elements=["singleton_id"])
    )
    persisted_result = await conn.execute(
        select(SessionRunnableSingleflightControl.mode).where(
            SessionRunnableSingleflightControl.singleton_id
            == SESSION_RUNNABLE_CONTROL_SINGLETON_ID
        )
    )
    persisted_mode = persisted_result.scalar_one_or_none()
    if persisted_mode is None:
        raise RuntimeError("SQLite session runnable control row was not materialized")
    return str(persisted_mode)


async def _insert_vacant_slot_if_absent(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    ai_instance_id: UUID,
    now: datetime,
) -> None:
    dialect_name = db.get_bind().dialect.name
    if dialect_name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    elif dialect_name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as dialect_insert
    else:
        raise RuntimeError(
            f"session runnable slot acquisition unsupported for dialect {dialect_name!r}"
        )

    await db.execute(
        dialect_insert(SessionRunnableSlot)
        .values(
            user_id=user_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            state=SESSION_RUNNABLE_SLOT_STATE_VACANT,
            owner_epoch=0,
            updated_at=now,
        )
        .on_conflict_do_nothing(
            index_elements=["user_id", "session_id", "ai_instance_id"]
        )
    )


async def serialize_sqlite_session_runnable_claim(
    db: AsyncSession,
) -> None:
    """Acquire SQLite's file-level writer lane before any claim-scope reads.

    SQLite cannot safely upgrade two concurrent deferred read transactions when
    both later attempt the slot write. A no-op control-row UPDATE as the first
    claim statement serializes the decision in the database itself, so the
    follower observes the committed owner instead of failing ``database locked``.

    The writer gate must belong to the caller's outer transaction. If it is first
    created inside a SAVEPOINT, SQLite may durably release the write transaction
    when that SAVEPOINT exits, so a later caller rollback cannot restore a lease
    or slot mutation that was supposed to be atomic with the remaining work.
    """

    if db.get_bind().dialect.name != "sqlite":
        return
    await db.execute(
        update(SessionRunnableSingleflightControl)
        .where(
            SessionRunnableSingleflightControl.singleton_id
            == SESSION_RUNNABLE_CONTROL_SINGLETON_ID
        )
        .values(
            singleton_id=SessionRunnableSingleflightControl.singleton_id,
            updated_at=SessionRunnableSingleflightControl.updated_at,
        )
        .execution_options(synchronize_session=False)
    )


async def lock_session_runnable_control_for_enforcement(
    db: AsyncSession,
) -> SessionRunnableSingleflightControl | None:
    """Serialize a runnable-scope decision and require enforcing control state."""

    await serialize_sqlite_session_runnable_claim(db)
    control_result = await db.execute(
        select(SessionRunnableSingleflightControl)
        .where(
            SessionRunnableSingleflightControl.singleton_id
            == SESSION_RUNNABLE_CONTROL_SINGLETON_ID
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    control = control_result.scalar_one_or_none()
    if control is None or control.mode != SESSION_RUNNABLE_CONTROL_MODE_ENFORCING:
        return None
    return control


async def inspect_session_runnable_admission(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    ai_instance_id: UUID,
    lock: bool = False,
) -> SessionRunnableAdmissionSnapshot:
    """Inspect only durable rollout blockers for one runnable session scope.

    ``owned`` and ``vacant`` are both healthy rollout states here. Ownership
    contention remains the claim/admission caller's concern; folding it into
    this preflight would turn a normal duplicate worker loser into a false
    system outage.
    """

    normalized_user_id = _normalize_uuid(user_id, field="user_id")
    normalized_session_id = _normalize_uuid(session_id, field="session_id")
    normalized_ai_instance_id = _normalize_uuid(
        ai_instance_id,
        field="ai_instance_id",
    )

    control_statement = select(SessionRunnableSingleflightControl).where(
        SessionRunnableSingleflightControl.singleton_id
        == SESSION_RUNNABLE_CONTROL_SINGLETON_ID
    )
    if lock:
        control_statement = control_statement.with_for_update()
    control_result = await db.execute(
        control_statement.execution_options(populate_existing=True)
    )
    control = control_result.scalar_one_or_none()
    if control is None:
        return SessionRunnableAdmissionSnapshot(
            control_mode=None,
            slot_state=None,
            reason=SESSION_RUNNABLE_ADMISSION_CONTROL_MISSING,
        )

    control_mode = str(control.mode or "").strip().lower() or None
    if control_mode == SESSION_RUNNABLE_CONTROL_MODE_HOLD:
        return SessionRunnableAdmissionSnapshot(
            control_mode=control_mode,
            slot_state=None,
            reason=SESSION_RUNNABLE_ADMISSION_CONTROL_HOLD,
        )
    if control_mode != SESSION_RUNNABLE_CONTROL_MODE_ENFORCING:
        return SessionRunnableAdmissionSnapshot(
            control_mode=control_mode,
            slot_state=None,
            reason=SESSION_RUNNABLE_ADMISSION_CONTROL_INVALID,
        )

    slot_statement = select(SessionRunnableSlot).where(
        SessionRunnableSlot.user_id == normalized_user_id,
        SessionRunnableSlot.session_id == normalized_session_id,
        SessionRunnableSlot.ai_instance_id == normalized_ai_instance_id,
    )
    if lock:
        slot_statement = slot_statement.with_for_update()
    slot_result = await db.execute(
        slot_statement.execution_options(populate_existing=True)
    )
    slot = slot_result.scalar_one_or_none()
    slot_state = str(getattr(slot, "state", "") or "").strip().lower() or None
    if slot_state == SESSION_RUNNABLE_SLOT_STATE_QUARANTINED:
        return SessionRunnableAdmissionSnapshot(
            control_mode=control_mode,
            slot_state=slot_state,
            reason=SESSION_RUNNABLE_ADMISSION_SLOT_QUARANTINED,
        )
    return SessionRunnableAdmissionSnapshot(
        control_mode=control_mode,
        slot_state=slot_state,
        reason=None,
    )


async def assert_session_runnable_rollout_available(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    ai_instance_id: UUID,
) -> SessionRunnableAdmissionSnapshot:
    """Fail before execution creation when durable rollout state is unavailable."""

    snapshot = await inspect_session_runnable_admission(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
    )
    if snapshot.rollout_blocked:
        raise SessionRunnableAdmissionBlockedError(snapshot)
    return snapshot


async def acquire_session_runnable_slot(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    ai_instance_id: UUID,
    execution_id: UUID,
    lease_owner: str,
    process_generation: str,
    now: datetime | None = None,
) -> SessionRunnableSlotReceipt | None:
    """Acquire one DB-owned session runnable slot.

    Missing control state, ``hold`` mode, quarantine, or another owner all deny
    admission. The caller must keep this mutation in the same transaction as the
    corresponding ``ExecutionState`` transition and journal start facts.
    """

    normalized_user_id = _normalize_uuid(user_id, field="user_id")
    normalized_session_id = _normalize_uuid(session_id, field="session_id")
    normalized_ai_instance_id = _normalize_uuid(
        ai_instance_id,
        field="ai_instance_id",
    )
    normalized_execution_id = _normalize_uuid(execution_id, field="execution_id")
    owner, generation = _normalize_owner_identity(
        lease_owner=lease_owner,
        process_generation=process_generation,
    )
    now_ts = now or datetime.now(UTC)

    await serialize_sqlite_session_runnable_claim(db)
    control_result = await db.execute(
        select(SessionRunnableSingleflightControl)
        .where(
            SessionRunnableSingleflightControl.singleton_id
            == SESSION_RUNNABLE_CONTROL_SINGLETON_ID
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    control = control_result.scalar_one_or_none()
    if control is None or control.mode != SESSION_RUNNABLE_CONTROL_MODE_ENFORCING:
        return None

    await _insert_vacant_slot_if_absent(
        db,
        user_id=normalized_user_id,
        session_id=normalized_session_id,
        ai_instance_id=normalized_ai_instance_id,
        now=now_ts,
    )
    dialect_name = db.get_bind().dialect.name
    if dialect_name == "sqlite":
        claim_result = await db.execute(
            update(SessionRunnableSlot)
            .where(
                SessionRunnableSlot.user_id == normalized_user_id,
                SessionRunnableSlot.session_id == normalized_session_id,
                SessionRunnableSlot.ai_instance_id == normalized_ai_instance_id,
                SessionRunnableSlot.state == SESSION_RUNNABLE_SLOT_STATE_VACANT,
            )
            .values(
                state=SESSION_RUNNABLE_SLOT_STATE_OWNED,
                owner_execution_id=normalized_execution_id,
                owner_lease_owner=owner,
                owner_process_generation=generation,
                owner_epoch=SessionRunnableSlot.owner_epoch + 1,
                claimed_at=now_ts,
                released_at=None,
                updated_at=now_ts,
            )
            .execution_options(synchronize_session=False)
        )
        result = await db.execute(
            select(SessionRunnableSlot)
            .where(
                SessionRunnableSlot.user_id == normalized_user_id,
                SessionRunnableSlot.session_id == normalized_session_id,
                SessionRunnableSlot.ai_instance_id == normalized_ai_instance_id,
            )
            .execution_options(populate_existing=True)
        )
        slot = result.scalar_one_or_none()
        if claim_result.rowcount != 1 and not (
            slot is not None
            and slot.state == SESSION_RUNNABLE_SLOT_STATE_OWNED
            and UUID(str(slot.owner_execution_id)) == normalized_execution_id
            and slot.owner_lease_owner == owner
            and slot.owner_process_generation == generation
        ):
            return None
    else:
        result = await db.execute(
            select(SessionRunnableSlot)
            .where(
                SessionRunnableSlot.user_id == normalized_user_id,
                SessionRunnableSlot.session_id == normalized_session_id,
                SessionRunnableSlot.ai_instance_id == normalized_ai_instance_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        slot = result.scalar_one_or_none()
        if slot is None or slot.state == SESSION_RUNNABLE_SLOT_STATE_QUARANTINED:
            return None

        if slot.state == SESSION_RUNNABLE_SLOT_STATE_OWNED:
            if not (
                UUID(str(slot.owner_execution_id)) == normalized_execution_id
                and slot.owner_lease_owner == owner
                and slot.owner_process_generation == generation
            ):
                return None
        elif slot.state == SESSION_RUNNABLE_SLOT_STATE_VACANT:
            slot.state = SESSION_RUNNABLE_SLOT_STATE_OWNED
            slot.owner_execution_id = normalized_execution_id
            slot.owner_lease_owner = owner
            slot.owner_process_generation = generation
            slot.owner_epoch = int(slot.owner_epoch or 0) + 1
            slot.claimed_at = now_ts
            slot.released_at = None
            slot.updated_at = now_ts
            await db.flush()
        else:
            return None

    if slot is None or slot.state != SESSION_RUNNABLE_SLOT_STATE_OWNED:
        return None

    return SessionRunnableSlotReceipt(
        user_id=normalized_user_id,
        session_id=normalized_session_id,
        ai_instance_id=normalized_ai_instance_id,
        execution_id=normalized_execution_id,
        lease_owner=owner,
        process_generation=generation,
        owner_epoch=int(slot.owner_epoch),
    )


async def transfer_owned_session_runnable_slot(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    ai_instance_id: UUID,
    execution_id: UUID,
    expected_lease_owner: str,
    expected_process_generation: str,
    next_lease_owner: str,
    next_process_generation: str,
    now: datetime | None = None,
    skip_locked: bool = False,
) -> SessionRunnableSlotReceipt | None:
    """Fence an expired owner by transferring the exact slot to a successor epoch."""

    normalized_user_id = _normalize_uuid(user_id, field="user_id")
    normalized_session_id = _normalize_uuid(session_id, field="session_id")
    normalized_ai_instance_id = _normalize_uuid(
        ai_instance_id,
        field="ai_instance_id",
    )
    normalized_execution_id = _normalize_uuid(execution_id, field="execution_id")
    expected_owner, expected_generation = _normalize_owner_identity(
        lease_owner=expected_lease_owner,
        process_generation=expected_process_generation,
    )
    next_owner, next_generation = _normalize_owner_identity(
        lease_owner=next_lease_owner,
        process_generation=next_process_generation,
    )
    now_ts = now or datetime.now(UTC)

    await serialize_sqlite_session_runnable_claim(db)
    control_statement = select(SessionRunnableSingleflightControl).where(
        SessionRunnableSingleflightControl.singleton_id
        == SESSION_RUNNABLE_CONTROL_SINGLETON_ID
    )
    control_statement = control_statement.with_for_update(skip_locked=skip_locked)
    control_result = await db.execute(
        control_statement.execution_options(populate_existing=True)
    )
    control = control_result.scalar_one_or_none()
    if control is None or control.mode != SESSION_RUNNABLE_CONTROL_MODE_ENFORCING:
        return None

    slot = await lock_owned_session_runnable_slot(
        db,
        user_id=normalized_user_id,
        session_id=normalized_session_id,
        ai_instance_id=normalized_ai_instance_id,
        execution_id=normalized_execution_id,
        lease_owner=expected_owner,
        process_generation=expected_generation,
        skip_locked=skip_locked,
    )
    if slot is None:
        return None

    slot.owner_lease_owner = next_owner
    slot.owner_process_generation = next_generation
    slot.owner_epoch = int(slot.owner_epoch or 0) + 1
    slot.claimed_at = now_ts
    slot.released_at = None
    slot.updated_at = now_ts
    await db.flush()
    return SessionRunnableSlotReceipt(
        user_id=normalized_user_id,
        session_id=normalized_session_id,
        ai_instance_id=normalized_ai_instance_id,
        execution_id=normalized_execution_id,
        lease_owner=next_owner,
        process_generation=next_generation,
        owner_epoch=int(slot.owner_epoch),
    )


async def lock_owned_session_runnable_slot(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    ai_instance_id: UUID,
    execution_id: UUID,
    lease_owner: str,
    process_generation: str,
    owner_epoch: int | None = None,
    skip_locked: bool = False,
) -> SessionRunnableSlot | None:
    owner, generation = _normalize_owner_identity(
        lease_owner=lease_owner,
        process_generation=process_generation,
    )
    predicates = [
        SessionRunnableSlot.user_id == _normalize_uuid(user_id, field="user_id"),
        SessionRunnableSlot.session_id == _normalize_uuid(session_id, field="session_id"),
        SessionRunnableSlot.ai_instance_id
        == _normalize_uuid(ai_instance_id, field="ai_instance_id"),
        SessionRunnableSlot.state == SESSION_RUNNABLE_SLOT_STATE_OWNED,
        SessionRunnableSlot.owner_execution_id
        == _normalize_uuid(execution_id, field="execution_id"),
        SessionRunnableSlot.owner_lease_owner == owner,
        SessionRunnableSlot.owner_process_generation == generation,
    ]
    if owner_epoch is not None:
        predicates.append(SessionRunnableSlot.owner_epoch == int(owner_epoch))
    statement = select(SessionRunnableSlot).where(*predicates)
    statement = statement.with_for_update(skip_locked=skip_locked)
    result = await db.execute(
        statement.execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def lock_session_runnable_slot_owner_receipt(
    db: AsyncSession,
    *,
    user_id: Any,
    session_id: Any,
    ai_instance_id: Any,
    execution_id: Any,
) -> SessionRunnableSlotReceipt | None:
    """Lock the scope SSOT and return its current exact owner receipt."""

    normalized_user_id = _normalize_uuid(user_id, field="user_id")
    normalized_session_id = _normalize_uuid(session_id, field="session_id")
    normalized_ai_instance_id = _normalize_uuid(
        ai_instance_id,
        field="ai_instance_id",
    )
    normalized_execution_id = _normalize_uuid(
        execution_id,
        field="execution_id",
    )
    result = await db.execute(
        select(SessionRunnableSlot)
        .where(
            SessionRunnableSlot.user_id == normalized_user_id,
            SessionRunnableSlot.session_id == normalized_session_id,
            SessionRunnableSlot.ai_instance_id == normalized_ai_instance_id,
        )
        .with_for_update()
    )
    slot = result.scalar_one_or_none()
    if (
        slot is None
        or slot.state != SESSION_RUNNABLE_SLOT_STATE_OWNED
        or slot.owner_execution_id != normalized_execution_id
    ):
        return None
    lease_owner = str(slot.owner_lease_owner or "").strip()
    process_generation = str(slot.owner_process_generation or "").strip()
    if not lease_owner or not process_generation:
        return None
    return SessionRunnableSlotReceipt(
        user_id=normalized_user_id,
        session_id=normalized_session_id,
        ai_instance_id=normalized_ai_instance_id,
        execution_id=normalized_execution_id,
        lease_owner=lease_owner,
        process_generation=process_generation,
        owner_epoch=int(slot.owner_epoch),
    )


async def release_session_runnable_slot(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    ai_instance_id: UUID,
    execution_id: UUID,
    lease_owner: str,
    process_generation: str,
    owner_epoch: int | None = None,
    now: datetime | None = None,
) -> bool:
    slot = await lock_owned_session_runnable_slot(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=execution_id,
        lease_owner=lease_owner,
        process_generation=process_generation,
        owner_epoch=owner_epoch,
    )
    if slot is None:
        return False
    now_ts = now or datetime.now(UTC)
    slot.state = SESSION_RUNNABLE_SLOT_STATE_VACANT
    slot.owner_execution_id = None
    slot.owner_lease_owner = None
    slot.owner_process_generation = None
    slot.claimed_at = None
    slot.released_at = now_ts
    slot.updated_at = now_ts
    await db.flush()
    return True
