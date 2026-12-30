"""
Layout Engine for AI-Generated Graphs

Directed Minesweeper Strategy:
- BFS 기반 레벨 할당 (왼쪽→오른쪽 흐름)
- 병렬/조건 엣지의 세로 분산
- 충돌 방지를 위한 점유 그리드 관리
"""

import logging
from collections import deque
from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.enums import EdgeType

from .edges.target_resolution import resolve_edge_targets

logger = logging.getLogger(__name__)


@dataclass
class LayoutConfig:
    """레이아웃 설정"""

    grid_size_x: int = 280  # 노드 가로 간격 (노드 너비 180 + 여백 100)
    grid_size_y: int = 150  # 노드 세로 간격 (노드 높이 100 + 여백 50)
    margin_x: int = 100  # 캔버스 좌측 여백
    margin_y: int = 100  # 캔버스 상단 여백
    direction: str = "LR"  # LR (Left-to-Right), TB (Top-to-Bottom)


@dataclass
class NodePosition:
    """노드의 그리드 위치"""

    level: int = 0  # 가로 레벨 (열)
    row: int = 0  # 세로 행
    preferred_row: int = 0  # 선호 행 (부모 기준)


class LayoutEngine:
    """
    AI 생성 그래프의 지능적 레이아웃 엔진

    핵심 알고리즘:
    1. 의존성 그래프 구축 (노드 간 선행/후행 관계)
    2. BFS로 레벨 할당 (Entry = Level 0)
    3. 엣지 타입별 세로 분산 (병렬, 조건 분기)
    4. 점유 그리드로 충돌 방지 (Minesweeper)
    """

    def __init__(self, config: LayoutConfig | None = None):
        self.config = config or LayoutConfig()
        self.occupied_cells: set[tuple[int, int]] = set()  # (level, row)
        self.node_positions: dict[str, NodePosition] = {}

    def apply_layout(self, graph: dict[str, Any]) -> dict[str, Any]:
        """
        그래프에 x, y 좌표 적용

        Args:
            graph: cognitive_pipeline 구조
                {
                    "nodes": {"node_id": {...}, ...},
                    "edges": [...],
                    "entry_node_id": "..."
                }

        Returns:
            좌표가 추가된 graph
        """
        # Guard clauses
        if not graph:
            return graph

        nodes = graph.get("nodes", {})
        if not nodes:
            return graph

        edges = graph.get("edges", [])
        entry_node_id = graph.get("entry_node_id")

        # 초기화
        self.occupied_cells.clear()
        self.node_positions.clear()

        # 단일 노드 처리
        if len(nodes) == 1:
            node_id = list(nodes.keys())[0]
            nodes[node_id]["x"] = self.config.margin_x
            nodes[node_id]["y"] = self.config.margin_y
            return graph

        # Entry node 결정
        if not entry_node_id or entry_node_id not in nodes:
            entry_node_id = list(nodes.keys())[0]
            logger.warning(f"[LayoutEngine] entry_node_id not found, using first node: {entry_node_id}")

        # 1. 의존성 그래프 구축
        dep_graph = self._build_dependency_graph(nodes, edges)

        # 2. 레벨 할당 (BFS)
        levels = self._calculate_levels(dep_graph, entry_node_id, list(nodes.keys()))

        # 3. 병렬/조건 엣지 처리로 선호 행 계산
        preferred_rows = self._calculate_preferred_rows(edges, levels)

        # 4. 위치 할당 (충돌 방지)
        positions = self._assign_positions(nodes, levels, preferred_rows)

        # 5. 픽셀 좌표로 변환 및 적용
        for node_id, pos in positions.items():
            if node_id in nodes:
                nodes[node_id]["x"] = self.config.margin_x + pos.level * self.config.grid_size_x
                nodes[node_id]["y"] = self.config.margin_y + pos.row * self.config.grid_size_y

        logger.info(f"[LayoutEngine] Layout applied to {len(nodes)} nodes")
        return graph

    def _build_dependency_graph(self, nodes: dict[str, Any], edges: list[dict]) -> dict[str, dict[str, list[str]]]:
        """
        노드 간 의존성 그래프 구축

        Returns:
            {
                "node_id": {
                    "predecessors": ["parent_node"],
                    "successors": ["child_node1", "child_node2"]
                }
            }
        """
        dep_graph = {node_id: {"predecessors": [], "successors": []} for node_id in nodes}

        for edge in edges:
            source = edge.get("source")
            edge_type = edge.get("type", EdgeType.LINEAR)

            if not source or source not in dep_graph:
                continue

            # 엣지 타입별 타겟 추출
            targets = self._extract_targets(edge, edge_type)

            for target in targets:
                if target and target in dep_graph:
                    dep_graph[source]["successors"].append(target)
                    dep_graph[target]["predecessors"].append(source)

        return dep_graph

    def _extract_targets(self, edge: dict, edge_type: str) -> list[str]:
        """엣지 타입별 타겟 노드 추출"""
        _ = edge_type  # 기존 호출 시그니처 호환성 유지
        return resolve_edge_targets(edge)

    def _calculate_levels(self, dep_graph: dict, entry_node_id: str, all_nodes: list[str]) -> dict[str, int]:
        """
        BFS로 레벨 할당

        Entry node = Level 0
        후속 노드 = max(predecessor levels) + 1
        """
        levels = {}
        visited = set()
        queue = deque([(entry_node_id, 0)])

        while queue:
            node_id, level = queue.popleft()

            if node_id in visited:
                # 이미 방문한 노드는 더 큰 레벨로 업데이트 가능
                if levels.get(node_id, 0) < level:
                    levels[node_id] = level
                continue

            visited.add(node_id)
            levels[node_id] = level

            # 후속 노드 큐에 추가
            successors = dep_graph.get(node_id, {}).get("successors", [])
            for successor in successors:
                if successor not in visited:
                    queue.append((successor, level + 1))

        # 연결되지 않은 노드 처리 (Level 0에 배치)
        for node_id in all_nodes:
            if node_id not in levels:
                levels[node_id] = 0
                logger.debug(f"[LayoutEngine] Disconnected node {node_id} placed at level 0")

        return levels

    def _calculate_preferred_rows(self, edges: list[dict], levels: dict[str, int]) -> dict[str, int]:
        """
        엣지 타입별 선호 행 계산

        - Linear: 부모와 같은 행
        - Parallel/Conditional/Selective: 세로 분산
        """
        preferred_rows = {}

        # 엣지 순회
        for edge in edges:
            source = edge.get("source")
            edge_type = edge.get("type", EdgeType.LINEAR)

            if not source or source not in levels:
                continue

            source_row = preferred_rows.get(source, 0)

            if edge_type == EdgeType.LINEAR:
                extracted_targets = self._extract_targets(edge, edge_type)
                target = extracted_targets[0] if extracted_targets else None
                if target and target not in preferred_rows:
                    preferred_rows[target] = source_row

            elif edge_type in (EdgeType.PARALLEL, EdgeType.SELECTIVE):
                targets = self._extract_targets(edge, edge_type)
                if targets:
                    # 세로 분산 배치
                    mid = len(targets) // 2
                    for i, target in enumerate(targets):
                        if target not in preferred_rows:
                            offset = i - mid
                            preferred_rows[target] = source_row + offset

            elif edge_type == EdgeType.CONDITIONAL:
                targets = self._extract_targets(edge, edge_type)
                if targets:
                    # 조건 분기도 세로 분산
                    mid = len(targets) // 2
                    for i, target in enumerate(targets):
                        if target not in preferred_rows:
                            offset = i - mid
                            preferred_rows[target] = source_row + offset

            elif edge_type == EdgeType.CYCLIC:
                # Cyclic은 동일 행 유지
                extracted_targets = self._extract_targets(edge, edge_type)
                target = extracted_targets[0] if extracted_targets else None
                if target and target not in preferred_rows:
                    preferred_rows[target] = source_row

        return preferred_rows

    def _assign_positions(
        self, nodes: dict[str, Any], levels: dict[str, int], preferred_rows: dict[str, int]
    ) -> dict[str, NodePosition]:
        """
        최종 위치 할당 (충돌 방지 적용)
        """
        positions = {}

        # 레벨별로 정렬된 노드 그룹
        level_groups: dict[int, list[str]] = {}
        for node_id, level in levels.items():
            if level not in level_groups:
                level_groups[level] = []
            level_groups[level].append(node_id)

        # 레벨 순서대로 처리
        for level in sorted(level_groups.keys()):
            nodes_at_level = level_groups[level]

            # 선호 행 기준으로 정렬
            nodes_at_level.sort(key=lambda n: preferred_rows.get(n, 0))

            for node_id in nodes_at_level:
                preferred_row = preferred_rows.get(node_id, 0)

                # 충돌 방지: 빈 셀 찾기
                final_level, final_row = self._find_available_cell(level, preferred_row)

                positions[node_id] = NodePosition(level=final_level, row=final_row, preferred_row=preferred_row)

        # 음수 행 보정 (모든 노드를 양수 좌표로)
        min_row = min((p.row for p in positions.values()), default=0)
        if min_row < 0:
            offset = abs(min_row)
            for pos in positions.values():
                pos.row += offset
            # 점유 그리드도 업데이트
            self.occupied_cells = {(level, row + offset) for level, row in self.occupied_cells}

        return positions

    def _find_available_cell(self, level: int, preferred_row: int) -> tuple[int, int]:
        """
        지뢰찾기 전략: 빈 셀 탐색

        1. 선호 위치 (level, preferred_row) 확인
        2. 점유 시 위/아래로 확장
        3. 빈 셀 반환 및 점유 표시
        """
        # 선호 위치 먼저 확인
        if (level, preferred_row) not in self.occupied_cells:
            self.occupied_cells.add((level, preferred_row))
            return (level, preferred_row)

        # Spiral search: 위/아래로 확장
        for offset in range(1, 100):  # 최대 100행 탐색
            # 아래 방향
            candidate = (level, preferred_row + offset)
            if candidate not in self.occupied_cells:
                self.occupied_cells.add(candidate)
                return candidate

            # 위 방향
            candidate = (level, preferred_row - offset)
            if candidate not in self.occupied_cells:
                self.occupied_cells.add(candidate)
                return candidate

        # Fallback (거의 발생 안함): 다음 레벨로
        logger.warning(f"[LayoutEngine] No available cell at level {level}, moving to next level")
        return self._find_available_cell(level + 1, preferred_row)


def apply_layout_to_graph(graph: dict[str, Any], config: LayoutConfig | None = None) -> dict[str, Any]:
    """
    편의 함수: 그래프에 레이아웃 적용

    Args:
        graph: cognitive_pipeline 구조
        config: 선택적 레이아웃 설정

    Returns:
        좌표가 추가된 graph
    """
    engine = LayoutEngine(config)
    return engine.apply_layout(graph)
