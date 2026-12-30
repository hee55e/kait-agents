"""
Cyclic Edge Utilities

executor.py에서 분리된 Cyclic 엣지 관련 유틸리티.
루프 실행 시 노드 재실행을 허용하기 위한 상태 리셋 로직.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from .context_keys import (
    AWAIT_RECEIVED,
    NODE_OUTPUTS,
    PARALLEL_RESULTS,
    PENDING_MERGE,
    SELECTED_ROUTES,
)

if TYPE_CHECKING:
    from ..execution_context import ExecutionContext

logger = logging.getLogger(__name__)


def allow_cyclic_revisit(
    ctx: ExecutionContext,
    executed_nodes: set[str],
    cyclic_info: dict[str, Any],
) -> set[str]:
    """
    Cyclic 엣지가 계속될 때 루프 타겟 노드들의 재실행을 허용.

    Args:
        ctx: 실행 컨텍스트
        executed_nodes: 실행 완료된 노드 집합 (in-place 수정됨)
        cyclic_info: Cyclic 엣지 정보 딕셔너리

    Returns:
        리셋된 노드 ID 집합
    """
    if not executed_nodes or not cyclic_info:
        return set()

    targets = cyclic_info.get("targets") or []
    if not targets:
        return set()

    is_self_loop = bool(cyclic_info.get("is_self_loop"))
    if is_self_loop:
        nodes_to_reset = set(targets)
        for target in targets:
            executed_nodes.discard(target)
        logger.info(
            "[GraphExecutor] Cyclic loop (self-loop) allows re-run for targets=%s",
            targets,
        )
    else:
        nodes_to_reset = set(executed_nodes)
        executed_nodes.clear()
        logger.info(
            "[GraphExecutor] Cyclic loop allows re-run; executed_nodes reset for targets=%s",
            targets,
        )

    # NODE_OUTPUTS에서 리셋된 노드의 출력 제거
    node_outputs = ctx.get_cache(NODE_OUTPUTS, {})
    if isinstance(node_outputs, dict):
        for node_id in nodes_to_reset:
            node_outputs.pop(node_id, None)
        ctx.set_cache(NODE_OUTPUTS, node_outputs)

    # 병렬 실행 관련 캐시 클리어
    for key in (PARALLEL_RESULTS, PENDING_MERGE, SELECTED_ROUTES):
        ctx.delete_cache(key)

    # Await progress는 live field가 authority다. Waiting node 자체가 재실행되거나
    # reset source가 다시 실행되면 prior-cycle 수신값을 제거하고 cache mirror를 맞춘다.
    await_received = ctx.await_received
    if isinstance(await_received, dict):
        for waiting_node in list(await_received):
            if waiting_node in nodes_to_reset:
                await_received.pop(waiting_node, None)
                continue

            received_sources = await_received.get(waiting_node)
            if not isinstance(received_sources, dict):
                continue
            for source_node in nodes_to_reset:
                received_sources.pop(source_node, None)
            if not received_sources:
                await_received.pop(waiting_node, None)

        ctx.await_received = await_received
        ctx.set_cache(AWAIT_RECEIVED, await_received)

    return nodes_to_reset
