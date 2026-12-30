"""
CRUD operations for ExecutionState

비동기 그래프 실행 상태를 관리하는 CRUD 함수들
"""

import logging
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.execution.identity_invariants import ensure_execution_identity_metadata
from kait_os_main.core.execution.session_continuation_contract import runnable_execution_filter_expression
from kait_os_main.core.orchestration.graph.execution.context_keys import REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.execution import owner_input_attestation, restart_admission, terminal_hitl_cleanup
from kait_os_main.services.execution.liveness_policy import (
    ACTIVE_EXECUTION_STATUSES,
    is_active_execution_status,
    is_explicit_user_stop,
)
from kait_os_main.services.execution.run_cache_store import (
    PENDING_INPUT_PROJECTION_KEYS,
    prepare_run_cache_for_storage,
)

logger = logging.getLogger(__name__)

# Stop provenance the cancel owner (services/execution/execution_cancel_request.py)
# may merge into a cancelled row's error_info. Anything else is ignored.
_CANCELLATION_PROVENANCE_KEYS: tuple[str, ...] = (
    "stop_actor",
    "stop_reason_text",
    "source",
    "queue_fence_position",
)

async def get_latest_trigger_execution_times(
    db: AsyncSession,
    *,
    ai_instance_id: UUID,
    trigger_ids: set[str],
) -> dict[str, datetime]:
    """Return the latest started/created timestamp for each trigger id."""

    normalized_ids = {str(trigger_id).strip() for trigger_id in trigger_ids if str(trigger_id).strip()}
    if not normalized_ids:
        return {}

    query = (
        select(ExecutionState)
        .where(
            ExecutionState.ai_instance_id == ai_instance_id,
            ExecutionState.input_data["source"].as_string() == "trigger",
            ExecutionState.input_data["trigger_id"].as_string().in_(sorted(normalized_ids)),
        )
        .order_by(ExecutionState.created_at.desc())
    )
    result = await db.execute(query)

    latest_by_trigger_id: dict[str, datetime] = {}
    for state in result.scalars():
        input_data = state.input_data if isinstance(state.input_data, dict) else {}
        trigger_id = str(input_data.get("trigger_id") or "").strip()
        if not trigger_id or trigger_id not in normalized_ids or trigger_id in latest_by_trigger_id:
            continue
        latest_reference = state.started_at or state.created_at
        if latest_reference is None:
            continue
        latest_by_trigger_id[trigger_id] = latest_reference
        if len(latest_by_trigger_id) == len(normalized_ids):
            break

    return latest_by_trigger_id


async def create_execution_state(
    db: AsyncSession,
    execution_id: UUID,
    session_id: UUID | None,
    ai_instance_id: UUID,
    user_id: UUID,
    input_data: dict[str, Any],
    *,
    recovery_source_execution_id: UUID | None = None,
    authenticated_owner_input_admission: Any = None,
    parent_snapshot_session_id: UUID | None = None,
) -> ExecutionState:
    """
    새 실행 상태 생성

    Args:
        db: DB 세션
        execution_id: 실행 ID (미리 생성됨)
        session_id: 채팅 세션 ID (선택)
        ai_instance_id: AI 인스턴스 ID
        user_id: 사용자 ID
        input_data: 원본 요청 데이터

        parent_snapshot_session_id: Parent-session snapshot source locator (write-once)

    Returns:
        생성된 ExecutionState
    """

    owner_epoch = None
    if authenticated_owner_input_admission is not None and session_id is not None:
        from kait_os_main.services.execution.owner_login_offer import OWNER_EPOCH, rotate_owner_intent

        owner_epoch = await rotate_owner_intent(db, user_id=user_id, session_id=session_id, ai_instance_id=ai_instance_id)
    await restart_admission.acquire_execution_state_create_admission(db)

    normalized_input_data = ensure_execution_identity_metadata(
        input_data,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        origin=str((input_data or {}).get("source") or "human_input"),
    )

    if authenticated_owner_input_admission is not None:

        server_owned_state = normalized_input_data.get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY)
        if server_owned_state is None:
            server_owned_state = {}
        elif not isinstance(server_owned_state, dict):
            raise ValueError("Server-owned execution pipeline state must be an object")
        else:
            server_owned_state = dict(server_owned_state)
        if owner_input_attestation.OWNER_INPUT_ATTESTATION_PIPELINE_KEY in server_owned_state:
            raise ValueError("Owner-input attestation already exists in execution input")
        server_owned_state[owner_input_attestation.OWNER_INPUT_ATTESTATION_PIPELINE_KEY] = (
            owner_input_attestation.serialize_authenticated_owner_input_admission(authenticated_owner_input_admission)
        )
        if owner_epoch is not None:
            server_owned_state[OWNER_EPOCH] = owner_epoch
        normalized_input_data[REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY] = server_owned_state

    state = ExecutionState(
        execution_id=execution_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        status=ExecutionStatus.PENDING,

        parent_snapshot_session_id=parent_snapshot_session_id,
        input_data=normalized_input_data,
        run_cache={},
        recovery_source_execution_id=recovery_source_execution_id,
    )

    db.add(state)
    await db.flush()
    await db.refresh(state)

    logger.info(f"[CRUD] Created execution state: {execution_id}")
    return state


