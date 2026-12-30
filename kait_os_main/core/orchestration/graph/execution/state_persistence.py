"""Saga state helpers for graph parallel execution."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, cast

from .context_types import (
    BranchResult,
    BranchStatus,
    ParallelSagaState,
    SagaBranchRecord,
    SagaStepStatus,
)

logger = logging.getLogger(__name__)

# Run cache key for saga state
SAGA_STATE_KEY = "_saga_parallel_states"


def _ensure_saga_state_bucket(run_cache: dict[str, Any]) -> dict[str, Any]:
    """get or create saga state bucket in run_cache."""
    saga_states = run_cache.get(SAGA_STATE_KEY)
    if not isinstance(saga_states, dict):
        saga_states = cast(dict[str, Any], run_cache.setdefault(SAGA_STATE_KEY, {}))
    return saga_states


# ============================================================================
# Saga Pattern State Management
# ============================================================================


def init_parallel_saga_state(
    run_cache: dict[str, Any],
    group_id: str,
    expected_branches: list[str],
    merge_node: str | None = None,
) -> ParallelSagaState:
    """병렬 실행 시작 시 Saga 상태 초기화

    Args:
        run_cache: 실행 컨텍스트의 run_cache
        group_id: 병렬 그룹 ID
        expected_branches: 예상되는 브랜치 노드 ID 목록
        merge_node: 머지 노드 ID (있는 경우)

    Returns:
        초기화된 ParallelSagaState
    """
    now = datetime.now(UTC).isoformat()

    branch_records = {}
    for i, node_id in enumerate(expected_branches):
        # Consistent branch_id generation: branch_{i}_{node_id} (Must match ParallelExecutor)
        # Or simple unique ID? ParallelExecutor uses "branch_{i}_{node_id}"
        # But here we are independent? 
        # ParallelExecutor creates branch_id as: f"branch_{i}_{node_id}"
        # We must match that format OR ParallelExecutor must pass the ID.
        # Let's standardize on ParallelExecutor's format if possible, checking consistency.
        # But init is called BEFORE ParallelExecutor loop.
        
        # ParallelExecutor logic:
        # for i, node_id in enumerate(node_ids):
        #    branch_id = f"branch_{i}_{node_id}"
        
        branch_id = f"branch_{i}_{node_id}"
        branch_records[branch_id] = SagaBranchRecord(
            branch_id=branch_id,
            node_id=node_id,
            status=SagaStepStatus.PENDING,
            started_at=now,
        )

    saga_state: ParallelSagaState = {
        "group_id": group_id,
        "merge_node": merge_node,
        "expected_branches": expected_branches,
        "branch_records": branch_records,
        "all_completed": False,
        "any_failed": False,
    }

    # run_cache에 저장
    _ensure_saga_state_bucket(run_cache)[group_id] = saga_state

    logger.debug(
        "[Saga] Initialized parallel saga state: group=%s, branches=%s",
        group_id,
        expected_branches,
    )

    return saga_state


def update_branch_saga_status(
    run_cache: dict[str, Any],
    group_id: str,
    node_id: str,
    result: BranchResult,
    branch_id: str | None = None,
) -> ParallelSagaState | None:
    """브랜치 완료 시 Saga 상태 업데이트
    
    Args:
        branch_id: Unique branch ID (optional but recommended for duplicate nodes)
    """
    saga_states = _ensure_saga_state_bucket(run_cache)
    saga_state: ParallelSagaState | None = saga_states.get(group_id)

    if not saga_state:
        logger.warning(
            "[Saga] No saga state found for group %s when updating branch %s (id=%s)",
            group_id,
            node_id,
            branch_id
        )
        return None

    now = datetime.now(UTC).isoformat()
    branch_status = result.get("status", BranchStatus.COMPLETED)

    # BranchStatus를 SagaStepStatus로 매핑
    status_mapping = {
        BranchStatus.COMPLETED: SagaStepStatus.COMPLETED,
        BranchStatus.SUSPENDED: SagaStepStatus.RUNNING,  # Suspended는 아직 실행 중으로 간주
        BranchStatus.FAILED: SagaStepStatus.FAILED,
        BranchStatus.CANCELLED: SagaStepStatus.FAILED,  # Cancelled도 실패로 간주
    }

    # 브랜치 레코드 업데이트
    # 1. Try branch_id (best)
    target_record = None
    if branch_id and branch_id in saga_state["branch_records"]:
         target_record = saga_state["branch_records"][branch_id]
    
    # 2. Try result['branch_id']
    if not target_record:
        res_branch_id = result.get("branch_id")
        if res_branch_id and res_branch_id in saga_state["branch_records"]:
            target_record = saga_state["branch_records"][res_branch_id]
            
    # 3. Fallback to node_id (Legacy support)
    if not target_record:
        if node_id in saga_state["branch_records"]:
             target_record = saga_state["branch_records"][node_id]
        else:
             # Or maybe branch_records are keyed by node_id in old version?
             # Try to find by node_id in values?
             pass

    if target_record:
        target_record["status"] = status_mapping.get(branch_status, SagaStepStatus.COMPLETED)
        target_record["completed_at"] = now
        target_record["output"] = result.get("output")
        if result.get("error"):
            target_record["error"] = result.get("error")
    else:
        logger.warning("[Saga] Branch record not found for node=%s, branch=%s", node_id, branch_id)

    # 전체 상태 업데이트
    records = saga_state["branch_records"].values()
    completed_statuses = {SagaStepStatus.COMPLETED, SagaStepStatus.FAILED, SagaStepStatus.COMPENSATED}
    saga_state["all_completed"] = all(r.get("status") in completed_statuses for r in records)
    saga_state["any_failed"] = any(r.get("status") == SagaStepStatus.FAILED for r in records)

    logger.debug(
        "[Saga] Updated branch %s (id=%s) in group %s: status=%s, all_completed=%s",
        node_id,
        branch_id,
        group_id,
        branch_status,
        saga_state["all_completed"],
    )

    return saga_state


def get_parallel_saga_state(
    run_cache: dict[str, Any],
    group_id: str,
) -> ParallelSagaState | None:
    """병렬 그룹의 Saga 상태 조회

    Args:
        run_cache: 실행 컨텍스트의 run_cache
        group_id: 병렬 그룹 ID

    Returns:
        ParallelSagaState 또는 None
    """
    saga_states = _ensure_saga_state_bucket(run_cache)
    return saga_states.get(group_id)


def check_saga_completion(
    run_cache: dict[str, Any],
    group_id: str,
) -> tuple[bool, bool, list[str]]:
    """Saga 완료 상태 확인

    Args:
        run_cache: 실행 컨텍스트의 run_cache
        group_id: 병렬 그룹 ID

    Returns:
        (all_completed, any_failed, failed_branches) 튜플
    """
    saga_state = get_parallel_saga_state(run_cache, group_id)
    if not saga_state:
        return False, False, []

    failed_branches = [
        node_id
        for node_id, record in saga_state.get("branch_records", {}).items()
        if record.get("status") == SagaStepStatus.FAILED
    ]

    return (
        saga_state.get("all_completed", False),
        saga_state.get("any_failed", False),
        failed_branches,
    )
