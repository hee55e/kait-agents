"""
Convenience graph builders for KAIT SDK.
"""

from __future__ import annotations

from uuid import UUID

from kait_os_main.kait_sdk.builders_graph import GraphBuilder


def create_simple_graph(
    processor_id: UUID | str,
    node_id: str = "main",
    processor_type: str | None = None,
) -> dict:
    """
    단일 프로세서로 구성된 간단한 그래프 생성

    Args:
        processor_id: ProcessorUnit ID
        node_id: 노드 ID (기본값: "main")
        processor_type: Optional processor type metadata for Studio/rendering normalization

    Returns:
        cognitive_pipeline 딕셔너리
    """
    metadata = {"processor_type": processor_type} if processor_type else None
    return GraphBuilder().add_node(node_id, processor_id, metadata=metadata).set_entry_point(node_id).build()


def create_linear_graph(
    processor_ids: list[UUID | str],
    node_prefix: str = "node",
) -> dict:
    """
    여러 프로세서를 선형으로 연결한 그래프 생성

    Args:
        processor_ids: ProcessorUnit ID 리스트
        node_prefix: 노드 ID 접두사

    Returns:
        cognitive_pipeline 딕셔너리
    """
    builder = GraphBuilder()
    node_ids = []
    for i, processor_id in enumerate(processor_ids):
        node_id = f"{node_prefix}_{i}"
        builder.add_node(node_id, processor_id)
        node_ids.append(node_id)

    for i in range(len(node_ids) - 1):
        builder.add_linear_edge(node_ids[i], node_ids[i + 1])

    builder.set_entry_point(node_ids[0])
    return builder.build()