async def get_execution_state(
    db: AsyncSession,
    execution_id: UUID,
) -> ExecutionState | None:
    """
    실행 상태 조회

    Args:
        db: DB 세션
        execution_id: 실행 ID

    Returns:
        ExecutionState 또는 None
    """
    result = await db.execute(select(ExecutionState).where(ExecutionState.execution_id == execution_id))
    return result.scalar_one_or_none()


async def get_execution_state_for_user(
    db: AsyncSession,
    execution_id: UUID,
    user_id: UUID,
) -> ExecutionState | None:
    """
    사용자 소유의 실행 상태 조회 (권한 확인용)

    Args:
        db: DB 세션
        execution_id: 실행 ID
        user_id: 사용자 ID

    Returns:
        ExecutionState 또는 None
    """
    result = await db.execute(
        select(ExecutionState).where(
            and_(ExecutionState.execution_id == execution_id, ExecutionState.user_id == user_id)
        )
    )
    return result.scalar_one_or_none()


async def touch_execution_heartbeat(
    db: AsyncSession,
    execution_id: UUID,
) -> bool:
    """활성 실행의 heartbeat(updated_at)만 갱신합니다."""
    state = await get_execution_state(db, execution_id)
    if not state:
        return False
    if not is_active_execution_status(state.status):
        return False

    state.updated_at = datetime.now(UTC)
    await db.flush()
    return True


async def update_execution_status(
    db: AsyncSession,
    execution_id: UUID,
    status: str,
    current_node_id: str | None = None,
    current_step: int | None = None,
    final_output: Any | None = None,
    error_info: dict[str, Any] | None = None,
    error_traceback: str | None = None,
) -> ExecutionState | None:
    """
    실행 상태 업데이트

    Args:
        db: DB 세션
        execution_id: 실행 ID
        status: 새 상태
        current_node_id: 현재 노드 ID
        current_step: 현재 단계
        final_output: 최종 출력 (완료 시)
        error_info: 에러 정보 (실패 시)
        error_traceback: 에러 스택 트레이스 (실패 시)

    Returns:
        업데이트된 ExecutionState 또는 None
    """
    state = await get_execution_state(db, execution_id)
    if not state:
        return None

    if status == ExecutionStatus.RUNNING:
        raise ValueError(
            "RUNNING transitions require claim_execution_lease and a session runnable-slot receipt"
        )

    state.status = status
    state.updated_at = datetime.now(UTC)

    if current_node_id is not None:
        state.current_node_id = current_node_id

    if current_step is not None:
        state.current_step = current_step

    if final_output is not None:
        state.final_output = final_output

    if error_info is not None:
        state.error_info = error_info

    if error_traceback is not None:
        state.error_traceback = error_traceback

    if status == ExecutionStatus.RUNNING and state.started_at is None:
        state.started_at = datetime.now(UTC)

    if status in (ExecutionStatus.COMPLETED, ExecutionStatus.FAILED, ExecutionStatus.TIMEOUT):
        state.completed_at = datetime.now(UTC)

    await db.flush()
    await db.refresh(state)

    logger.debug(f"[CRUD] Updated execution state: {execution_id} -> {status}")

    terminal_hitl_cleanup.queue_terminal_hitl_cleanup_for_state(db, state)
    return state


