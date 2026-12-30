# 파일명: services/pattern_mining.py
"""
Pattern Mining Service

Phase 3: Template & Pattern System
고품질 템플릿에서 공통 패턴을 자동으로 추출합니다.
"""

import json
import logging
from collections import defaultdict
from typing import Any

from sqlalchemy import and_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from kait_os_main.crud.ai import crud_template
from kait_os_main.db_models.template import AITemplate, TemplatePattern

logger = logging.getLogger(__name__)


class PatternMiner:
    """
    고품질 템플릿에서 공통 패턴 추출

    알고리즘:
    1. 고품질 템플릿 수집 (quality >= threshold)
    2. 그래프 구조 정규화
    3. 빈출 서브그래프 탐지 (Frequent Subgraph Mining)
    4. 패턴 품질 검증 및 저장
    """

    def __init__(self, db: AsyncSession):
        self.db = db

    async def discover_patterns(
        self,
        category: str | None = None,
        min_quality: float = 0.7,
        min_support: int = 3,  # 최소 출현 횟수
        max_patterns: int = 10,
    ) -> list[dict[str, Any]]:
        """
        패턴 발견

        Args:
            category: 특정 카테고리 필터 (None이면 전체)
            min_quality: 최소 품질 점수 (0.0 ~ 1.0)
            min_support: 패턴으로 인정되는 최소 출현 횟수
            max_patterns: 반환할 최대 패턴 수

        Returns:
            발견된 패턴 목록
        """
        logger.info(f"[PatternMiner] Starting pattern discovery (category={category}, min_quality={min_quality})")

        # 1. 고품질 템플릿 수집
        templates = await self._get_quality_templates(category, min_quality)

        if len(templates) < min_support:
            logger.info(f"[PatternMiner] Not enough templates ({len(templates)} < {min_support})")
            return []

        logger.info(f"[PatternMiner] Found {len(templates)} quality templates")

        # 2. 그래프 정규화
        normalized_graphs = [self._normalize_graph(t.cognitive_pipeline) for t in templates if t.cognitive_pipeline]

        if not normalized_graphs:
            return []

        # 3. 빈출 서브그래프 탐지
        subgraphs = self._find_frequent_subgraphs(normalized_graphs, min_support=min_support)

        logger.info(f"[PatternMiner] Found {len(subgraphs)} candidate subgraphs")

        # 4. 패턴 생성 및 저장
        patterns = []
        for subgraph, count in subgraphs[:max_patterns]:
            pattern = await self._create_and_save_pattern(subgraph, count, templates, category)
            if pattern:
                patterns.append(pattern)

        logger.info(f"[PatternMiner] Created {len(patterns)} patterns")
        return patterns

    async def _get_quality_templates(self, category: str | None, min_quality: float) -> list[AITemplate]:
        """고품질 템플릿 조회"""
        conditions = [AITemplate.avg_quality_score >= min_quality, AITemplate.is_public == True]

        if category:
            conditions.append(AITemplate.category == category)

        result = await self.db.execute(select(AITemplate).where(and_(*conditions)))

        return list(result.scalars().all())

    def _normalize_graph(self, pipeline: dict | None) -> dict | None:
        """
        그래프 정규화

        - 노드 ID를 일반화 (node_0, node_1, ...)
        - 타입과 연결만 유지
        - 설정은 제거 (패턴 매칭용)
        """
        if not pipeline:
            return None

        nodes = pipeline.get("nodes", {})
        edges = pipeline.get("edges", [])

        if not nodes:
            return None

        # ID 매핑 생성 (정렬하여 일관성 유지)
        sorted_node_ids = sorted(nodes.keys())
        id_mapping = {old_id: f"node_{i}" for i, old_id in enumerate(sorted_node_ids)}

        # 정규화된 노드
        normalized_nodes = {}
        for old_id, data in nodes.items():
            new_id = id_mapping[old_id]
            normalized_nodes[new_id] = {"type": data.get("type", "unknown"), "subtype": self._get_subtype(data)}

        # 정규화된 엣지
        normalized_edges = []
        for edge in edges:
            source = id_mapping.get(edge.get("source"))
            target = id_mapping.get(edge.get("target"))
            if source and target:
                normalized_edges.append({"source": source, "target": target, "type": edge.get("type", "linear")})

        return {"nodes": normalized_nodes, "edges": normalized_edges}

    def _get_subtype(self, node_data: dict) -> str:
        """노드 서브타입 추출"""
        node_type = node_data.get("type", "")

        if node_type == "llm_node":
            config = node_data.get("llm_config", {})
            provider = config.get("provider", "unknown")
            return f"llm_{provider}"

        if node_type == "tool_node":
            tool_name = node_data.get("tool_name", "unknown")
            return f"tool_{tool_name}"

        if node_type == "processor":
            return "processor"

        if node_type == "api_node":
            return "api"

        if node_type == "script_node":
            return "script"

        if node_type == "merge_node":
            strategy = node_data.get("merge_strategy", "dict")
            return f"merge_{strategy}"

        return node_type or "unknown"

    def _find_frequent_subgraphs(self, graphs: list[dict | None], min_support: int) -> list[tuple[dict, int]]:
        """
        빈출 서브그래프 탐지

        간소화된 알고리즘:
        1. 2-노드 서브그래프 (엣지 기반)
        2. 3-노드 체인 서브그래프
        3. 빈도 카운트 및 필터링
        """
        subgraph_counts: dict[str, int] = defaultdict(int)

        for graph in graphs:
            if not graph:
                continue

            nodes = graph.get("nodes", {})
            edges = graph.get("edges", [])

            # 2-노드 패턴 (엣지 기반)
            for edge in edges:
                source_node = nodes.get(edge.get("source"), {})
                target_node = nodes.get(edge.get("target"), {})

                source_type = source_node.get("type", "unknown")
                target_type = target_node.get("type", "unknown")
                edge_type = edge.get("type", "linear")

                pattern_key = json.dumps(
                    {
                        "nodes": {"a": {"type": source_type}, "b": {"type": target_type}},
                        "edges": [{"source": "a", "target": "b", "type": edge_type}],
                        "pattern_size": 2,
                    },
                    sort_keys=True,
                )

                subgraph_counts[pattern_key] += 1

            # 3-노드 체인 패턴 (A -> B -> C)
            for i, edge1 in enumerate(edges):
                for edge2 in edges[i + 1 :]:
                    if edge1.get("target") == edge2.get("source"):
                        # A -> B -> C 체인
                        a_node = nodes.get(edge1.get("source"), {})
                        b_node = nodes.get(edge1.get("target"), {})
                        c_node = nodes.get(edge2.get("target"), {})

                        a_type = a_node.get("type", "unknown")
                        b_type = b_node.get("type", "unknown")
                        c_type = c_node.get("type", "unknown")

                        pattern_key = json.dumps(
                            {
                                "nodes": {"a": {"type": a_type}, "b": {"type": b_type}, "c": {"type": c_type}},
                                "edges": [
                                    {"source": "a", "target": "b", "type": edge1.get("type", "linear")},
                                    {"source": "b", "target": "c", "type": edge2.get("type", "linear")},
                                ],
                                "pattern_size": 3,
                            },
                            sort_keys=True,
                        )

                        subgraph_counts[pattern_key] += 1

        # 빈도 필터링 및 정렬
        frequent = [
            (json.loads(pattern_key), count) for pattern_key, count in subgraph_counts.items() if count >= min_support
        ]

        return sorted(frequent, key=lambda x: (-x[1], x[0].get("pattern_size", 0)))

    async def _create_and_save_pattern(
        self, subgraph: dict, count: int, templates: list[AITemplate], category: str | None
    ) -> dict[str, Any] | None:
        """패턴 DB 저장 및 반환"""
        try:
            # 패턴 이름 생성
            node_types = [n.get("type", "?") for n in subgraph.get("nodes", {}).values()]
            name = " -> ".join(node_types)

            # 중복 체크
            existing = await self.db.execute(select(TemplatePattern).where(TemplatePattern.name == name))
            if existing.scalar_one_or_none():
                logger.debug(f"[PatternMiner] Pattern '{name}' already exists, skipping")
                return None

            # 패턴 생성
            pattern = await crud_template.create_pattern(
                db=self.db,
                name=name,
                pattern_structure=subgraph,
                description=f"Discovered from {count} templates",
                applicable_categories=[category] if category else [],
                discovered_from_templates=[str(t.template_id) for t in templates[:count]],
            )

            return {
                "pattern_id": str(pattern.pattern_id),
                "name": pattern.name,
                "structure": subgraph,
                "frequency": count,
                "pattern_size": subgraph.get("pattern_size", 2),
            }

        except Exception as e:
            logger.error(f"[PatternMiner] Failed to create pattern: {e}")
            return None

    async def get_applicable_patterns(self, category: str, limit: int = 5) -> list[TemplatePattern]:
        """
        카테고리에 적용 가능한 패턴 조회

        Args:
            category: 카테고리
            limit: 최대 반환 수

        Returns:
            적용 가능한 패턴 목록 (사용 횟수 내림차순)
        """
        return await crud_template.list_patterns(db=self.db, category=category, limit=limit)

    async def suggest_patterns_for_template(self, template: AITemplate) -> list[dict[str, Any]]:
        """
        템플릿에 적용 가능한 패턴 추천

        현재 템플릿의 구조를 분석하고,
        품질 향상에 도움될 수 있는 패턴을 추천합니다.
        """
        suggestions = []

        # 현재 템플릿의 노드 타입 분석
        current_types = set()
        if template.cognitive_pipeline:
            nodes = template.cognitive_pipeline.get("nodes", {})
            for node_data in nodes.values():
                current_types.add(node_data.get("type", "unknown"))

        # 카테고리별 인기 패턴 조회
        patterns = await self.get_applicable_patterns(template.category, limit=10)

        for pattern in patterns:
            structure = pattern.pattern_structure or {}
            pattern_types = set()

            for node_data in structure.get("nodes", {}).values():
                pattern_types.add(node_data.get("type", "unknown"))

            # 현재 템플릿에 없는 노드 타입을 가진 패턴 추천
            missing_types = pattern_types - current_types
            if missing_types:
                suggestions.append(
                    {
                        "pattern_id": str(pattern.pattern_id),
                        "name": pattern.name,
                        "reason": f"Adds {', '.join(missing_types)} nodes",
                        "usage_count": pattern.usage_count,
                        "avg_quality_improvement": pattern.avg_quality_improvement,
                    }
                )

        return suggestions[:5]  # 최대 5개 추천
