"""
Graph Editor - AI 그래프 편집 모듈

AI 인스턴스의 인지 파이프라인(cognitive_pipeline)을 실시간으로 편집합니다.
SSE 이벤트를 통해 프론트엔드와 실시간 동기화됩니다.

주요 기능:
- 노드 추가/수정/삭제
- 엣지 연결/삭제
- 그래프 조회 (full/summary/mermaid)
- 스키마 호환성 검증 (GraphValidator)
"""

# 로컬 모듈에서 import
from .handler import (
    GraphEditorHandler,
    graph_add_edge,
    graph_add_node,
    graph_check_edge_compatibility,
    graph_get_current,
    graph_get_node_schema,
    graph_remove_edge,
    graph_remove_node,
    graph_search,
    graph_set_entry_node,
    graph_update_node,
)
from .validation import (
    GraphValidator,
    ValidationResult,
)

__all__ = [
    # Handler
    "GraphEditorHandler",
    "graph_add_node",
    "graph_update_node",
    "graph_remove_node",
    "graph_add_edge",
    "graph_remove_edge",
    "graph_get_current",
    "graph_set_entry_node",
    "graph_check_edge_compatibility",
    "graph_get_node_schema",
    "graph_search",
    # Validation
    "GraphValidator",
    "ValidationResult",
]
