"""
GraphBuilder implementation for KAIT SDK.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Union
from uuid import UUID

from kait_os_main.kait_sdk.exceptions import GraphValidationError
from kait_os_main.kait_sdk.models import EdgeType

if TYPE_CHECKING:
    from kait_os_main.db_models.cognitive_architecture import ProcessorUnit

logger = logging.getLogger(__name__)


def _normalize_selective_targets(options: list[dict]) -> dict[str, str | dict]:
    """Convert SDK-friendly selective options into canonical `data.targets` mapping."""
    targets: dict[str, str | dict] = {}

    for index, option in enumerate(options or []):
        if not isinstance(option, dict):
            continue

        route_name = str(option.get("id") or option.get("name") or f"route_{index}").strip()
        target_node = str(option.get("target") or option.get("node_id") or "").strip()
        if not route_name or not target_node:
            continue

        route_payload: str | dict = target_node
        mode = str(option.get("mode") or "").strip().lower()
        description = str(option.get("description") or "").strip()
        if mode or description:
            route_payload = {"node_id": target_node}
            if mode:
                route_payload["mode"] = mode
            if description:
                route_payload["description"] = description

        targets[route_name] = route_payload

    return targets


class GraphBuilder:
    """
    그래프 구조를 쉽게 생성하는 빌더

    Examples:
        >>> builder = GraphBuilder()
        >>> builder.add_node("search", processor_id="uuid-1")
        >>> builder.add_node("summarize", processor_id="uuid-2")
        >>> builder.add_linear_edge("search", "summarize")
        >>> builder.set_entry_point("search")
        >>> graph = builder.build()
    """

    def __init__(self):
        """GraphBuilder 초기화"""
        self.nodes: dict[str, dict] = {}
        self.edges: list[dict] = []
        self.entry_node_id: str | None = None

    def add_node(
        self,
        node_id: str,
        processor_id: UUID | str | None = None,
        metadata: dict | None = None,
    ) -> "GraphBuilder":
        """
        노드 추가

        Args:
            node_id: 노드 ID (그래프 내 고유)
            processor_id: ProcessorUnit ID (선택)
            metadata: 추가 메타데이터

        Returns:
            self (체이닝 지원)
        """
        node_data = dict(metadata or {})

        if processor_id:
            node_data["processor_id"] = str(processor_id)
            node_data.setdefault("type", "processor")
        else:
            node_type = str(node_data.get("type") or "").strip()
            if not node_type:
                raise GraphValidationError(
                    "Node requires explicit canonical type when processor_id is omitted. "
                    "Pass metadata={'type': 'note_node'} or provide processor_id."
                )
            if node_type == "processor":
                raise GraphValidationError("Processor node requires processor_id")

        self.nodes[node_id] = node_data

        logger.debug(f"Added node: {node_id}")
        return self

    def add_processor_node(
        self,
        node_id: str,
        processor: Union[UUID, str, "ProcessorUnit"],
        **metadata,
    ) -> "GraphBuilder":
        """
        프로세서 노드 추가 (편의 메서드)

        Args:
            node_id: 노드 ID
            processor: ProcessorUnit 객체 또는 processor_id
            **metadata: 추가 메타데이터

        Returns:
            self (체이닝 지원)
        """
        if hasattr(processor, "processor_id"):
            processor_id = str(processor.processor_id)
        else:
            processor_id = str(processor)

        return self.add_node(node_id, processor_id, metadata)

    def add_edge(
        self,
        edge_type: EdgeType | str,
        source: str,
        target: str | None = None,
        targets: list[str] | dict[str, Any] | None = None,
        **edge_data,
    ) -> "GraphBuilder":
        """
        엣지 추가 (범용 메서드)

        Args:
            edge_type: 엣지 타입 (EdgeType enum 또는 문자열)
            source: 시작 노드 ID
            target: 목적지 노드 ID (단일)
            targets: 목적지 노드 ID들 또는 selective target 매핑
            **edge_data: 엣지별 추가 데이터

        Returns:
            self (체이닝 지원)
        """
        if isinstance(edge_type, EdgeType):
            edge_type = edge_type.value

        edge = {
            "id": f"edge_{len(self.edges)}",
            "source": source,
            "type": edge_type,
            "data": edge_data,
        }

        if target:
            edge["target"] = target
        elif targets:
            edge["data"]["targets"] = targets

        self.edges.append(edge)

        logger.debug(f"Added {edge_type} edge: {source} -> {target or targets}")
        return self

    def add_linear_edge(self, source: str, target: str) -> "GraphBuilder":
        """
        선형 엣지 추가 (단축 메서드)

        Args:
            source: 시작 노드
            target: 목적지 노드

        Returns:
            self (체이닝 지원)
        """
        return self.add_edge(EdgeType.LINEAR, source, target)

    def add_simple_edge(
        self,
        from_node: str,
        to_node: str,
        always: bool = True,
        edge_type: str = "always",
    ) -> "GraphBuilder":
        """
        간편 엣지 추가 (백엔드 형식과 직접 호환)

        Args:
            from_node: 시작 노드
            to_node: 목적지 노드
            always: 항상 실행 여부 (기본값: True)
            edge_type: 엣지 타입 (기본값: "always")

        Returns:
            self (체이닝 지원)
        """
        resolved_type = EdgeType.LINEAR.value if always else str(edge_type).strip().lower()
        if resolved_type != EdgeType.LINEAR.value:
            raise GraphValidationError(
                "add_simple_edge() only supports canonical linear edges. "
                "Use add_edge() for non-linear routing."
            )

        logger.debug("Added simple edge as canonical linear edge: %s -> %s", from_node, to_node)
        return self.add_linear_edge(from_node, to_node)

    def add_conditional_edge(
        self,
        source: str,
        conditions: list[dict],
        default: str,
    ) -> "GraphBuilder":
        """
        조건부 엣지 추가 (단축 메서드)

        Args:
            source: 시작 노드
            conditions: 조건 리스트
                Example: [
                    {
                        "condition": {"field": "output.score", "operator": ">", "value": 0.8},
                        "target": "high_quality_node"
                    }
                ]
            default: 기본 목적지 노드 (조건 미충족 시)

        Returns:
            self (체이닝 지원)
        """
        return self.add_edge(
            EdgeType.CONDITIONAL,
            source,
            conditions=conditions,
            default_node_id=default,
        )

    def add_parallel_edge(
        self,
        source: str,
        targets: list[str],
        merge_node: str | None = None,
    ) -> "GraphBuilder":
        """
        병렬 엣지 추가 (단축 메서드)

        Args:
            source: 시작 노드
            targets: 병렬 실행할 노드들
            merge_node: 병합 노드 (선택)

        Returns:
            self (체이닝 지원)
        """
        edge_data = {"targets": targets}
        if merge_node:
            edge_data["merge_node"] = merge_node

        return self.add_edge(
            EdgeType.PARALLEL,
            source,
            **edge_data,
        )

    def add_cyclic_edge(
        self,
        source: str,
        target: str,
        max_iterations: int = 10,
        condition: dict | None = None,
    ) -> "GraphBuilder":
        """
        순환 엣지 추가 (단축 메서드)

        Args:
            source: 시작 노드
            target: 목적지 노드 (순환 대상)
            max_iterations: 최대 반복 횟수
            condition: 순환 종료 조건

        Returns:
            self (체이닝 지원)
        """
        edge_data = {"max_iterations": max_iterations}
        if condition:
            edge_data["condition"] = condition

        return self.add_edge(
            EdgeType.CYCLIC,
            source,
            target,
            **edge_data,
        )

    def add_selective_edge(
        self,
        source: str,
        options: list[dict],
    ) -> "GraphBuilder":
        """
        선택적 엣지 추가 (단축 메서드)

        LLM이 실행 중 경로를 선택합니다.

        Args:
            source: 시작 노드
            options: 선택 가능한 옵션들
                Example: [
                    {"id": "option_a", "target": "node_a", "description": "고품질 처리"},
                    {"id": "option_b", "target": "node_b", "description": "빠른 처리"}
                ]

        Returns:
            self (체이닝 지원)
        """
        targets = _normalize_selective_targets(options)
        if not targets:
            raise GraphValidationError("Selective edge requires at least one valid option target")

        return self.add_edge(
            EdgeType.SELECTIVE,
            source,
            targets=targets,
        )

    def set_entry_point(self, node_id: str) -> "GraphBuilder":
        """
        그래프 진입점 설정

        Args:
            node_id: 진입점 노드 ID

        Returns:
            self (체이닝 지원)
        """
        self.entry_node_id = node_id
        logger.debug(f"Set entry point: {node_id}")
        return self

    def validate(self) -> bool:
        """
        그래프 유효성 검증

        Returns:
            True if valid

        Raises:
            GraphValidationError: 그래프 구조 오류
        """
        if not self.entry_node_id:
            raise GraphValidationError("Entry point not set. Use set_entry_point()")

        if self.entry_node_id not in self.nodes:
            raise GraphValidationError(f"Entry point '{self.entry_node_id}' not found in nodes")

        all_node_ids = set(self.nodes.keys())

        for node_id, node in self.nodes.items():
            node_type = str(node.get("type") or "").strip()
            if not node_type:
                raise GraphValidationError(f"Node '{node_id}' is missing canonical 'type'")
            if node_type == "processor" and not node.get("processor_id"):
                raise GraphValidationError(f"Processor node '{node_id}' requires processor_id")

        for edge in self.edges:
            source = edge.get("source")
            target = edge.get("target")

            if source and source not in all_node_ids:
                raise GraphValidationError(f"Edge source '{source}' not found in nodes")

            if target and target not in all_node_ids:
                raise GraphValidationError(f"Edge target '{target}' not found in nodes")

            raw_targets = edge.get("data", {}).get("targets", [])
            if isinstance(raw_targets, dict):
                iter_targets = raw_targets.values()
            else:
                iter_targets = raw_targets

            for target in iter_targets:
                if isinstance(target, dict):
                    target = target.get("node_id")
                if target not in all_node_ids:
                    raise GraphValidationError(f"Edge target '{target}' not found in nodes")

            for cond in edge.get("data", {}).get("conditions", []):
                if "target" in cond and cond["target"] not in all_node_ids:
                    raise GraphValidationError(f"Conditional target '{cond['target']}' not found in nodes")

            default_target = edge.get("data", {}).get("default_node_id") or edge.get("data", {}).get("default")
            if default_target and default_target not in all_node_ids:
                raise GraphValidationError(f"Conditional default '{default_target}' not found in nodes")

        logger.debug("Graph validation passed")
        return True

    def build(self) -> dict:
        """
        최종 그래프 JSON 생성

        Returns:
            cognitive_pipeline 형식의 딕셔너리

        Raises:
            GraphValidationError: 그래프 구조 오류
        """
        self.validate()
        graph = {
            "nodes": self.nodes,
            "edges": self.edges,
            "entry_node_id": self.entry_node_id,
        }

        logger.info(f"Built graph with {len(self.nodes)} nodes and {len(self.edges)} edges")
        return graph

    def clear(self) -> "GraphBuilder":
        """
        그래프 초기화

        Returns:
            self (체이닝 지원)
        """
        self.nodes.clear()
        self.edges.clear()
        self.entry_node_id = None
        logger.debug("Graph cleared")
        return self
