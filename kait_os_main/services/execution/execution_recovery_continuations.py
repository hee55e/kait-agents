"""Recovery continuation records: lookup, pending listing, and enqueue-retry claims for recovery successors."""

# quality-gate: allow-any because=pure relocation from crud/execution/crud_execution_state.py (2026-09-03); the Any-typed lease/recovery payload boundary is unchanged

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.execution.session_continuation_contract import runnable_execution_filter_expression
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus


async def get_recovery_continuation_for_source(
    db: AsyncSession,
    *,
    source_execution_id: UUID,
) -> ExecutionState | None:
    """Return the single continuation linked to one restart-recovery source."""

    result = await db.execute(
        select(ExecutionState).where(
            ExecutionState.recovery_source_execution_id == source_execution_id
        )
    )
    return result.scalar_one_or_none()


async def list_pending_recovery_continuations(
    db: AsyncSession,
    *,
    limit: int = 100,
) -> list[ExecutionState]:
    """Return committed linked continuations that may have missed queue enqueue."""


    result = await db.execute(
        select(ExecutionState)
        .where(
            ExecutionState.status == ExecutionStatus.PENDING,
            ExecutionState.recovery_source_execution_id.is_not(None),
            runnable_execution_filter_expression(),
        )
        .order_by(ExecutionState.created_at.asc())
        .limit(max(1, int(limit)))
    )
    return list(result.scalars().all())


async def list_recoverable_worker_fact_continuation_enqueue_failures(
    db: AsyncSession,
    *,
    limit: int = 100,
) -> list[ExecutionState]:
    """Return terminal-parent worker_fact continuations stranded by queue failure."""


    result = await db.execute(
        select(ExecutionState)
        .where(
            ExecutionState.input_data["source"].as_string()
            == "worker_fact_terminal_parent_continuation",
            runnable_execution_filter_expression(),
            or_(
                and_(
                    ExecutionState.status == ExecutionStatus.FAILED,
                    ExecutionState.error_info["code"].as_string()
                    == "WORKER_FACT_CONTINUATION_ENQUEUE_FAILED",
                ),
                and_(
                    ExecutionState.status == ExecutionStatus.PENDING,
                    ExecutionState.error_info["code"].as_string()
                    == "WORKER_FACT_CONTINUATION_ENQUEUE_RETRYING",
                ),
            ),
        )
        .order_by(ExecutionState.updated_at.asc(), ExecutionState.created_at.asc())
        .limit(max(1, int(limit)))
    )
    return list(result.scalars().all())


async def claim_recoverable_worker_fact_continuation_retry(
    db: AsyncSession,
    *,
    execution_id: UUID,
    now: datetime | None = None,
) -> bool:
    """Atomically claim one exact recoverable failed continuation for re-enqueue."""


    now_ts = now or datetime.now(UTC)
    result = await db.execute(
        update(ExecutionState)
        .where(
            ExecutionState.execution_id == execution_id,
            ExecutionState.status == ExecutionStatus.FAILED,
            runnable_execution_filter_expression(),
            ExecutionState.input_data["source"].as_string()
            == "worker_fact_terminal_parent_continuation",
            ExecutionState.error_info["code"].as_string()
            == "WORKER_FACT_CONTINUATION_ENQUEUE_FAILED",
        )
        .values(
            status=ExecutionStatus.PENDING,
            retry_count=func.coalesce(ExecutionState.retry_count, 0) + 1,
            error_info={
                "code": "WORKER_FACT_CONTINUATION_ENQUEUE_RETRYING",
                "source": "worker_fact_terminal_parent_continuation",
                "recoverable": True,
                "retry_claimed_at": now_ts.isoformat(),
            },
            updated_at=now_ts,
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def set_pending_recovery_continuation_enqueue_error(
    db: AsyncSession,
    *,
    execution_id: UUID,
    error_info: dict[str, Any] | None,
) -> bool:
    """Keep a linked continuation pending while recording a recoverable enqueue result."""


    result = await db.execute(
        update(ExecutionState)
        .where(
            ExecutionState.execution_id == execution_id,
            ExecutionState.status == ExecutionStatus.PENDING,
            ExecutionState.recovery_source_execution_id.is_not(None),
            runnable_execution_filter_expression(),
        )
        .values(
            error_info=dict(error_info) if isinstance(error_info, dict) else None,
            updated_at=datetime.now(UTC),
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1