async def update_execution_progress(
    db: AsyncSession,
    execution_id: UUID,
    *,
    current_node_id: str | None = None,
    current_step: int | None = None,
    total_steps: int | None = None,
    run_cache: dict[str, Any] | None = None,
    status: str | None = None,
    skip_if_terminal: bool = False,
    refresh_after_commit: bool = True,
) -> ExecutionState | None:
    """
    실행 진행 상태 업데이트

    Args:
        db: DB 세션
        execution_id: 실행 ID
        current_node_id: 현재 노드 ID
        current_step: 현재 단계
        total_steps: 전체 단계 수
        run_cache: 실행 중 캐시 데이터
        status: 필요 시 상태 업데이트
        skip_if_terminal: 완료/중단 상태면 업데이트 스킵
    """
    if run_cache is not None:
        result = await db.execute(
            select(ExecutionState).where(ExecutionState.execution_id == execution_id)
            .with_for_update().execution_options(populate_existing=True)
        )
        state = result.scalar_one_or_none()
    else:
        state = await get_execution_state(db, execution_id)
    if not state:
        return None

    if skip_if_terminal and state.status in (
        ExecutionStatus.COMPLETED,
        ExecutionStatus.INTERRUPTED,
        ExecutionStatus.TIMEOUT,
    ):
        return state

    changed = False
    if current_node_id is not None and state.current_node_id != current_node_id:
        state.current_node_id = current_node_id
        changed = True
    if current_step is not None and state.current_step != current_step:
        state.current_step = current_step
        changed = True
    if total_steps is not None and state.total_steps != total_steps:
        state.total_steps = total_steps
        changed = True
    if run_cache is not None:
        from kait_os_main.services.execution.pending_input_runtime_state import (
            build_run_cache_with_pending_input_injections, read_pending_input_projection,
        )

        previous_run_cache = state.run_cache
        pending, revision = read_pending_input_projection(previous_run_cache)
        bulk_cache = {key: value for key, value in run_cache.items() if key not in PENDING_INPUT_PROJECTION_KEYS}
        prepared_run_cache = prepare_run_cache_for_storage(execution_id=execution_id, run_cache=bulk_cache)
        state.run_cache = build_run_cache_with_pending_input_injections(prepared_run_cache, pending, revision=revision)
        changed = True

    if status is not None and state.status != status:
        state.status = status
        changed = True

    if not changed:
        return state


    terminal_hitl_cleanup.queue_terminal_hitl_cleanup_for_state(db, state)
    await db.commit()
    # Captured metadata can outlive this commit; blob retirement needs lifecycle approval.
    if refresh_after_commit:
        await db.refresh(state)

    logger.debug("[CRUD] Updated execution progress: %s", execution_id)
    return state


async def update_execution_session_id(
    db: AsyncSession,
    execution_id: UUID,
    session_id: UUID,
    *,
    expected_user_id: UUID | None = None,
    expected_ai_instance_id: UUID | None = None,
) -> ExecutionState | None:
    """
    실행 상태에 세션 ID를 기록합니다.

    첫 턴에서 session_id가 생성되는 경우(요청에 session_id가 없을 때)
    실행 상태에 즉시 반영하여 SSE 구독자가 세션을 놓치지 않게 합니다.
    """
    owner_predicates = [ExecutionState.execution_id == execution_id]
    if expected_user_id is not None:
        owner_predicates.append(ExecutionState.user_id == expected_user_id)
    if expected_ai_instance_id is not None:
        owner_predicates.append(ExecutionState.ai_instance_id == expected_ai_instance_id)

    result = await db.execute(
        update(ExecutionState)
        .where(
            *owner_predicates,
            ExecutionState.session_id.is_(None),
        )
        .values(
            session_id=session_id,
            updated_at=datetime.now(UTC),
        )
        .execution_options(synchronize_session=False)
    )
    state_result = await db.execute(
        select(ExecutionState)
        .where(ExecutionState.execution_id == execution_id)
        .execution_options(populate_existing=True)
    )
    state = state_result.scalar_one_or_none()
    if state is None:
        return None
    if expected_user_id is not None and state.user_id != expected_user_id:
        raise ValueError("ExecutionState user_id does not match personal-session owner")
    if expected_ai_instance_id is not None and state.ai_instance_id != expected_ai_instance_id:
        raise ValueError("ExecutionState ai_instance_id does not match personal-session owner")
    if state.session_id != session_id:
        raise ValueError("ExecutionState session_id is already bound to a different session")

    if result.rowcount:
        logger.debug("[CRUD] Updated execution session_id: %s -> %s", execution_id, session_id)
    return state


