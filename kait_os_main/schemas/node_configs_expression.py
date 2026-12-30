"""Expression schema helpers for graph nodes."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ExpressionSchema(BaseModel):
    """Dry-run 표현식 검증에 사용하는 스키마."""

    available_variables: dict[str, str] = Field(
        default_factory=lambda: {
            "input": "이전 노드의 출력 (linear edge)",
            "user_input": "사용자 최초 입력",
            "step": "현재 스텝 번호",
            "await": "await 의존성 출력 전체 {node_id: output}",
            "await.node_id": "특정 await 의존성 노드의 출력",
        }
    )
    available_nodes: dict[str, Any] = Field(default_factory=dict)
    has_run_cache: bool = True


def create_expression_schema_from_graph(pipeline_graph: dict[str, Any], current_node_id: str) -> ExpressionSchema:
    """현재 노드 기준으로 접근 가능한 표현식 컨텍스트 스키마를 생성합니다."""
    nodes = pipeline_graph.get("nodes", {})
    available_nodes: dict[str, Any] = {}
    for node_id, node_data in nodes.items():
        if node_id == current_node_id:
            continue
        node_name = node_data.get("name") or node_data.get("label") or node_id
        available_nodes[node_id] = f"노드 '{node_name}'의 출력"
    return ExpressionSchema(available_nodes=available_nodes)


__all__ = ["ExpressionSchema", "create_expression_schema_from_graph"]

