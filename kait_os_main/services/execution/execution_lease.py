"""Execution lease lifecycle: claim, renew, lock, and release of the per-execution runtime lease."""

# quality-gate: allow-any because=pure relocation from crud/execution/crud_execution_state.py (2026-09-03); the Any-typed lease/recovery payload boundary is unchanged

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.execution.browser_auth_wait import BROWSER_AUTH_PARK_REASON
from kait_os_main.core.execution.session_continuation_contract import runnable_execution_filter_expression
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.execution.session_runnable_slot import (
    acquire_session_runnable_slot,
    lock_owned_session_runnable_slot,
    match_bound_session_runnable_slot_receipt,
    release_session_runnable_slot,
    serialize_sqlite_session_runnable_claim,
)

_LEASE_RELEASABLE_STATUSES = (
    ExecutionStatus.COMPLETED,
    ExecutionStatus.FAILED,
    ExecutionStatus.INTERRUPTED,
    ExecutionStatus.TIMEOUT,
)


def normalize_lease_identity(*, lease_owner: str, process_generation: str) -> tuple[str, str]:
    owner = str(lease_owner or "").strip()
    generation_raw = str(process_generation or "").strip()
    if not owner:
        raise ValueError("lease_owner is required")
    if not generation_raw:
        raise ValueError("process_generation is required")
    try:
        generation = str(UUID(generation_raw))
    except (AttributeError, ValueError):
        raise ValueError("process_generation must be a UUID") from None
    return owner, generation