async def get_user_executions(
    db: AsyncSession,
    user_id: UUID,
    limit: int = 20,
    status_filter: list[str] | None = None,
) -> list[ExecutionState]:
    """
    사용자의 실행 목록 조회

    Args:
        db: DB 세션
        user_id: 사용자 ID
        limit: 최대 개수
        status_filter: 상태 필터 (선택)

    Returns:
        ExecutionState 리스트
    """
    query = select(ExecutionState).where(ExecutionState.user_id == user_id)

    if status_filter:
        query = query.where(ExecutionState.status.in_(status_filter))

    query = query.order_by(ExecutionState.created_at.desc()).limit(limit)

    result = await db.execute(query)
    return list(result.scalars().all())


async def get_ai_instance_executions(
    db: AsyncSession,
    ai_instance_id: UUID,
    user_id: UUID,
    limit: int = 20,
) -> list[ExecutionState]:
    """
    AI 인스턴스의 실행 목록 조회

    Args:
        db: DB 세션
        ai_instance_id: AI 인스턴스 ID
        user_id: 사용자 ID (권한 확인)
        limit: 최대 개수

    Returns:
        ExecutionState 리스트
    """
    result = await db.execute(
        select(ExecutionState)
        .where(and_(ExecutionState.ai_instance_id == ai_instance_id, ExecutionState.user_id == user_id))
        .order_by(ExecutionState.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def get_active_executions(
    db: AsyncSession,
    user_id: UUID | None = None,
    ai_instance_id: UUID | None = None,
) -> list[ExecutionState]:
    """
    활성 실행 목록 조회 (pending 또는 running)

    Args:
        db: DB 세션
        user_id: 사용자 ID (선택, 지정 시 해당 사용자만)

    Returns:
        ExecutionState 리스트
    """

    query = select(ExecutionState).where(
        ExecutionState.status.in_(list(ACTIVE_EXECUTION_STATUSES)),
        runnable_execution_filter_expression(),
    )

    if user_id:
        query = query.where(ExecutionState.user_id == user_id)
    if ai_instance_id:
        query = query.where(ExecutionState.ai_instance_id == ai_instance_id)

    query = query.order_by(ExecutionState.created_at.asc())

    result = await db.execute(query)
    return list(result.scalars().all())


async def get_active_trigger_executions(
    db: AsyncSession,
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    trigger_id: str,
) -> list[ExecutionState]:
    """특정 AI/트리거의 활성 실행 목록 조회 (pending 또는 running)."""

    normalized_trigger_id = str(trigger_id or "").strip()
    if not normalized_trigger_id:
        return []


    result = await db.execute(
        select(ExecutionState)
        .where(
            and_(
                ExecutionState.user_id == user_id,
                ExecutionState.ai_instance_id == ai_instance_id,
                ExecutionState.status.in_(list(ACTIVE_EXECUTION_STATUSES)),
                runnable_execution_filter_expression(),
                ExecutionState.input_data["source"].as_string() == "trigger",
                ExecutionState.input_data["trigger_id"].as_string() == normalized_trigger_id,
            )
        )
        .order_by(ExecutionState.created_at.asc())
    )
    return list(result.scalars().all())


async def get_active_executions_for_session(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
) -> list[ExecutionState]:
    """
    특정 세션의 활성 실행 목록 조회 (pending 또는 running)

    Args:
        db: DB 세션
        session_id: 채팅 세션 ID
        user_id: 사용자 ID (권한 확인)

    Returns:
        ExecutionState 리스트
    """

    result = await db.execute(
        select(ExecutionState)
        .where(
            and_(
                ExecutionState.session_id == session_id,
                ExecutionState.user_id == user_id,
                ExecutionState.status.in_(list(ACTIVE_EXECUTION_STATUSES)),
                runnable_execution_filter_expression(),
            )
        )
        .order_by(ExecutionState.created_at.asc())
    )
    return list(result.scalars().all())


async def get_latest_execution_for_session(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
    ai_instance_id: UUID | None = None,
) -> ExecutionState | None:
    """The newest turn of one session (any status), optionally of one AI.

    Newest by creation, the same ordering the subagent worker view uses for its
    latest turn. Used by the "may an AI restart this worker session" gates.
    Only a row that ran (or was admitted to run) is a turn of the session:

    * A queued follow-up that failed to launch is recorded as a FAILED
      delegation ticket that never ran (``metadata.delegation.queue_launch_failure``,
      see services/execution/delegation_queue.py).
    * A session continuation that was never admitted -- still ``deferred``
      behind a running turn, an admission ``candidate``, or ``suppressed``
      (terminalized without running) by the drain after an explicit stop or a
      HITL park of the turn it waited behind -- is not a turn either. Same
      admission filter as :func:`get_active_executions_for_session`
      (``runnable_execution_filter_expression``). A suppressed sibling is
      created before that terminal, so it would otherwise read as newer than
      the turn that actually decides the session (e.g. a HITL approval wait
      would read as a stop).

    Both are skipped, so neither can hide nor lift a stop or an approval wait.
    """

    conditions = [
        ExecutionState.session_id == session_id,
        ExecutionState.user_id == user_id,
        ExecutionState.input_data["metadata"]["delegation"]["queue_launch_failure"].as_string().is_(None),
        runnable_execution_filter_expression(),
    ]
    if ai_instance_id is not None:
        conditions.append(ExecutionState.ai_instance_id == ai_instance_id)
    result = await db.execute(
        select(ExecutionState)
        .where(and_(*conditions))
        .order_by(ExecutionState.created_at.desc(), ExecutionState.execution_id.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def _release_owned_session_runnable_slot_for_cancelled_execution(
    db: AsyncSession,
    *,
    execution_id: UUID,
    user_id: UUID,
    session_id: UUID | None,
    ai_instance_id: UUID | None,
    now: datetime,
) -> bool:
    """Release the session runnable slot this cancelled RUNNING execution owned.

    Only the exact owner receipt (state=owned, owner_execution_id=execution_id)
    is released; a vacant slot, another execution's slot, or a quarantined slot
    is left untouched.
    """

    if session_id is None or ai_instance_id is None:
        return False
    from kait_os_main.services.execution.session_runnable_slot import (
        lock_session_runnable_slot_owner_receipt,
        release_session_runnable_slot,
    )

    receipt = await lock_session_runnable_slot_owner_receipt(
        db,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=execution_id,
    )
    if receipt is None:
        return False
    return await release_session_runnable_slot(
        db,
        user_id=receipt.user_id,
        session_id=receipt.session_id,
        ai_instance_id=receipt.ai_instance_id,
        execution_id=receipt.execution_id,
        lease_owner=receipt.lease_owner,
        process_generation=receipt.process_generation,
        owner_epoch=receipt.owner_epoch,
        now=now,
    )


async def cancel_execution(
    db: AsyncSession,
    execution_id: UUID,
    user_id: UUID,
    *,
    reason: str | None = None,
    reason_category: str | None = "cancel",
    message: str | None = None,
    provenance: Mapping[str, Any] | None = None,
    allowed_statuses: Iterable[str] | None = None,
) -> bool:
    """
    실행 취소 (pending/running 상태에서만 가능)

    Args:
        db: DB 세션
        execution_id: 실행 ID
        user_id: 사용자 ID (권한 확인)
        reason: 취소 원인 식별자/설명
        reason_category: 취소 분류 (기본값: cancel)
        message: 선택적 사람용 설명
        provenance: 수락된 멈춤의 출처(``stop_actor``/``stop_reason_text``/
            ``source``/``queue_fence_position``만 반영). ``stop_actor``가 있으면
            오너든 AI든 수락된 멈춤이므로 ``explicit_user_action=True``로 기록한다.
        allowed_statuses: scope mutex를 잡은 뒤 다시 읽은 상태가 이 집합일 때만
            종료한다(기본값: pending/running). 공용 취소 오너는 PENDING만 넘겨,
            그 사이 워커가 RUNNING으로 가져간 행을 선종료하지 않는다.

    Returns:
        취소 성공 여부
    """
    state = await get_execution_state_for_user(db, execution_id, user_id)

    if not state:
        return False

    # Session continuation admission, direct cancellation, and deferred-sibling
    # settlement must acquire their shared scope mutex before mutating any
    # execution/cohort row. Acquiring it after flushing the target row creates
    # the inverse PostgreSQL lock order (execution row -> advisory lock) versus
    # admission (advisory lock -> execution row), which can deadlock.
    state_session_id = getattr(state, "session_id", None)
    state_ai_instance_id = getattr(state, "ai_instance_id", None)
    if state_session_id is not None and state_ai_instance_id is not None:
        from kait_os_main.services.execution.session_continuation_admission import (
            lock_session_continuation_scope,
        )

        await lock_session_continuation_scope(
            db,
            user_id=user_id,
            session_id=state_session_id,
            ai_instance_id=state_ai_instance_id,
        )
        # The row may have changed while this transaction waited for the scope
        # mutex. Reload it only after the mutex is owned, before deciding whether
        # cancellation is still admissible or applying any terminal mutation.
        await db.refresh(state)

    admissible_statuses = (
        tuple(allowed_statuses)
        if allowed_statuses is not None
        else (ExecutionStatus.PENDING, ExecutionStatus.RUNNING)
    )
    if state.status not in admissible_statuses:
        logger.warning(f"[CRUD] Cannot cancel execution {execution_id}: status={state.status}")
        return False

    normalized_reason = str(reason or "").strip() or "user_cancelled"
    normalized_reason_category = str(reason_category or "").strip().lower() or "cancel"
    normalized_message = str(message or "").strip() or None


    now_ts = datetime.now(UTC)
    cancellation_info = {
        "reason": normalized_reason,
        "reason_category": normalized_reason_category,
        **({"message": normalized_message} if normalized_message else {}),
    }
    accepted_provenance = {
        key: provenance[key]
        for key in _CANCELLATION_PROVENANCE_KEYS
        if isinstance(provenance, Mapping) and provenance.get(key) is not None
    }
    cancellation_info.update(accepted_provenance)
    if isinstance(accepted_provenance.get("stop_actor"), Mapping):
        # An accepted stop (Owner or delegating AI) is never auto-continued;
        # the recorded actor only decides whether an AI may restart the work.
        cancellation_info["explicit_user_action"] = True
    else:
        cancellation_info["explicit_user_action"] = is_explicit_user_stop(cancellation_info)

    # Compare-and-set terminal write. The re-read above is a plain SELECT and the
    # worker lease claim does not take the scope mutex, so a PENDING -> RUNNING
    # claim can still commit between that read and this write (and a session-less
    # execution is never re-read at all). Guarding the UPDATE on the admissible
    # statuses makes the decision atomic in the database: a row the worker took
    # in that window is left running (rowcount 0) instead of being pre-terminated.
    # Terminalization must release the lease triplet: a terminal row that keeps
    # a foreign lease can never be claimed again by any later process
    # generation (claim requires lease NULL or exact owner match), which makes
    # the execution permanently unrecoverable.
    previous_status = state.status
    await db.flush()
    terminal_write = await db.execute(
        update(ExecutionState)
        .where(
            ExecutionState.execution_id == state.execution_id,
            ExecutionState.user_id == user_id,
            ExecutionState.status.in_([str(status) for status in admissible_statuses]),
        )
        .values(
            status=ExecutionStatus.INTERRUPTED,
            updated_at=now_ts,
            completed_at=now_ts,
            error_info=cancellation_info,
            lease_owner=None,
            process_generation=None,
            lease_expires_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    # Load the stored row either way so callers never act on a stale status.
    await db.refresh(state)
    if int(getattr(terminal_write, "rowcount", 0) or 0) != 1:
        logger.warning(
            f"[CRUD] Cannot cancel execution {execution_id}: status changed to {state.status} before the terminal write"
        )
        return False
    if previous_status == ExecutionStatus.RUNNING:
        # A RUNNING row owns at most one session runnable slot (acquired
        # atomically with its lease claim). This terminal write clears the lease
        # triplet without going through the runner's terminalization owner, so
        # the slot must be released here: a terminal row that keeps the slot
        # leaves the session permanently unable to admit another execution.
        await _release_owned_session_runnable_slot_for_cancelled_execution(
            db,
            execution_id=state.execution_id,
            user_id=user_id,
            session_id=getattr(state, "session_id", None),
            ai_instance_id=getattr(state, "ai_instance_id", None),
            now=now_ts,
        )
    if cancellation_info["explicit_user_action"]:
        from kait_os_main.services.execution.delegation_evidence_cohort import (
            is_evidence_cohort_synthesis_input,
            mark_evidence_cohort_synthesis_cancelled_by_user,
        )
        from kait_os_main.services.execution.session_continuation_admission import (
            suppress_deferred_session_continuations,
        )

        if is_evidence_cohort_synthesis_input(state.input_data):
            settled = await mark_evidence_cohort_synthesis_cancelled_by_user(
                db=db,
                synthesis_execution_id=execution_id,
                cancelled_at=now_ts,
            )
            if not settled:
                raise RuntimeError(
                    "cancelled evidence cohort synthesis could not settle its claimed cohort"
                )
        await suppress_deferred_session_continuations(
            db,
            terminal_state=state,
            now=now_ts,
        )

    terminal_hitl_cleanup.queue_terminal_hitl_cleanup(db, [execution_id])
    logger.info(
        "[CRUD] Cancelled execution: %s (reason=%s, reason_category=%s)",
        execution_id,
        normalized_reason,
        normalized_reason_category,
    )
    return True
