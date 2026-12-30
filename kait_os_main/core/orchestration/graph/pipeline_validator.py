# 파일명: core/orchestration/graph/pipeline_validator.py
# 파이프라인 그래프 구조 검증기 (Core)

from __future__ import annotations

import logging
from collections import deque
from typing import Any

from kait_os_main.core.common.enums import EdgeType

from .edges.target_resolution import (
    normalize_edge_type,
    resolve_edge_targets,
    resolve_parallel_targets,
)
from .contracts import find_disallowed_graph_contract_issues

from .execution.parallel_policy import ParallelAggregationMode, ParallelExecutionPolicy

logger = logging.getLogger(__name__)


class PipelineValidator:
    """파이프라인 그래프 구조를 검증하고 문제를 감지하는 서비스"""

    @staticmethod
    def validate_pipeline_graph(pipeline_graph: dict[str, Any]) -> tuple[bool, list[str], dict[str, Any]]:
        """
        파이프라인 그래프 구조를 검증

        Returns:
            (is_valid, messages, cleaned_graph)
        """
        errors: list[str] = []
        warnings: list[str] = []

        if not isinstance(pipeline_graph, dict):
            return False, ["Pipeline graph must be a dictionary"], {}

        cleaned_graph = pipeline_graph
        disallowed_issues = find_disallowed_graph_contract_issues(cleaned_graph)
        if disallowed_issues:
            return False, disallowed_issues, cleaned_graph

        nodes = cleaned_graph.get("nodes", {}) or {}
        start_node_id = cleaned_graph.get("entry_node_id")
        edges = cleaned_graph.get("edges") or []

        if not nodes:
            return False, ["No nodes found in pipeline graph"], cleaned_graph
        if not isinstance(nodes, dict):
            return False, ["Pipeline nodes must be a dictionary"], cleaned_graph
        if not isinstance(edges, list) or any(not isinstance(edge, dict) for edge in edges):
            return False, ["Pipeline edges must be a list of objects"], cleaned_graph

        from .nodes.registry import NodeTypeRegistry

        registry = NodeTypeRegistry.get_initialized_instance().create_snapshot()
        for node_id, node in nodes.items():
            if not isinstance(node, dict):
                errors.append(f"Node '{node_id}' must be an object")
            elif node.get("type") and not registry.can_handle(node):
                errors.append(f"Node '{node_id}' has unknown type '{node['type']}'")
        if errors:
            return False, errors, cleaned_graph

        if not start_node_id:
            return False, ["No start node specified"], cleaned_graph

        if start_node_id not in nodes:
            return False, [f"Entry node '{start_node_id}' not present in nodes"], cleaned_graph

        edge_errors, edge_warnings = PipelineValidator._validate_edge_graph(
            nodes=nodes,
            edges=edges,
            entry_node_id=start_node_id,
        )
        errors.extend(edge_errors)
        warnings.extend(edge_warnings)

        is_valid = len(errors) == 0
        all_messages = errors + warnings

        return is_valid, all_messages, cleaned_graph

    @staticmethod
    def _validate_edge_graph(
        *,
        nodes: dict[str, Any],
        edges: list[dict[str, Any]],
        entry_node_id: str,
    ) -> tuple[list[str], list[str]]:
        """edges 배열 기반 그래프 구조 검증"""
        errors: list[str] = []
        warnings: list[str] = []

        adjacency: dict[str, list[str]] = {node_id: [] for node_id in nodes.keys()}
        incoming_sources: dict[str, set[str]] = {node_id: set() for node_id in nodes.keys()}
        reachable_cache: dict[str, set[str]] = {}
        parallel_definitions: list[dict[str, Any]] = []

        parallel_edges_by_source: dict[Any, list[dict[str, Any]]] = {}

        def add_connection(source: str | None, target: str | None, edge_id: str) -> None:
            if not source:
                errors.append(f"Edge '{edge_id}' missing source node")
                return
            if source not in nodes:
                errors.append(f"Edge '{edge_id}' references unknown source node '{source}'")
                return
            if not target:
                warnings.append(f"Edge '{edge_id}' from '{source}' missing target node")
                return
            if target not in nodes:
                errors.append(f"Edge '{edge_id}' references unknown target node '{target}'")
                return

            adjacency[source].append(target)
            incoming_sources[target].add(source)

        from .edges.registry import EdgeRegistry

        registered_edge_types = set(EdgeRegistry.get_instance().list_types())
        for edge in edges:
            edge_type = normalize_edge_type(edge.get("type", EdgeType.LINEAR.value))
            source = edge.get("source")
            edge_id = str(edge.get("id") or f"{source}->{edge.get('target')}")
            if edge_type not in registered_edge_types:
                errors.append(f"Edge '{edge_id}' has unknown type '{edge_type}'")
                continue

            if edge_type == EdgeType.PARALLEL.value:
                try:
                    target_ids = resolve_parallel_targets(edge)
                except (TypeError, ValueError) as exc:
                    errors.append(f"Parallel edge '{edge_id}' has invalid targets configuration: {exc}")
                    target_ids = []
                if not target_ids:
                    warnings.append(f"Parallel edge '{edge_id}' from '{source}' does not define any targets")
                for target_id in target_ids:
                    add_connection(source, target_id, edge_id)

                try:
                    merge_node = ParallelExecutionPolicy.resolve_merge_node(edge)
                except (TypeError, ValueError) as exc:
                    errors.append(f"Parallel edge '{edge_id}' has invalid merge-node configuration: {exc}")
                    merge_node = None
                parallel_edges_by_source.setdefault(source, []).append(edge)
                parallel_definitions.append(
                    {
                        "edge_id": edge_id,
                        "source": source,
                        "targets": target_ids,
                        "merge_node": merge_node,
                    }
                )
                continue

            try:
                targets = resolve_edge_targets(edge)
            except (TypeError, ValueError) as exc:
                errors.append(f"Edge '{edge_id}' has invalid targets configuration: {exc}")
                continue
            for target in targets:
                add_connection(source, target, edge_id)
            if not targets:
                if edge_type == EdgeType.ROUTING.value:
                    errors.append(f"Routing edge '{edge_id}' has no executable routes or fallback")
                else:
                    add_connection(source, None, edge_id)

        parallel_policies: dict[Any, ParallelExecutionPolicy] = {}
        for source, source_edges in parallel_edges_by_source.items():
            try:
                parallel_policies[source] = ParallelExecutionPolicy.from_edges(source_edges)
            except (TypeError, ValueError) as exc:
                errors.append(f"Parallel edges from source '{source}' have invalid execution policy: {exc}")

        merge_nodes_by_source: dict[Any, set[str | None]] = {}
        for parallel in parallel_definitions:
            merge_node = parallel.get("merge_node")
            normalized_merge_node = merge_node if isinstance(merge_node, str) and merge_node else None
            merge_nodes_by_source.setdefault(parallel.get("source"), set()).add(normalized_merge_node)
        for source, merge_nodes in merge_nodes_by_source.items():
            if len(merge_nodes) > 1:
                rendered_merge_nodes = sorted(node if node is not None else "<none>" for node in merge_nodes)
                errors.append(
                    f"Parallel edges from source '{source}' must use the same merge node; "
                    f"found: {', '.join(rendered_merge_nodes)}"
                )

        entry_reachable = PipelineValidator._bfs(entry_node_id, adjacency)
        unreachable_nodes = [node_id for node_id in nodes.keys() if node_id not in entry_reachable]
        if unreachable_nodes:
            orphan_names = [
                nodes.get(n, {}).get("name") or nodes.get(n, {}).get("label") or n for n in unreachable_nodes
            ]
            warnings.append("Orphaned nodes found (not reachable from start): " + ", ".join(orphan_names))

        def get_reachable(node_id: str) -> set[str]:
            if node_id not in nodes:
                return set()
            if node_id not in reachable_cache:
                reachable_cache[node_id] = PipelineValidator._bfs(node_id, adjacency)
            return reachable_cache[node_id]

        def _node_label(node_id: str | None) -> str:
            if not node_id:
                return ""
            data = nodes.get(node_id, {})
            if isinstance(data, dict):
                return str(data.get("name") or data.get("label") or node_id)
            return str(node_id)

        for parallel in parallel_definitions:
            source = parallel.get("source")
            policy = parallel_policies.get(source)
            if policy is None:
                continue

            merge_node = parallel.get("merge_node")
            edge_id = parallel["edge_id"]
            if policy.mode is ParallelAggregationMode.MERGE and not merge_node:
                errors.append(f"Parallel edge '{edge_id}' in merge mode requires a merge node")
                continue
            if merge_node and merge_node not in nodes:
                errors.append(f"Parallel edge '{edge_id}' references unknown merge node '{merge_node}'")
                continue

            if isinstance(source, str) and source not in entry_reachable:
                # 캔버스에 남아있는 비활성(미도달) 서브그래프는 실행 경로가 아니므로
                # parallel convergence 필수 검증 대상에서 제외한다.
                continue

            targets = [t for t in parallel["targets"] if t in nodes]
            if len(targets) <= 1:
                continue

            requires_convergence = policy.mode in {
                ParallelAggregationMode.WAIT_ALL,
                ParallelAggregationMode.MERGE,
            }
            reachable_sets = [get_reachable(target) for target in targets]
            if merge_node:
                for target, reachable in zip(targets, reachable_sets):
                    if merge_node not in reachable:
                        node_label = _node_label(target)
                        merge_label = _node_label(merge_node)
                        errors.append(
                            f"Parallel edge '{edge_id}' cannot reach merge node '{merge_label}' from branch '{node_label}'"
                        )
                continue

            if not requires_convergence:
                continue

            if not all(reachable_sets):
                continue

            common_nodes = set.intersection(*reachable_sets) if reachable_sets else set()
            for target in targets:
                common_nodes.discard(target)

            if not common_nodes:
                branch_labels = [_node_label(t) for t in targets]
                errors.append(
                    f"Parallel edge '{edge_id}' has no common downstream node reachable from branches: "
                    + ", ".join(branch_labels)
                )
                continue

            candidate_merge_nodes = [
                node_id for node_id in common_nodes if len(incoming_sources.get(node_id, set())) >= len(targets)
            ]
            if not candidate_merge_nodes:
                candidate_labels = [_node_label(n) for n in sorted(common_nodes)]
                warnings.append(
                    f"Parallel edge '{edge_id}' converges on nodes without distinct incoming branches: "
                    + ", ".join(candidate_labels)
                )

        return errors, warnings

    @staticmethod
    def _bfs(start_node: str, adjacency: dict[str, list[str]]) -> set[str]:
        visited: set[str] = set()
        queue: deque[str] = deque()
        queue.append(start_node)

        while queue:
            node_id = queue.popleft()
            if node_id in visited:
                continue
            visited.add(node_id)
            for neighbor in adjacency.get(node_id, []):
                if neighbor not in visited:
                    queue.append(neighbor)
        return visited

    @staticmethod
    def _build_adjacency(nodes: dict[str, Any], edges: list[dict[str, Any]]) -> dict[str, list[str]]:
        adjacency: dict[str, list[str]] = {node_id: [] for node_id in nodes.keys()}
        for edge in edges:
            source = edge.get("source")
            if source not in adjacency:
                continue
            for target in resolve_edge_targets(edge):
                if target in nodes and target not in adjacency[source]:
                    adjacency[source].append(target)
        return adjacency

    @staticmethod
    def _calculate_edge_path_length(start_node_id: str, target_id: str, adjacency: dict[str, list[str]]) -> int:
        """entry 노드에서 target까지의 최단 경로 길이(BFS)."""
        if start_node_id == target_id:
            return 0
        if start_node_id not in adjacency:
            return -1

        visited = {start_node_id}
        queue: deque[tuple[str, int]] = deque([(start_node_id, 0)])
        while queue:
            node_id, depth = queue.popleft()
            for neighbor in adjacency.get(node_id, []):
                if neighbor == target_id:
                    return depth + 1
                if neighbor not in visited:
                    visited.add(neighbor)
                    queue.append((neighbor, depth + 1))
        return -1

    @staticmethod
    def get_main_processor_info(pipeline_graph: dict[str, Any]) -> dict[str, Any]:
        """메인(최종) 프로세서 정보 반환"""
        nodes = pipeline_graph.get("nodes", {})
        start_node_id = pipeline_graph.get("entry_node_id")

        if not nodes or not start_node_id:
            return {}

        _is_valid, _messages, cleaned_graph = PipelineValidator.validate_pipeline_graph(pipeline_graph)
        if cleaned_graph:
            nodes = cleaned_graph.get("nodes", {})
        edges = cleaned_graph.get("edges", []) if isinstance(cleaned_graph, dict) else []

        adjacency = PipelineValidator._build_adjacency(nodes, edges)
        final_nodes = []
        for node_id, node_data in nodes.items():
            if not adjacency.get(node_id):
                final_nodes.append(
                    {
                        "id": node_id,
                        "processor_id": node_data.get("processor_id"),
                        "name": node_data.get("name", "Unknown"),
                    }
                )

        if len(final_nodes) == 1:
            return final_nodes[0]
        if len(final_nodes) > 1:
            logger.warning("Multiple final nodes found: %s", [n["name"] for n in final_nodes])
            max_length = -1
            best_final = final_nodes[0]
            for final_node in final_nodes:
                length = PipelineValidator._calculate_edge_path_length(
                    start_node_id,
                    final_node["id"],
                    adjacency,
                )
                if length > max_length:
                    max_length = length
                    best_final = final_node
            return best_final
        return {}
