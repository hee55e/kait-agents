# 파일명: core/orchestration/graph/analyzer.py
"""
GraphAnalyzer - 그래프 경로 분석 및 탐색을 담당
노드 순회, 프로세서 카운팅, 경로 추출 등
"""

import logging
from collections import deque
from typing import Any, Iterable, Literal

from kait_os_main.core.common.enums import NodeType
from kait_os_main.core.config import Config
from kait_os_main.core.common.node_types import canonical_graph_node_type

from .edges.target_resolution import resolve_edge_targets

logger = logging.getLogger(__name__)


class GraphAnalyzer:
    """
    그래프 경로 분석 및 탐색을 담당하는 클래스

    주요 책임:
    1. 실행 경로의 프로세서 수 계산
    2. 실행 경로의 프로세서 이름 추출
    3. 시작 노드 찾기 (InputGate 처리)
    4. 경로 유효성 검증
    """

    def __init__(self, graph: dict[str, Any], processor_map: dict[str, Any] = None):
        """
        Args:
            graph: 파이프라인 그래프 구조
            processor_map: 프로세서 ID -> ProcessorUnit 매핑 (선택)
        """
        self.graph = graph
        self.nodes = graph.get("nodes", {})
        self.edges = graph.get("edges", [])
        self.processor_map = processor_map or {}

        # Build edge index for quick lookup
        self.edge_index = self._build_edge_index()

    def _build_edge_index(self) -> dict[str, list[str]]:
        """Build an index of source -> targets from edges array"""
        index = {}

        if self.edges:
            logger.debug(f"[GraphAnalyzer] Building index from {len(self.edges)} edges")
            for edge in self.edges:
                source = edge.get("source") or edge.get("from")
                if not isinstance(source, str) or not source:
                    continue

                targets = resolve_edge_targets(edge)
                if not targets:
                    continue

                if source not in index:
                    index[source] = []

                for target in targets:
                    if target not in index[source]:
                        index[source].append(target)

        return index

    def _iter_linear_node_ids(self, start_node_id: str, max_iterations: int | None = None) -> list[str]:
        if not start_node_id or not self.nodes:
            return []

        if max_iterations is None:
            max_iterations = Config.PIPELINE_CYCLE_DETECTION_LIMIT

        node_ids: list[str] = []
        visited: set[str] = set()
        current_id = start_node_id

        while current_id and current_id not in visited:
            visited.add(current_id)
            node_ids.append(current_id)

            next_nodes = self.edge_index.get(current_id, [])
            current_id = next_nodes[0] if next_nodes else None

            if len(visited) > max_iterations:
                logger.warning(f"[GraphAnalyzer] Cycle detection limit reached at {max_iterations}")
                break

        return node_ids

    def _iter_path_node_ids(
        self,
        start_node_id: str,
        max_iterations: int | None = None,
        *,
        traversal: Literal["linear", "reachable"] = "linear",
    ) -> list[str]:
        if traversal == "reachable":
            return self._collect_reachable_node_ids(start_node_id, max_iterations=max_iterations)
        if traversal == "linear":
            return self._iter_linear_node_ids(start_node_id, max_iterations=max_iterations)

        raise ValueError(f"Unsupported traversal mode: {traversal}")

    def _collect_reachable_node_ids(self, start_node_id: str, max_iterations: int | None = None) -> list[str]:
        """Collect reachable node IDs from start in BFS order."""
        if not start_node_id or not self.nodes:
            return []

        if max_iterations is None:
            max_iterations = Config.PIPELINE_CYCLE_DETECTION_LIMIT

        queue: deque[str] = deque([start_node_id])
        reachable: list[str] = []
        visited: set[str] = set()

        while queue and len(visited) < max_iterations:
            current_id = queue.popleft()
            if current_id in visited:
                continue

            visited.add(current_id)
            reachable.append(current_id)

            for target_id in self.edge_index.get(current_id, ()):
                if target_id and target_id not in visited:
                    queue.append(target_id)

        if len(visited) >= max_iterations:
            logger.warning("[GraphAnalyzer] Cycle/limit reached at %s during reachability walk", max_iterations)

        return reachable

    def get_node_ids_in_path(
        self,
        start_node_id: str,
        max_iterations: int | None = None,
        *,
        traversal: Literal["linear", "reachable"] = "linear",
    ) -> list[str]:
        """
        실행 경로에 사용되는 노드 ID 목록 반환.

        Args:
            start_node_id: 시작 노드 ID
            max_iterations: 최대 순회 횟수 (순환 방지)
            traversal: "linear" 또는 "reachable"

        Returns:
            노드 ID 리스트
        """
        return self._iter_path_node_ids(start_node_id, max_iterations=max_iterations, traversal=traversal)

    def get_tool_names_from_node_ids(self, node_ids: Iterable[str]) -> set[str]:
        """Collect tool names referenced by the given node IDs."""
        tool_names: set[str] = set()
        if not self.nodes:
            return tool_names

        for node_id in node_ids:
            node = self.nodes.get(node_id)
            if not isinstance(node, dict):
                continue

            if canonical_graph_node_type(node) != "tool_node":
                continue

            tool_name = node.get("tool_name")
            if not tool_name:
                config = node.get("config")
                if isinstance(config, dict):
                    tool_name = config.get("tool_name") or config.get("toolName")

            if not tool_name:
                tool_name = node.get("toolName")

            if isinstance(tool_name, str):
                candidate = tool_name.strip()
                if candidate:
                    tool_names.add(candidate)

        return tool_names

    def get_tool_names_in_path(
        self,
        start_node_id: str,
        max_iterations: int | None = None,
        *,
        traversal: Literal["linear", "reachable"] = "linear",
    ) -> set[str]:
        if not start_node_id or not self.nodes:
            return set()

        node_ids = self.get_node_ids_in_path(start_node_id, max_iterations=max_iterations, traversal=traversal)
        if not node_ids:
            return set()

        return self.get_tool_names_from_node_ids(node_ids)

    def count_processors_in_path(
        self,
        start_node_id: str,
        max_iterations: int = None,
        *,
        traversal: Literal["linear", "reachable"] = "linear",
    ) -> int:
        """
        실행 경로에 있는 프로세서 수를 계산

        Args:
            start_node_id: 시작 노드 ID
            max_iterations: 최대 순회 횟수 (순환 방지)

        Returns:
            경로상의 프로세서 개수
        """
        node_ids = self.get_node_ids_in_path(start_node_id, max_iterations=max_iterations, traversal=traversal)
        if not node_ids:
            return 0

        count = 0
        for node_id in node_ids:
            node = self.nodes.get(node_id)
            if not node:
                continue

            node_type = (node.get("type", "")).lower()
            if node.get("processor_id") or self._is_executable_node(node_type):
                count += 1

        logger.debug(f"[GraphAnalyzer] Counted {count} processors in path from {start_node_id}")
        return count

    @staticmethod
    def _is_executable_node(node_type: str) -> bool:
        """
        Graph-Only 실행 가능 노드인지 확인

        Args:
            node_type: 노드 타입 (llm_node, tool_node, script_node 등)

        Returns:
            실행 가능 여부
        """
        # 모든 KAIT 노드 타입을 실행 가능으로 인식
        # _node 접미사 있는 버전과 없는 버전 모두 지원
        executable_types = {
            # Core nodes
            NodeType.LLM.value,
            "llm_node",
            NodeType.TOOL.value,
            "tool_node",
            NodeType.SCRIPT.value,
            "script_node",
            # Logic nodes
            NodeType.INPUT.value,
            "input_node",
            NodeType.HITL.value,
            "hitl_node",
            NodeType.MERGE.value,
            "merge_node",
            NodeType.API.value,
            "api_node",
            NodeType.SUBGRAPH.value,
            "subgraph_node",
            # Processor reference
            "processor",
            "processor_node",
            # Decoration
            NodeType.NOTE.value,
            "note_node",
        }
        return node_type in executable_types

    def get_processors_in_path(
        self,
        start_node_id: str,
        max_iterations: int = None,
        *,
        traversal: Literal["linear", "reachable"] = "linear",
    ) -> list[str]:
        """
        실행 경로에 있는 프로세서 이름 리스트 반환

        Args:
            start_node_id: 시작 노드 ID
            max_iterations: 최대 순회 횟수 (순환 방지)

        Returns:
            프로세서 이름 리스트
        """
        if not start_node_id or not self.nodes:
            return []

        node_ids = self.get_node_ids_in_path(start_node_id, max_iterations=max_iterations, traversal=traversal)
        if not node_ids:
            return []

        processor_names: list[str] = []
        for current_id in node_ids:
            node = self.nodes.get(current_id)
            if not node:
                continue

            processor_id = node.get("processor_id")
            if not processor_id:
                continue

            if self.processor_map:
                proc = self.processor_map.get(str(processor_id))
                if proc:
                    if isinstance(proc, dict):
                        p_name = proc.get("name")
                    else:
                        p_name = getattr(proc, "name", None)
                    processor_names.append(p_name or node.get("name", f"Processor_{processor_id}"))
                else:
                    processor_names.append(node.get("name", f"Processor_{processor_id}"))
            else:
                processor_names.append(node.get("name", f"Processor_{processor_id}"))

        logger.debug(f"[GraphAnalyzer] Found {len(processor_names)} processors in path: {processor_names}")
        return processor_names

    def find_input_gate(self) -> str | None:
        """
        InputGate 노드 찾기 (라우팅 전용)

        주의: 'input_node'는 실행 가능한 노드이므로 여기서 찾지 않습니다.
        InputGate만 입력 타입에 따라 다른 노드로 라우팅하는 특수 노드입니다.
        """
        for node_id, node in (self.nodes or {}).items():
            node_type = (node.get("type", "")).lower()
            # inputgate만 라우팅 게이트로 처리
            # input_node는 실행 가능한 노드이므로 제외
            if node_type == "inputgate":
                logger.info(
                    "[GraphAnalyzer] Detected InputGate (routing): %s",
                    node_id,
                )
                return node_id
        return None

    def find_input_node(self) -> str | None:
        """InputGate 노드 찾기 (하위 호환성)"""
        return self.find_input_gate()

    def find_entry_node(self, input_type: str = "text") -> str | None:
        """
        그래프의 시작 노드 찾기 (실행 가능한 노드)

        우선순위:
        1. InputGate → edge로 연결된 다음 노드
        2. entry_node_id (명시적 지정)
        3. Incoming edge 없는 실행 가능 노드
        4. 첫 번째 실행 가능 노드

        Args:
            input_type: 입력 타입 (현재 미사용, 향후 확장)

        Returns:
            실제 시작 노드 ID (실행 가능한 노드)
        """
        if not self.graph or not self.nodes:
            return None

        # 1순위: InputGate(라우팅 게이트) → 다음 노드
        # 주의: input_node는 실행 가능한 노드이므로 여기서 건너뛰지 않음
        input_gate_id = self.find_input_gate()
        if input_gate_id:
            next_nodes = self.edge_index.get(input_gate_id, [])
            if next_nodes:
                logger.info(f"[GraphAnalyzer] Entry: InputGate -> {next_nodes[0]}")
                return next_nodes[0]
            else:
                logger.error(f"[GraphAnalyzer] InputGate '{input_gate_id}' has no outgoing edges")
                raise ValueError("InputGate must have at least one outgoing edge")

        # 2순위: entry_node_id 명시
        entry_node_id = self.graph.get("entry_node_id")
        if entry_node_id and entry_node_id in self.nodes:
            logger.info(f"[GraphAnalyzer] Entry: entry_node_id -> {entry_node_id}")
            return entry_node_id

        # 3순위: Incoming edge 없는 실행 가능 노드
        for node_id, node in self.nodes.items():
            # incoming edge 확인
            has_incoming = any(node_id in targets for targets in self.edge_index.values())
            if not has_incoming:
                # 실행 가능한지 확인
                node_type = (node.get("type", "")).lower()
                # processor_id가 있거나 실행 가능한 타입인 경우
                if node.get("processor_id") or node.get("processor_type") or self._is_executable_node(node_type):
                    logger.info(f"[GraphAnalyzer] Entry: no incoming edges -> {node_id}")
                    return node_id

        # 4순위: 첫 번째 실행 가능 노드
        for node_id, node in self.nodes.items():
            node_type = (node.get("type", "")).lower()
            if node.get("processor_id") or self._is_executable_node(node_type):
                logger.info(f"[GraphAnalyzer] Entry: first executable -> {node_id}")
                return node_id

        # 노드 없음
        logger.error("[GraphAnalyzer] No executable entry node found")
        return None

    def get_all_processor_ids(self) -> set[str]:
        """
        그래프 내 모든 프로세서 ID를 추출

        Returns:
            프로세서 ID 집합
        """
        processor_ids = set()

        for node in self.nodes.values():
            processor_id = node.get("processor_id")
            if processor_id:
                processor_ids.add(str(processor_id))

        return processor_ids

    def validate_graph_structure(self) -> tuple[bool, list[str]]:
        """
        그래프 구조의 유효성 검증

        Returns:
            (유효 여부, 문제점 리스트)
        """
        issues = []

        # 1. 노드가 있는지 확인
        if not self.nodes:
            issues.append("Graph has no nodes")
            return False, issues

        # 2. entry_node가 유효한지 확인
        entry_node_id = self.graph.get("entry_node_id")
        if entry_node_id and entry_node_id not in self.nodes:
            issues.append(f"Entry node '{entry_node_id}' not found in nodes")

        # 3. Edge 유효성 확인
        for source, targets in self.edge_index.items():
            if source not in self.nodes:
                issues.append(f"Edge source '{source}' not found in nodes")
            for target in targets:
                if target not in self.nodes:
                    issues.append(f"Edge target '{target}' not found in nodes")

        is_valid = len(issues) == 0
        return is_valid, issues
