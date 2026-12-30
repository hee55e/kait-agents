"""Typed contracts for graph execution context metadata."""

from __future__ import annotations

from enum import Enum
from typing import Any, NotRequired

from typing_extensions import TypedDict

# ============================================================================
# Branch Execution Result Types
# ============================================================================


class BranchStatus(str, Enum):
    """브랜치 실행 상태

    COMPLETED: 정상 종료 (Terminal Node 도달 또는 Merge Node 도달)
    SUSPENDED: 대기 중 (AwaitEdge 의존성 미충족)
    FAILED: 에러 발생
    CANCELLED: 취소됨 (형제 브랜치 실패로 인한 취소)
    """

    COMPLETED = "completed"
    SUSPENDED = "suspended"
    FAILED = "failed"
    CANCELLED = "cancelled"


class BranchResult(TypedDict, total=False):
    """브랜치 실행 결과

    Attributes:
        status: 브랜치 종료 상태
        node_id: 마지막으로 실행된/대기 중인 노드 ID
        output: 브랜치 출력 (COMPLETED인 경우)
        error: 에러 정보 (FAILED인 경우)
        suspended_at: 대기 중인 노드 ID (SUSPENDED인 경우)
        awaiting_sources: 대기 중인 소스 노드 목록 (SUSPENDED인 경우)
        events: 수집된 이벤트 목록
        branch_context: 브랜치 실행 컨텍스트 (실행 완료 후 상태)
        executed_node_ids: 이 브랜치가 새로 완료한 노드 ID 목록
        node_outputs: executed_node_ids에 대응하는 authoritative 출력 snapshot
    """

    status: BranchStatus
    node_id: str
    output: Any
    error: str | None
    suspended_at: str | None
    awaiting_sources: list[str]
    events: list[Any]
    branch_context: Any  # ExecutionContext
    ready_nodes: list[str]  # Await 만족되어 새로 READY된 노드들
    branch_id: str  # Unique branch execution ID
    selected: bool  # Whether this branch contributes to the selected parallel result
    executed_node_ids: list[str]  # Branch-local completion delta; excludes inherited parent state
    node_outputs: dict[str, object]  # Authoritative outputs for executed_node_ids only


class SelectedRouteCommand(TypedDict, total=False):
    """Meta-command payload for route selection tools."""

    node_id: str
    route: str


class RoutingEdgeTraversed(TypedDict):
    """Metadata recorded when a routing/selective edge is traversed."""

    edge_id: str
    edge_type: str
    routing_mode: str | None
    selected_options: list[str]
    targets: list[str]
    edge_data: dict[str, Any]


class SelectiveEdgeTraversed(RoutingEdgeTraversed):
    """Shared traversal metadata shape emitted by selective edges."""


class CyclicEdgeTraversed(TypedDict, total=False):
    """Metadata recorded when a cyclic edge continues traversal."""

    edge_id: str
    iteration: int
    max_iterations: int | None
    targets: list[str]
    next_iteration: NotRequired[int]
    is_self_loop: NotRequired[bool]


class PendingMergeInfo(TypedDict):
    """Metadata stored when parallel branches await a merge."""

    target: str
    sources: list[str]


# ============================================================================
# Saga Pattern State Types
# ============================================================================


class SagaStepStatus(str, Enum):
    """Saga 단계 상태

    PENDING: 아직 시작되지 않음
    RUNNING: 실행 중
    COMPLETED: 성공적으로 완료
    FAILED: 실패
    COMPENSATING: 보상 트랜잭션 실행 중
    COMPENSATED: 보상 완료
    """

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    COMPENSATING = "compensating"
    COMPENSATED = "compensated"


class SagaBranchRecord(TypedDict, total=False):
    """Saga 브랜치 기록

    각 병렬 브랜치의 상태를 추적합니다.
    """

    branch_id: str
    node_id: str
    status: SagaStepStatus
    started_at: str  # ISO 8601 timestamp
    completed_at: str | None
    output: Any
    error: str | None


class ParallelSagaState(TypedDict, total=False):
    """병렬 실행의 Saga 상태

    Attributes:
        group_id: 병렬 그룹 ID
        merge_node: 머지 노드 ID
        expected_branches: 예상 브랜치 목록
        branch_records: 각 브랜치의 상태 기록
        all_completed: 모든 브랜치 완료 여부
        any_failed: 실패한 브랜치 존재 여부
    """

    group_id: str
    merge_node: str | None
    expected_branches: list[str]
    branch_records: dict[str, SagaBranchRecord]
    all_completed: bool
    any_failed: bool
