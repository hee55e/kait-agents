# 파일명: core/orchestration/graph/edges/selective.py
"""
SelectiveEdge - AI 자율 선택 엣지
프로세서가 능동적으로 다음 경로를 선택할 수 있는 혁신적 엣지

Phase 1 확장: quality_based 모드 - 품질 데이터 기반 자동 선택
"""

import json
import logging
from typing import Any, cast

from kait_os_main.core.config import config
from kait_os_main.core.orchestration.graph.edges.base import EdgeBase
from kait_os_main.core.orchestration.graph.execution.context_keys import (
    CONTEXT_DB_SESSION,
    NODE_PROCESSOR_MAP,
    NODE_QUALITY_SCORES,
    PIPELINE_RUN_CACHE,
    SELECTED_ROUTE_COMMAND,
    SELECTED_ROUTES,
)
from kait_os_main.core.orchestration.graph.execution.context_types import SelectedRouteCommand
from ...target_resolution import extract_target_id

logger = logging.getLogger(__name__)


class QualityBasedSelector:
    """
    품질 점수 기반 타겟 선택기

    Phase 1 피드백 루프의 핵심 - 과거 성능 데이터를 기반으로 라우팅 결정
    """

    def __init__(
        self,
        min_quality_score: float = 0.7,
        min_runs: int = 5,
        strategy: str = "highest",  # highest, weighted_random
    ):
        self.min_quality_score = min_quality_score
        self.min_runs = min_runs
        self.strategy = strategy

    async def select(
        self,
        targets: dict[str, str],  # {option: node_id}
        context: dict[str, Any],
    ) -> str | None:
        """
        품질 점수 기반 타겟 선택

        우선순위:
        1. context[NODE_QUALITY_SCORES] - Mock/테스트용 직접 주입
        2. context[NODE_PROCESSOR_MAP] + DB 조회 - 실제 운영

        Returns:
            선택된 node_id 또는 None (조건 불충족 시)
        """
        # 1. 먼저 context에서 직접 주입된 품질 점수 확인 (테스트/Mock용)
        # 우선순위: context 직접 → run_cache 내부
        node_quality_scores = context.get(NODE_QUALITY_SCORES, {})
        if not node_quality_scores:
            # GraphExecutor의 _build_edge_context()는 run_cache를 nested dict로 전달
            run_cache = context.get(PIPELINE_RUN_CACHE, {})
            node_quality_scores = run_cache.get(NODE_QUALITY_SCORES, {})

        if node_quality_scores:
            return self._select_from_scores(targets, node_quality_scores)

        # 2. DB에서 품질 메트릭 조회 시도
        return await self._select_from_db(targets, context)

    def _select_from_scores(
        self, targets: dict[str, str], node_quality_scores: dict[str, dict[str, Any]]
    ) -> str | None:
        """
        직접 주입된 품질 점수 기반 선택

        node_quality_scores 형식:
        {
            "node_id": {
                "quality_score": 0.85,
                "run_count": 10
            }
        }
        """
        candidates = []

        for option, node_id in targets.items():
            score_info = node_quality_scores.get(node_id, {})
            quality_score = score_info.get("quality_score", 0.0)
            run_count = score_info.get("run_count", 0)

            # 최소 조건 체크
            if run_count < self.min_runs:
                continue
            if quality_score < self.min_quality_score:
                continue

            candidates.append(
                {"option": option, "node_id": node_id, "quality_score": quality_score, "run_count": run_count}
            )

        if not candidates:
            return None

        return self._apply_strategy(candidates)

    async def _select_from_db(self, targets: dict[str, str], context: dict[str, Any]) -> str | None:
        """
        DB에서 품질 메트릭 조회하여 선택
        """
        # node -> processor 매핑 확인
        node_processor_map = context.get(NODE_PROCESSOR_MAP, {})
        if not node_processor_map:
            logger.debug("[QualityBasedSelector] No NODE_PROCESSOR_MAP in context")
            return None

        # DB 세션 확인
        db = context.get(CONTEXT_DB_SESSION)
        if not db:
            logger.debug("[QualityBasedSelector] No CONTEXT_DB_SESSION in context")
            return None

        try:
            from kait_os_main.core.memory.quality import MetricsCollector, QualityScorer

            collector = MetricsCollector(db)
            scorer = QualityScorer()

            candidates = []

            for option, node_id in targets.items():
                processor_id = node_processor_map.get(node_id)
                if not processor_id:
                    continue

                try:
                    metrics = await collector.collect_processor_metrics(processor_id)
                except Exception as e:
                    logger.warning(f"[QualityBasedSelector] Failed to collect metrics for {processor_id}: {e}")
                    continue

                # 최소 실행 횟수 체크
                if metrics.run_count < self.min_runs:
                    continue

                # 품질 점수 계산
                quality_score = scorer.calculate_score(metrics)

                # 최소 품질 체크
                if quality_score < self.min_quality_score:
                    continue

                candidates.append(
                    {
                        "option": option,
                        "node_id": node_id,
                        "quality_score": quality_score,
                        "run_count": metrics.run_count,
                    }
                )

            if not candidates:
                return None

            return self._apply_strategy(candidates)

        except ImportError:
            logger.warning("[QualityBasedSelector] Memory module not available")
            return None
        except Exception as e:
            logger.error(f"[QualityBasedSelector] Error during DB selection: {e}")
            return None

    def _apply_strategy(self, candidates: list[dict[str, Any]]) -> str:
        """전략에 따른 최종 선택"""
        if self.strategy == "highest":
            best = max(candidates, key=lambda x: x["quality_score"])
            return best["node_id"]

        elif self.strategy == "weighted_random":
            import random

            weights = [c["quality_score"] for c in candidates]
            selected = random.choices(candidates, weights=weights, k=1)[0]
            return selected["node_id"]

        # 기본: 첫 번째 후보
        return candidates[0]["node_id"]


