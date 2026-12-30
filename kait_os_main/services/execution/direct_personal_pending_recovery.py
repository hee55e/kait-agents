"""Fail-closed convergence for direct personal admissions stranded in PENDING.

A direct personal request commits its durable execution before the same-request
runner claims it.  If the admitting process dies in that gap, the non-persisted
request handoff is gone and replay would change semantics or duplicate effects.
This module terminalizes only age-bounded direct markers that cannot belong to
the recovery process generation, and races the normal runner through the same
session-runnable control lock.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.db_models.session_runnable_slot import SessionRunnableSlot
from kait_os_main.services.execution.journal_writer import append_execution_event
from kait_os_main.services.execution.liveness_policy import RUNNER_LEASE_TTL_SECONDS
from kait_os_main.services.execution.pipeline_interrupted_contract import (
    build_pipeline_interrupted_payload,
)
from kait_os_main.services.execution.process_identity import ExecutionProcessIdentity
from kait_os_main.services.execution.session_runnable_slot import (
    lock_session_runnable_control_for_enforcement,
)

DIRECT_PERSONAL_INGRESS_KEY = "direct_personal_ingress"
DIRECT_PERSONAL_INGRESS_SCHEMA_V1 = "kait.direct_personal_ingress.v1"
DIRECT_PERSONAL_INGRESS_SCHEMA_V2 = "kait.direct_personal_ingress.v2"
DIRECT_PERSONAL_INGRESS_MODE = "same_request_runner_bridge"
DIRECT_PERSONAL_PENDING_STALE_AFTER_SECONDS = max(
    120,
    RUNNER_LEASE_TTL_SECONDS * 2,
)
DIRECT_PERSONAL_PENDING_RECOVERY_SOURCE = "startup_direct_personal_pending_recovery"
DIRECT_PERSONAL_PENDING_RECOVERY_REASON = "direct_personal_admission_process_lost"
DIRECT_PERSONAL_PENDING_RECOVERY_ERROR_CODE = "DIRECT_PERSONAL_EPHEMERAL_PAYLOAD_LOST"

SessionFactory = Callable[[], Any]
EnqueueExecution = Callable[[str], Awaitable[None]]


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_timestamp(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return _as_utc(parsed)


def build_direct_personal_ingress_marker(
    *,
    process_identity: ExecutionProcessIdentity,
    admitted_at: datetime | None = None,
) -> dict[str, Any]:
    if not isinstance(process_identity, ExecutionProcessIdentity):
        raise TypeError("process_identity must be an ExecutionProcessIdentity")
    admitted_at_ts = _as_utc(admitted_at or datetime.now(UTC))
    assert admitted_at_ts is not None
    return {
        "schema": DIRECT_PERSONAL_INGRESS_SCHEMA_V2,
        "mode": DIRECT_PERSONAL_INGRESS_MODE,
        "admission_lease_owner": process_identity.lease_owner,
        "admission_process_generation": process_identity.process_generation,
        "admitted_at": admitted_at_ts.isoformat(),
    }


def _direct_marker(state: ExecutionState | Any) -> dict[str, Any] | None:
    input_data = getattr(state, "input_data", None)
    if not isinstance(input_data, dict):
        return None
    marker = input_data.get(DIRECT_PERSONAL_INGRESS_KEY)
    if not isinstance(marker, dict):
        return None
    if str(marker.get("mode") or "").strip() != DIRECT_PERSONAL_INGRESS_MODE:
        return None
    if str(marker.get("schema") or "").strip() not in {
        DIRECT_PERSONAL_INGRESS_SCHEMA_V1,
        DIRECT_PERSONAL_INGRESS_SCHEMA_V2,
    }:
        return None
    return marker


def _is_stale_foreign_direct_pending(
    state: ExecutionState | Any,
    *,
    process_generation: str,
    eligible_before: datetime,
) -> bool:
    if str(getattr(state, "status", "") or "").strip().lower() != ExecutionStatus.PENDING:
        return False
    if getattr(state, "recovery_source_execution_id", None) is not None:
        return False
    if any(
        value is not None
        for value in (
            getattr(state, "lease_owner", None),
            getattr(state, "process_generation", None),
            getattr(state, "lease_expires_at", None),
        )
    ):
        return False
    marker = _direct_marker(state)
    if marker is None:
        return False

    created_at = _as_utc(getattr(state, "created_at", None))
    if created_at is None or created_at > eligible_before:
        return False
    admitted_at = _parse_timestamp(marker.get("admitted_at"))
    if admitted_at is not None and admitted_at > eligible_before:
        return False

    marker_generation = str(marker.get("admission_process_generation") or "").strip()
    if marker_generation and marker_generation == str(process_generation).strip():
        return False
    return True


async def list_stale_direct_personal_pending_candidates(
    db: AsyncSession,
    *,
    process_generation: str,
    now: datetime,
    limit: int,
) -> list[ExecutionState]:
    normalized_limit = max(1, int(limit))
    eligible_before = _as_utc(now) - timedelta(
        seconds=DIRECT_PERSONAL_PENDING_STALE_AFTER_SECONDS
    )
    schema_expr = ExecutionState.input_data[DIRECT_PERSONAL_INGRESS_KEY]["schema"].as_string()
    mode_expr = ExecutionState.input_data[DIRECT_PERSONAL_INGRESS_KEY]["mode"].as_string()
    result = await db.execute(
        select(ExecutionState)
        .where(
            ExecutionState.status == ExecutionStatus.PENDING,
            ExecutionState.recovery_source_execution_id.is_(None),
            ExecutionState.lease_owner.is_(None),
            ExecutionState.process_generation.is_(None),
            ExecutionState.lease_expires_at.is_(None),
            ExecutionState.created_at <= eligible_before,
            mode_expr == DIRECT_PERSONAL_INGRESS_MODE,
            schema_expr.in_(
                [
                    DIRECT_PERSONAL_INGRESS_SCHEMA_V1,
                    DIRECT_PERSONAL_INGRESS_SCHEMA_V2,
                ]
            ),
        )
        .order_by(ExecutionState.created_at.asc(), ExecutionState.execution_id.asc())
        .limit(max(normalized_limit, min(1000, normalized_limit * 5)))
    )
    candidates: list[ExecutionState] = []
    for state in result.scalars().all():
        if not _is_stale_foreign_direct_pending(
            state,
            process_generation=process_generation,
            eligible_before=eligible_before,
        ):
            continue
        candidates.append(state)
        if len(candidates) >= normalized_limit:
            break
    return candidates


def _turn_id(state: ExecutionState | Any) -> str | None:
    input_data = getattr(state, "input_data", None)
    metadata = input_data.get("metadata") if isinstance(input_data, dict) else None
    value = metadata.get("turn_id") if isinstance(metadata, dict) else None
    normalized = str(value or "").strip()
    return normalized or None


async def settle_stale_direct_personal_pending_execution(
    db: AsyncSession,
    *,
    execution_id: UUID,
    process_identity: ExecutionProcessIdentity,
    now: datetime,
) -> bool:
    now_ts = _as_utc(now)
    assert now_ts is not None
    eligible_before = now_ts - timedelta(
        seconds=DIRECT_PERSONAL_PENDING_STALE_AFTER_SECONDS
    )

    control = await lock_session_runnable_control_for_enforcement(db)
    if control is None:
        return False

    state_result = await db.execute(
        select(ExecutionState)
        .where(ExecutionState.execution_id == execution_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    state = state_result.scalar_one_or_none()
    if state is None or not _is_stale_foreign_direct_pending(
        state,
        process_generation=process_identity.process_generation,
        eligible_before=eligible_before,
    ):
        return False

    if state.session_id is not None:
        slot_result = await db.execute(
            select(SessionRunnableSlot)
            .where(
                SessionRunnableSlot.user_id == state.user_id,
                SessionRunnableSlot.session_id == state.session_id,
                SessionRunnableSlot.ai_instance_id == state.ai_instance_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        slot = slot_result.scalar_one_or_none()
        if (
            slot is not None
            and getattr(slot, "owner_execution_id", None) is not None
            and UUID(str(slot.owner_execution_id)) == UUID(str(execution_id))
        ):
            return False

    marker = _direct_marker(state) or {}
    error_info = {
        "code": DIRECT_PERSONAL_PENDING_RECOVERY_ERROR_CODE,
        "reason": DIRECT_PERSONAL_PENDING_RECOVERY_REASON,
        "reason_category": "system",
        "message": (
            "The admitting process ended before the direct personal runner claimed "
            "the execution. Non-persisted request data is unavailable, so replay is denied."
        ),
        "source": DIRECT_PERSONAL_PENDING_RECOVERY_SOURCE,
        "terminalized": True,
        "replay_allowed": False,
        "admission_lease_owner": marker.get("admission_lease_owner"),
        "admission_process_generation": marker.get("admission_process_generation"),
        "admitted_at": marker.get("admitted_at"),
        "recovery_process_generation": process_identity.process_generation,
    }
    pipeline_payload = build_pipeline_interrupted_payload(
        status=ExecutionStatus.INTERRUPTED,
        execution_id=str(execution_id),
        error_info=error_info,
        metadata={
            "source": DIRECT_PERSONAL_PENDING_RECOVERY_SOURCE,
            "terminalized": True,
            "replay_allowed": False,
        },
        interrupt_mode="cancel",
        reason=DIRECT_PERSONAL_PENDING_RECOVERY_REASON,
    )
    pipeline_payload["reason_category"] = "system"
    pipeline_payload["terminalized"] = True
    pipeline_payload["replay_allowed"] = False

    common = {
        "execution_id": execution_id,
        "source": DIRECT_PERSONAL_PENDING_RECOVERY_SOURCE,
        "session_id": state.session_id,
        "ai_instance_id": state.ai_instance_id,
        "user_id": state.user_id,
        "turn_id": _turn_id(state),
        "created_at": now_ts,
    }
    await append_execution_event(
        db,
        event_type="pipeline_interrupted",
        data=pipeline_payload,
        idempotency_key=f"direct_pending_crash_loss:pipeline:{execution_id}",
        **common,
    )
    await append_execution_event(
        db,
        event_type="execution_status_changed",
        data={
            "previous_status": ExecutionStatus.PENDING,
            "status": ExecutionStatus.INTERRUPTED,
            "reason": DIRECT_PERSONAL_PENDING_RECOVERY_REASON,
            "reason_category": "system",
            "error_info": error_info,
            "terminalized": True,
            "replay_allowed": False,
        },
        idempotency_key=f"direct_pending_crash_loss:status:{execution_id}",
        **common,
    )

    state.status = ExecutionStatus.INTERRUPTED
    state.completed_at = now_ts
    state.updated_at = now_ts
    state.error_info = error_info
    state.lease_owner = None
    state.process_generation = None
    state.lease_expires_at = None
    await db.flush()

    from kait_os_main.services.execution.terminal_hitl_cleanup import (
        queue_terminal_hitl_cleanup,
    )

    queue_terminal_hitl_cleanup(db, [execution_id])
    return True


async def recover_stale_direct_personal_pending_executions(
    *,
    session_factory: SessionFactory,
    process_identity: ExecutionProcessIdentity,
    now: datetime,
    batch_limit: int,
) -> dict[str, Any]:
    normalized_limit = max(1, int(batch_limit))
    report: dict[str, Any] = {
        "candidate_count": 0,
        "settled_count": 0,
        "skipped_count": 0,
        "settled_execution_ids": [],
        "errors": [],
    }
    async with session_factory() as db:
        candidates = await list_stale_direct_personal_pending_candidates(
            db,
            process_generation=process_identity.process_generation,
            now=now,
            limit=normalized_limit,
        )
        candidate_ids = [UUID(str(state.execution_id)) for state in candidates]
    report["candidate_count"] = len(candidate_ids)

    for execution_id in candidate_ids:
        try:
            async with session_factory() as db:
                settled = await settle_stale_direct_personal_pending_execution(
                    db,
                    execution_id=execution_id,
                    process_identity=process_identity,
                    now=now,
                )
                if settled:
                    await db.commit()
                else:
                    await db.rollback()
        except Exception as exc:
            report["errors"].append(
                {
                    "execution_id": str(execution_id),
                    "error": str(exc) or exc.__class__.__name__,
                }
            )
            continue
        if settled:
            report["settled_count"] += 1
            report["settled_execution_ids"].append(str(execution_id))
        else:
            report["skipped_count"] += 1
    return report


__all__ = [
    "DIRECT_PERSONAL_INGRESS_KEY",
    "DIRECT_PERSONAL_INGRESS_MODE",
    "DIRECT_PERSONAL_INGRESS_SCHEMA_V1",
    "DIRECT_PERSONAL_INGRESS_SCHEMA_V2",
    "DIRECT_PERSONAL_PENDING_RECOVERY_ERROR_CODE",
    "DIRECT_PERSONAL_PENDING_RECOVERY_REASON",
    "DIRECT_PERSONAL_PENDING_RECOVERY_SOURCE",
    "DIRECT_PERSONAL_PENDING_STALE_AFTER_SECONDS",
    "build_direct_personal_ingress_marker",
    "list_stale_direct_personal_pending_candidates",
    "recover_stale_direct_personal_pending_executions",
    "settle_stale_direct_personal_pending_execution",
]
