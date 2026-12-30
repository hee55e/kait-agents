"""Shared edge traversal helpers."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from kait_os_main.core.orchestration.graph.signals import INTERRUPT_SIGNAL
from ..events import ExecutionEvent
from ..events import event as evt
from .context_keys import (
    AWAIT_DEPENDENCIES,
    AWAIT_RECEIVED,
    BRANCH_SUSPENSION_REASON,
    AWAITING_SOURCES,
    SUSPENDED_TARGET,
    PARALLEL_EXECUTION_EDGES,
)


@dataclass(frozen=True)
class EdgeTraversalResult:
    """Normalized result of edge traversal evaluation.

    Attributes:
        edge_context: 엣지 평가에 사용된 컨텍스트
        next_nodes: 다음 실행할 노드 ID 목록
        parallel_detected: 병렬 엣지 감지 여부
        is_suspended: await 의존성 미충족으로 대기 상태인지 여부
        suspended_at: 대기 중인 노드 ID (is_suspended=True일 때)
        awaiting_sources: 대기 중인 소스 노드 목록
    """

    edge_context: dict[str, Any]
    next_nodes: list[str]
    parallel_detected: bool
    is_suspended: bool = False
    suspended_at: str | None = None
    awaiting_sources: list[str] = None

    def __post_init__(self):
        # frozen=True이므로 object.__setattr__ 사용
        if self.awaiting_sources is None:
            object.__setattr__(self, "awaiting_sources", [])


async def resolve_next_nodes(
    *,
    edge_manager: Any,
    current_node_id: str,
    edge_context: dict[str, Any],
    mark_parallel: bool = False,
) -> EdgeTraversalResult:
    """Resolve next nodes and optionally mark parallel edges in context.

    IMPORTANT: parallel_detected is based on whether EdgeManager set PARALLEL_EXECUTION_EDGES,
    NOT just on len(next_nodes) > 1. Multiple next nodes can come from:
    - Parallel edges (should trigger parallel execution)
    - Multiple linear edges (should NOT trigger parallel execution)
    - Conditional edges with multiple matches (rare, should NOT trigger parallel)

    EdgeManager.get_next_nodes() correctly sets PARALLEL_EXECUTION_EDGES only when
    a parallel edge is traversed. We trust that signal instead of guessing from node count.

    Returns:
        EdgeTraversalResult with:
        - next_nodes: 다음 실행할 노드 목록
        - parallel_detected: 병렬 엣지 감지 여부
        - is_suspended: await 의존성 미충족으로 대기 상태
        - suspended_at: 대기 중인 타겟 노드 ID
        - awaiting_sources: 아직 완료되지 않은 소스 노드 목록
    """
    if edge_manager is None:
        raise ValueError("EdgeManager is not initialized.")

    next_nodes = await edge_manager.get_next_nodes(current_node_id, edge_context)

    # Check if EdgeManager detected a real parallel edge
    parallel_detected = PARALLEL_EXECUTION_EDGES in edge_context

    # Check for await suspension
    # AwaitEdge.traverse()가 빈 리스트를 반환하면 의존성 미충족
    # edge_context에서 suspension 정보 추출
    is_suspended = False
    suspended_at = None
    awaiting_sources: list[str] = []

    if not next_nodes and BRANCH_SUSPENSION_REASON in edge_context:
        # AwaitEdge가 suspension 신호를 보낸 경우
        is_suspended = True
        suspended_at = edge_context.get(SUSPENDED_TARGET)
        awaiting_sources = edge_context.get(AWAITING_SOURCES, [])

    # ctx가 있으면 await 의존성 상태 확인 가능
    ctx = edge_context.get("ctx")
    if not next_nodes and ctx and not is_suspended:
        # AwaitEdge를 통해 next_nodes가 빈 경우 suspension 체크
        # EdgeManager가 모든 엣지를 순회했지만 결과가 없으면 suspension 가능성
        
        # ✅ FIX: Use explicit fields instead of run_cache keys which are now deprecated/empty
        await_deps = ctx.get_await_dependencies_dict()
        await_received = ctx.await_received

        # 현재 노드에서 나가는 await 엣지의 타겟 노드들 중
        # 의존성이 미충족인 노드가 있는지 확인
        for target_node, sources in await_deps.items():
            received = await_received.get(target_node, {})
            pending = [s for s in sources if s not in received]
            if pending and current_node_id in sources:
                # 현재 노드가 해당 타겟의 소스 중 하나이고 아직 pending이 있음
                is_suspended = True
                suspended_at = target_node
                awaiting_sources = pending
                break

    return EdgeTraversalResult(
        edge_context=edge_context,
        next_nodes=next_nodes,
        parallel_detected=parallel_detected,
        is_suspended=is_suspended,
        suspended_at=suspended_at,
        awaiting_sources=awaiting_sources,
    )


def iter_edge_traversal_events(
    *,
    source_node_id: str,
    next_nodes: Iterable[str],
    emit_visual_event: Callable[[ExecutionEvent], ExecutionEvent | None],
    skip_interrupt: bool = True,
    step: int | None = None,
) -> Iterator[ExecutionEvent]:
    """Yield edge traversal events with optional visual event forwarding."""
    for target_node in next_nodes:
        if not target_node:
            continue
        if skip_interrupt and target_node == INTERRUPT_SIGNAL:
            continue
        event = evt.graph_edge_traversal(source=source_node_id, target=target_node, step=step)
        maybe_event = emit_visual_event(event)
        if maybe_event:
            yield maybe_event