class SelectiveEdge(EdgeBase):
    """
    선택적 엣지 - 프로세서가 다음 노드를 직접 선택

    프로세서와의 협업 프로토콜:
    1. 프로세서가 context["_edge_info"]를 통해 선택 가능한 옵션 인지
    2. 프로세서가 결정을 context[SELECTED_ROUTES]에 저장
    3. Edge가 그 결정을 읽어서 라우팅

    선택 메커니즘:
    - 도구 호출: select_route 도구를 통한 명시적 선택
    - 시스템 메시지: 출력에 특별한 마커 포함
    - JSON 출력: 구조화된 응답에 routing 필드 포함
    """

    def __init__(
        self,
        source_node_id: str,
        targets: dict[str, str | dict[str, Any]],  # {option_name: node_id | {node_id, mode}}
        fallback_node_id: str | None = None,
        selection_mode: str = "tool",  # tool (default), json, xml, auto
        metadata: dict[str, Any] = None,
    ):
        """
        Args:
            source_node_id: 출발 노드 ID
            targets: 선택 가능한 목표들 (이름 -> 노드 ID 매핑)
            fallback_node_id: 선택하지 않았을 때 기본 노드
            selection_mode: 선택 방식
            metadata: 엣지 메타데이터
        """
        super().__init__(source_node_id, metadata)

        # Normalize targets to structured form: { option: { node_id: str, mode: 'call'|'delegate' } }
        self.routes: dict[str, dict[str, Any]] = {}
        for opt, val in (targets or {}).items():
            if isinstance(val, dict):
                node_id = extract_target_id(val, allow_next=False)
                mode = (val.get("mode") or "delegate").lower()
            else:
                node_id = extract_target_id(val, allow_next=False) or str(val)
                mode = "delegate"

            if not node_id:
                continue
            if mode not in {"call", "delegate"}:
                mode = "delegate"
            self.routes[opt] = {"node_id": node_id, "mode": mode}

        # Back-compat simple mapping for quick lookup { option: node_id }
        self.targets = {k: v["node_id"] for k, v in self.routes.items()}
        self.fallback_node_id = fallback_node_id
        self.selection_mode = selection_mode
        self.priority = config.EDGE_PRIORITY_SELECTIVE  # 선택적은 두번째 평가

        # 프로세서에게 전달할 정보 준비
        self.edge_info = {
            "type": "selective",
            "source": source_node_id,
            "options": [
                {
                    "name": name,
                    "node_id": data["node_id"],
                    "mode": data["mode"],
                }
                for name, data in self.routes.items()
            ],
            "targets": self.routes,
            "mode": selection_mode,
            "instruction": self._get_selection_instruction(),
        }

    def _get_selection_instruction(self) -> str:
        """선택 방식에 따른 안내 메시지"""
        if self.selection_mode == "tool":
            # EdgeBinder가 동적으로 'goto_{option}' 도구를 생성함
            return (
                "You have dynamic tools available to route the conversation. "
                "Use the provided 'goto_*' tools to select the next step."
            )
        elif self.selection_mode in ("xml", "message"):
            # Anthropic 스타일 XML 태깅
            return (
                "To select a route, output the option name wrapped in <route> tags. "
                f"Example: <route>{list(self.targets.keys())[0]}</route>. "
                f"Available Options: {', '.join(self.targets.keys())}"
            )
        elif self.selection_mode == "json":
            return "Include 'selected_route' field in your JSON output with one of: " + ", ".join(self.targets.keys())
        else:
            return f"Available routing options: {', '.join(self.targets.keys())}"

    async def traverse(self, context: dict[str, Any]) -> list[str]:
        """
        프로세서의 선택을 기반으로 다음 노드 결정

        Args:
            context: 실행 컨텍스트 (프로세서가 설정한 선택 정보 포함)

        Returns:
            선택된 노드 ID 리스트
        """
        # Phase 1: quality_based 모드 처리 (피드백 루프 핵심)
        if self.selection_mode == "quality_based":
            return await self._quality_based_traverse(context)

        # 0. 메타-명령 우선 처리 (delegate_to 기반, node_id 직접 매칭)
        meta = context.get(SELECTED_ROUTE_COMMAND)
        if meta:
            meta = cast(SelectedRouteCommand, meta)
            node_id = meta.get("node_id")
            # node_id가 이 SelectiveEdge의 targets 중 하나인지 확인
            if node_id and node_id in self.targets.values():
                logger.info(f"[SelectiveEdge] Route selected via delegate_to command: node_id={node_id}")
                return [node_id]

        # 1. 명시적 선택 확인 (프로세서가 직접 설정)
        selected = context.get(SELECTED_ROUTES, [])
        if selected:
            # 프로세서가 명시적으로 선택한 경로들
            result = []
            for route_name in selected:
                if route_name in self.targets:
                    node_id = self.targets[route_name]
                    result.append(node_id)
                    logger.info(f"[SelectiveEdge] Route selected by processor: {route_name} -> {node_id}")
            if result:
                return result

        # 2. 메시지 마커 확인
        output = context.get("output", "")
        if isinstance(output, str):
            import re

            pattern = r"\[ROUTE:(\w+)\]"
            match = re.search(pattern, output)
            if match:
                route_name = match.group(1)
                if route_name in self.targets:
                    node_id = self.targets[route_name]
                    logger.info(f"[SelectiveEdge] Route selected via message marker: {route_name}")
                    return [node_id]

        # 3. JSON 출력 확인
        if isinstance(output, dict):
            route_name = output.get("selected_route")
            if route_name and route_name in self.targets:
                node_id = self.targets[route_name]
                logger.info(f"[SelectiveEdge] Route selected via JSON: {route_name}")
                return [node_id]
        elif isinstance(output, str):
            try:
                # 문자열이 JSON인지 확인
                json_output = json.loads(output)
                route_name = json_output.get("selected_route")
                if route_name and route_name in self.targets:
                    node_id = self.targets[route_name]
                    logger.info(f"[SelectiveEdge] Route selected via JSON string: {route_name}")
                    return [node_id]
            except (json.JSONDecodeError, TypeError, KeyError):
                pass

        # 4. Fallback
        if self.fallback_node_id:
            logger.info(f"[SelectiveEdge] No selection made, using fallback: {self.fallback_node_id}")
            return [self.fallback_node_id]

        # 5. 종료
        logger.info("[SelectiveEdge] No selection and no fallback, ending pipeline")
        return []

    async def _quality_based_traverse(self, context: dict[str, Any]) -> list[str]:
        """
        품질 기반 자동 선택

        Phase 1 피드백 루프의 핵심 메서드
        과거 실행 성능 데이터를 기반으로 최적의 타겟을 자동 선택합니다.
        """
        # metadata에서 selection_criteria 추출
        criteria = self.metadata.get("selection_criteria", {}) if self.metadata else {}

        selector = QualityBasedSelector(
            min_quality_score=criteria.get("min_quality_score", 0.7),
            min_runs=criteria.get("min_runs", 5),
            strategy=criteria.get("strategy", "highest"),
        )

        selected = await selector.select(self.targets, context)

        if selected:
            logger.info(
                f"[SelectiveEdge] Quality-based selection: {selected} "
                f"(min_score={selector.min_quality_score}, strategy={selector.strategy})"
            )
            return [selected]

        # Fallback
        if self.fallback_node_id:
            logger.info(f"[SelectiveEdge] Quality criteria not met, using fallback: {self.fallback_node_id}")
            return [self.fallback_node_id]

        logger.info("[SelectiveEdge] Quality-based: no candidates meet criteria, no fallback")
        return []

    def get_edge_info(self) -> dict[str, Any]:
        """프로세서에게 전달할 엣지 정보"""
        return self.edge_info
