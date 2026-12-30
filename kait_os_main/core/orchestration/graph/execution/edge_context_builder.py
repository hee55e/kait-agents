"""
Edge Context Builder

executor.py에서 분리된 엣지 컨텍스트 생성 로직.
엣지 평가 시 필요한 컨텍스트를 구성합니다.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from .context_keys import (
    CYCLE_STATE,
    PIPELINE_RUN_CACHE,
    SELECTED_ROUTE_COMMAND,
    SELECTED_ROUTES,
    SOURCE_NODE_ID,
)

if TYPE_CHECKING:
    from ..execution_context import ExecutionContext

logger = logging.getLogger(__name__)


def build_edge_context(
    ctx: ExecutionContext,
    current_node_id: str,
    step: int,
    processor: Any | None = None,
    source_node_output: Any | None = None,
) -> dict[str, Any]:
    """
    엣지 컨텍스트 생성.

    Args:
        ctx: 실행 컨텍스트
        current_node_id: 현재 노드 ID
        step: 현재 스텝 번호
        processor: 프로세서 객체 (있는 경우)
        source_node_output: 소스 노드 출력 (없으면 자동 조회)

    Returns:
        엣지 컨텍스트 딕셔너리
    """
    # source_node_output이 제공되지 않은 경우 run_cache에서 조회
    # 주의: None 값도 유효한 출력일 수 있으므로, 캐시에 키가 존재하는지 확인
    if source_node_output is None:
        node_outputs = ctx.get_node_outputs()
        if current_node_id in node_outputs:
            source_node_output = node_outputs[current_node_id]
        else:
            source_node_output = ctx.current_input

    edge_context = {
        "output": source_node_output,
        "current_input": ctx.current_input,
        "input_type": ctx.input_type,
        "step": step,
        "accumulated_logs": ctx.accumulated_logs,
        PIPELINE_RUN_CACHE: ctx.cache_dict(),
        SOURCE_NODE_ID: current_node_id,
        # ✅ ctx 추가: AwaitEdge가 의존성 체크를 직접 수행할 수 있도록
        "ctx": ctx,
    }

    # ✅ Preserve cyclic edge state across iterations
    # CyclicEdge stores _cycle_state in context, but edge_context is recreated each time.
    # We need to restore _cycle_state from run_cache so CyclicEdge can track iterations.
    cycle_state = ctx.get_cache(CYCLE_STATE)
    if cycle_state is not None:
        edge_context[CYCLE_STATE] = cycle_state

    # 프로세서가 있는 경우 추가 컨텍스트 정보
    if processor:
        edge_context.update(
            {
                "processor": processor,
                SELECTED_ROUTE_COMMAND: getattr(ctx, "_selected_route_command", None),
                SELECTED_ROUTES: ctx.get_cache(SELECTED_ROUTES, []),
                "pipeline_state": getattr(ctx, "_last_pipeline_state", None),
            }
        )

    return edge_context
