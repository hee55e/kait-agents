"""
Selective Edge Metadata Collection

executor.py에서 분리된 SelectiveEdge 메타데이터 수집 로직.
LLM에게 선택지 정보를 제공하기 위해 사용됩니다.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from kait_os_main.core.common.enums import EdgeType
from .factory import EdgeFactory

if TYPE_CHECKING:
    from ..edges.manager import EdgeManager
    from ..execution_context import ExecutionContext

logger = logging.getLogger(__name__)


def collect_selective_metadata(
    edge_manager: EdgeManager,
    ctx: ExecutionContext,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    현재 노드에서 나가는 SelectiveEdge의 메타데이터 수집.

    Args:
        edge_manager: EdgeManager 인스턴스
        ctx: 실행 컨텍스트

    Returns:
        (selective_edge_info, selective_options) 튜플
        - selective_edge_info: 엣지 정보 리스트
        - selective_options: LLM에 전달할 옵션 리스트
    """
    selective_edge_info: list[dict[str, Any]] = []
    selective_options: list[dict[str, Any]] = []

    if not (edge_manager and ctx.current_node_id):
        return selective_edge_info, selective_options

    nodes = ctx.pipeline_graph.get("nodes", {}) if isinstance(ctx.pipeline_graph, dict) else {}
    outgoing_edges = edge_manager.edge_index.get(ctx.current_node_id, [])

    option_registry: dict[str, dict[str, Any]] = {}
    for edge_data in outgoing_edges:
        if edge_data.get("type") != EdgeType.SELECTIVE.value:
            continue

        edge_id = edge_data.get("id")
        edge_obj = None
        if edge_id:
            edge_obj = edge_manager.edge_cache.get(edge_id)

        if edge_obj is None:
            edge_obj = EdgeFactory.create_from_standard(edge_data)
            if edge_obj and edge_id:
                edge_manager.edge_cache[edge_id] = edge_obj

        if not edge_obj:
            continue

        edge_info = getattr(edge_obj, "edge_info", None)
        if edge_info:
            selective_edge_info.append(edge_info)

        routes = getattr(edge_obj, "routes", {})
        for option_name, route_config in routes.items():
            # 두 형식 지원: string 또는 dict
            if isinstance(route_config, str):
                node_id = route_config
                mode = "delegate"
            else:
                node_id = route_config.get("node_id")
                mode = route_config.get("mode", "delegate")

            target_node = nodes.get(node_id, {}) if isinstance(nodes, dict) else {}
            processor_id = target_node.get("processor_id") if isinstance(target_node, dict) else None
            processor = None
            if processor_id:
                processor = ctx.processor_map.get(str(processor_id))

            option_key = option_name.lower() if isinstance(option_name, str) else str(option_name)
            option_registry[option_key] = {
                "option": option_name,
                "mode": mode,
                "node_id": node_id,
                "processor_id": str(processor.processor_id)
                if processor
                else (str(processor_id) if processor_id else None),
                "processor_name": processor.name if processor else target_node.get("name"),
                "description": getattr(processor, "description", None) or target_node.get("description"),
            }

    if option_registry:
        selective_options = list(option_registry.values())

    return selective_edge_info, selective_options
