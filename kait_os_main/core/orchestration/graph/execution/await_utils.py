"""
Await Utilities

executor.py에서 분리된 Await (Pull-based) 실행 관련 유틸리티.
노드 완료 기록 및 await 대기 노드 체크 로직.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..execution_context import ExecutionContext

logger = logging.getLogger(__name__)


async def record_node_completion(
    ctx: ExecutionContext,
    node_id: str,
    output: Any,
    await_ready_queue: list[str],
    executed_nodes: set[str] | None = None,
) -> tuple[list[str], list[Any]]:
    """
    노드 완료 기록 및 await 대기 노드 체크.

    Args:
        ctx: 실행 컨텍스트
        node_id: 완료된 노드 ID
        output: 노드 출력
        await_ready_queue: 실행 준비된 노드를 추가할 큐
        executed_nodes: 이미 실행 완료된 노드 집합 (중복 방지)

    Returns:
        Tuple[새로 ready가 된 노드 리스트, UI 이벤트 리스트]
    """
    # Lazy import to avoid circular dependency
    from ..events import event as evt_factory

    # ✅ 실행 완료된 노드로 기록
    logger.info("[AwaitUtils] record_node_completion: Node '%s' finished. (Already executed: %d)", node_id, len(executed_nodes) if executed_nodes else 0)
    if executed_nodes is not None:
        executed_nodes.add(node_id)

    # 노드 출력 저장
    await ctx.set_node_output(node_id, output)

    # ✅ 이 노드가 await 의존성을 가졌다면 정리 (실행 완료 후)
    # NOTE: 노드 실행 전에 clear하면 get_await_outputs()가 빈 값 반환
    await ctx.clear_await_for_node(node_id)

    # await 대기 중인 노드들에게 알림
    completion_result = await ctx.record_await_completion(node_id, output)
    newly_ready: list[str] = []
    await_events: list[Any] = []

    # AwaitCompletionResult에서 정보 추출
    ready_nodes = completion_result.ready_nodes
    progress_updates = completion_result.progress_updates

    # ✅ UI 이벤트 생성: await_source_received (체크마크용)
    for progress in progress_updates:
        await_events.append(
            evt_factory.await_source_received(
                waiting_node_id=progress.waiting_node_id,
                completed_source_id=progress.completed_source_id,
                received_count=progress.received_count,
                total_count=progress.total_count,
                pending_sources=progress.pending_sources,
            )
        )
        logger.debug(
            "[GraphExecutor] Await: Source '%s' completed for node '%s' (%d/%d)",
            progress.completed_source_id,
            progress.waiting_node_id,
            progress.received_count,
            progress.total_count,
        )

    if ready_nodes:
        logger.info(
            "[GraphExecutor] Await: Node '%s' completion triggered %d ready nodes: %s",
            node_id,
            len(ready_nodes),
            ready_nodes,
        )
        for ready_node in ready_nodes:
            # ✅ 이미 실행된 노드는 스킵
            if executed_nodes and ready_node in executed_nodes:
                logger.debug("[GraphExecutor] Await: Skipping already-executed node '%s'", ready_node)
                continue
            # ✅ 새로 ready가 된 노드 수집 (병렬 실행 대상)
            if ready_node not in await_ready_queue:
                newly_ready.append(ready_node)

                # ✅ UI 이벤트 생성: await_all_ready (모든 소스 완료)
                # 해당 노드의 소스 목록 조회
                await_deps = ctx.get_await_dependencies_dict()
                sources = await_deps.get(ready_node, [node_id])
                await_events.append(
                    evt_factory.await_all_ready(
                        node_id=ready_node,
                        source_count=len(sources),
                        sources=sources,
                    )
                )

    return newly_ready, await_events
