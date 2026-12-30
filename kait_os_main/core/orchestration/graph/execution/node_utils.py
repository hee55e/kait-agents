"""
Node Execution Utilities

executor.py에서 분리된 노드 실행 관련 유틸리티 함수들.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def get_processor_attr(processor: Any, attr: str, default: Any = None) -> Any:
    """
    프로세서에서 속성을 안전하게 가져오는 유틸리티.

    object와 dict 형태 모두 지원합니다.
    executor.py와 branch_runner.py에서 공통으로 사용됩니다.

    Args:
        processor: ProcessorUnit 객체 또는 딕셔너리
        attr: 가져올 속성 이름
        default: 속성이 없을 때 반환할 기본값

    Returns:
        속성 값 또는 기본값
    """
    if processor is None:
        return default
    if isinstance(processor, dict):
        return processor.get(attr, default)
    return getattr(processor, attr, default)


def filter_already_executed(
    next_nodes: list[str],
    executed_nodes: set[str] | None = None,
) -> list[str]:
    """
    이미 실행된 노드 필터링.

    await 의존성 체크는 AwaitEdge.traverse()에서 수행되므로,
    여기서는 이미 실행된 노드만 제외합니다.

    Args:
        next_nodes: 후보 노드 리스트
        executed_nodes: 이미 실행 완료된 노드 집합

    Returns:
        실행 가능한 노드 리스트
    """
    if not next_nodes:
        return []

    if not executed_nodes:
        return next_nodes

    ready = []
    seen: set[str] = set()
    for node_id in next_nodes:
        if node_id in seen:
            continue
        if node_id in executed_nodes:
            logger.debug("[GraphExecutor] ⏭️ '%s': SKIP (already executed)", node_id)
            continue
        seen.add(node_id)
        ready.append(node_id)

    return ready


def select_next_and_queue_rest(
    next_nodes: list[str],
    await_ready_queue: list[str],
    executed_nodes: set[str],
) -> str | None:
    """
    다음 실행할 노드를 선택하고 나머지는 큐에 추가.

    여러 개의 next_nodes가 있을 때:
    - 첫 번째 노드를 즉시 실행할 노드로 선택
    - 나머지 노드들은 await_ready_queue에 추가하여 나중에 실행

    Args:
        next_nodes: 다음 노드 후보 리스트
        await_ready_queue: 대기 노드 큐 (in-place 수정됨)
        executed_nodes: 이미 실행된 노드 집합 (in-place 수정됨)

    Returns:
        다음 실행할 노드 ID 또는 None
    """
    if not next_nodes:
        # 큐에서 다음 노드 가져오기 (이미 실행된 노드는 스킵)
        while await_ready_queue:
            candidate = await_ready_queue.pop(0)
            if candidate not in executed_nodes:
                # ✅ 실행 시작 전에 executed_nodes에 추가 (재큐잉 방지)
                # 노드가 실행 중일 때 다른 완료 이벤트가 같은 노드를 큐에 추가하지 않도록
                executed_nodes.add(candidate)
                logger.info("[GraphExecutor] Executing node '%s' from await queue (marked as executing)", candidate)
                return candidate
            else:
                logger.debug("[GraphExecutor] Skipping already-executed node '%s' from queue", candidate)
        return None

    # 첫 번째 노드를 선택 (이미 실행된 노드는 스킵)
    selected = None
    remaining_nodes = list(next_nodes)

    while remaining_nodes and selected is None:
        candidate = remaining_nodes.pop(0)
        if candidate not in executed_nodes:
            selected = candidate
            # ✅ 실행 시작 전에 executed_nodes에 추가 (재큐잉 방지)
            executed_nodes.add(selected)
        else:
            logger.debug("[GraphExecutor] Skipping already-executed next node '%s'", candidate)

    # ✅ 나머지 노드들을 큐에 추가 (중복 및 이미 실행된 노드 제외)
    for remaining in remaining_nodes:
        if remaining in executed_nodes:
            logger.debug("[GraphExecutor] Not queueing already-executed node '%s'", remaining)
            continue
        if remaining not in await_ready_queue:
            await_ready_queue.append(remaining)
            logger.info("[GraphExecutor] Queued remaining node '%s' for later execution", remaining)

    return selected