async def get_execution_state_after_atomic_mutation(
    db: AsyncSession,
    *,
    execution_id: UUID,
) -> ExecutionState | None:
    result = await db.execute(
        select(ExecutionState)
        .where(ExecutionState.execution_id == execution_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def claim_execution_lease(
    db: AsyncSession,
    *,
    execution_id: UUID,
    lease_owner: str,
    process_generation: str,
    lease_ttl_seconds: int,
    now: datetime | None = None,
) -> ExecutionState | None:
    """Claim a runnable execution and its relational session owner atomically."""

    owner, generation = normalize_lease_identity(
        lease_owner=lease_owner,
        process_generation=process_generation,
    )

    now_ts = now or datetime.now(UTC)
    lease_expires_at = now_ts + timedelta(seconds=max(1, int(lease_ttl_seconds)))

    class _ClaimTransitionDenied(Exception):
        pass

    try:
        async with db.begin_nested():
            await serialize_sqlite_session_runnable_claim(db)
            scope_result = await db.execute(
                select(
                    ExecutionState.user_id,
                    ExecutionState.session_id,
                    ExecutionState.ai_instance_id,
                )
                .where(
                    ExecutionState.execution_id == execution_id,
                    ExecutionState.status.in_(
                        (ExecutionStatus.PENDING, ExecutionStatus.INTERRUPTED)
                    ),
                    runnable_execution_filter_expression(),
                    ExecutionState.error_info["reason"].as_string().is_distinct_from(BROWSER_AUTH_PARK_REASON),
                    or_(
                        and_(
                            ExecutionState.lease_owner.is_(None),
                            ExecutionState.process_generation.is_(None),
                            ExecutionState.lease_expires_at.is_(None),
                        ),
                        and_(
                            ExecutionState.lease_owner == owner,
                            ExecutionState.process_generation == generation,
                        ),
                    ),
                )
            )
            scope_row = scope_result.one_or_none()
            if scope_row is None:
                return None

            user_id, session_id, ai_instance_id = scope_row
            slot_receipt = None
            if session_id is not None:
                slot_receipt = await acquire_session_runnable_slot(
                    db,
                    user_id=UUID(str(user_id)),
                    session_id=UUID(str(session_id)),
                    ai_instance_id=UUID(str(ai_instance_id)),
                    execution_id=execution_id,
                    lease_owner=owner,
                    process_generation=generation,
                    now=now_ts,
                )
                if slot_receipt is None:
                    return None

            result = await db.execute(
                update(ExecutionState)
                .where(
                    ExecutionState.execution_id == execution_id,
                    ExecutionState.user_id == user_id,
                    ExecutionState.session_id == session_id,
                    ExecutionState.ai_instance_id == ai_instance_id,
                    ExecutionState.status.in_(
                        (ExecutionStatus.PENDING, ExecutionStatus.INTERRUPTED)
                    ),
                    runnable_execution_filter_expression(),
                    ExecutionState.error_info["reason"].as_string().is_distinct_from(BROWSER_AUTH_PARK_REASON),
                    or_(
                        and_(
                            ExecutionState.lease_owner.is_(None),
                            ExecutionState.process_generation.is_(None),
                            ExecutionState.lease_expires_at.is_(None),
                        ),
                        and_(
                            ExecutionState.lease_owner == owner,
                            ExecutionState.process_generation == generation,
                        ),
                    ),
                )
                .values(
                    status=ExecutionStatus.RUNNING,
                    lease_owner=owner,
                    process_generation=generation,
                    lease_expires_at=lease_expires_at,
                    recovery_disposition=None,
                    started_at=func.coalesce(ExecutionState.started_at, now_ts),
                    updated_at=now_ts,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                raise _ClaimTransitionDenied
            state = await get_execution_state_after_atomic_mutation(
                db,
                execution_id=execution_id,
            )
            if state is None:
                raise _ClaimTransitionDenied
            if slot_receipt is not None:
                setattr(state, "_session_runnable_slot_receipt", slot_receipt)
            return state
    except _ClaimTransitionDenied:
        return None


async def renew_execution_lease(
    db: AsyncSession,
    *,
    execution_id: UUID,
    lease_owner: str,
    process_generation: str,
    lease_ttl_seconds: int,
    now: datetime | None = None,
) -> bool:
    """Renew only when both execution lease and bound session epoch still match."""

    owner, generation = normalize_lease_identity(
        lease_owner=lease_owner,
        process_generation=process_generation,
    )
    now_ts = now or datetime.now(UTC)
    scope_result = await db.execute(
        select(
            ExecutionState.user_id,
            ExecutionState.session_id,
            ExecutionState.ai_instance_id,
        ).where(ExecutionState.execution_id == execution_id)
    )
    scope_row = scope_result.one_or_none()
    if scope_row is None:
        return False
    user_id, session_id, ai_instance_id = scope_row
    if session_id is not None:

        receipt = match_bound_session_runnable_slot_receipt(
            user_id=user_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            execution_id=execution_id,
            lease_owner=owner,
            process_generation=generation,
        )
        if receipt is None:
            return False
        slot = await lock_owned_session_runnable_slot(
            db,
            user_id=receipt.user_id,
            session_id=receipt.session_id,
            ai_instance_id=receipt.ai_instance_id,
            execution_id=receipt.execution_id,
            lease_owner=receipt.lease_owner,
            process_generation=receipt.process_generation,
            owner_epoch=receipt.owner_epoch,
        )
        if slot is None:
            return False

    result = await db.execute(
        update(ExecutionState)
        .where(
            ExecutionState.execution_id == execution_id,
            ExecutionState.status == ExecutionStatus.RUNNING,
            ExecutionState.lease_owner == owner,
            ExecutionState.process_generation == generation,
            or_(
                ExecutionState.lease_expires_at > now_ts,
                ExecutionState.recovery_disposition.is_(None),
            ),
        )
        .values(
            lease_expires_at=now_ts + timedelta(seconds=max(1, int(lease_ttl_seconds))),
            updated_at=now_ts,
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def lock_execution_state_for_owned_lease(
    db: AsyncSession,
    *,
    execution_id: UUID,
    lease_owner: str,
    process_generation: str,
    now: datetime | None = None,
) -> ExecutionState | None:
    """Lock slot first, then the live execution row for the exact bound epoch."""

    owner, generation = normalize_lease_identity(
        lease_owner=lease_owner,
        process_generation=process_generation,
    )
    now_ts = now or datetime.now(UTC)
    scope_result = await db.execute(
        select(
            ExecutionState.user_id,
            ExecutionState.session_id,
            ExecutionState.ai_instance_id,
        ).where(ExecutionState.execution_id == execution_id)
    )
    scope_row = scope_result.one_or_none()
    if scope_row is None:
        return None
    user_id, session_id, ai_instance_id = scope_row
    if session_id is not None:

        receipt = match_bound_session_runnable_slot_receipt(
            user_id=user_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            execution_id=execution_id,
            lease_owner=owner,
            process_generation=generation,
        )
        if receipt is None:
            return None
        slot = await lock_owned_session_runnable_slot(
            db,
            user_id=receipt.user_id,
            session_id=receipt.session_id,
            ai_instance_id=receipt.ai_instance_id,
            execution_id=receipt.execution_id,
            lease_owner=receipt.lease_owner,
            process_generation=receipt.process_generation,
            owner_epoch=receipt.owner_epoch,
        )
        if slot is None:
            return None

    result = await db.execute(
        select(ExecutionState)
        .where(
            ExecutionState.execution_id == execution_id,
            ExecutionState.status == ExecutionStatus.RUNNING,
            ExecutionState.lease_owner == owner,
            ExecutionState.process_generation == generation,
            ExecutionState.lease_expires_at > now_ts,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def release_execution_lease(
    db: AsyncSession,
    *,
    execution_id: UUID,
    lease_owner: str,
    process_generation: str,
) -> bool:
    """Release terminal lease and session slot in one savepoint."""

    owner, generation = normalize_lease_identity(
        lease_owner=lease_owner,
        process_generation=process_generation,
    )

    class _ReleaseDenied(Exception):
        pass

    try:
        async with db.begin_nested():
            scope_result = await db.execute(
                select(
                    ExecutionState.user_id,
                    ExecutionState.session_id,
                    ExecutionState.ai_instance_id,
                ).where(ExecutionState.execution_id == execution_id)
            )
            scope_row = scope_result.one_or_none()
            if scope_row is None:
                return False
            user_id, session_id, ai_instance_id = scope_row
            if session_id is not None:

                receipt = match_bound_session_runnable_slot_receipt(
                    user_id=user_id,
                    session_id=session_id,
                    ai_instance_id=ai_instance_id,
                    execution_id=execution_id,
                    lease_owner=owner,
                    process_generation=generation,
                )
                if receipt is None:
                    return False
                released_slot = await release_session_runnable_slot(
                    db,
                    user_id=receipt.user_id,
                    session_id=receipt.session_id,
                    ai_instance_id=receipt.ai_instance_id,
                    execution_id=receipt.execution_id,
                    lease_owner=receipt.lease_owner,
                    process_generation=receipt.process_generation,
                    owner_epoch=receipt.owner_epoch,
                )
                if not released_slot:
                    return False

            result = await db.execute(
                update(ExecutionState)
                .where(
                    ExecutionState.execution_id == execution_id,
                    ExecutionState.lease_owner == owner,
                    ExecutionState.process_generation == generation,
                    ExecutionState.status.in_(_LEASE_RELEASABLE_STATUSES),
                )
                .values(
                    lease_owner=None,
                    process_generation=None,
                    lease_expires_at=None,
                    updated_at=datetime.now(UTC),
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                raise _ReleaseDenied
            return True
    except _ReleaseDenied:
        return False
