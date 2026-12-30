# 파일명: core/orchestration/graph/edges/conditional.py
"""
ConditionalEdge - 조건부 라우팅 엣지
IF-THEN 로직을 완전히 대체하는 유연한 조건 평가 시스템
"""

import logging
from collections.abc import Callable
from typing import Any

from kait_os_main.core.config import config
from kait_os_main.core.orchestration.graph.edges.base import EdgeBase
from kait_os_main.core.orchestration.graph.edges.condition_evaluator import (
    ConditionEvaluatorMixin,
    ConditionOperator,
)

logger = logging.getLogger(__name__)

__all__ = ["ConditionalEdge", "ConditionOperator"]


class ConditionalEdge(ConditionEvaluatorMixin, EdgeBase):
    """
    조건부 엣지 - 조건 평가를 통한 동적 라우팅

    특징:
    - 다양한 조건 연산자 지원
    - 복합 조건 (AND/OR) 지원
    - 중첩 조건 지원
    - 커스텀 평가 함수 지원
    - JSON 기반 조건 정의 가능
    """

    def __init__(
        self,
        source_node_id: str,
        conditions: list[dict[str, Any]],
        default_node_id: str | None = None,
        evaluation_mode: str = "first_match",  # first_match, all_matches, priority
        metadata: dict[str, Any] = None,
    ):
        """
        Args:
            source_node_id: 출발 노드 ID
            conditions: 조건 리스트 [{condition, target, priority}, ...]
            default_node_id: 조건이 모두 만족하지 않을 때 기본 노드
            evaluation_mode: 평가 모드
            metadata: 엣지 메타데이터
        """
        super().__init__(source_node_id, metadata)
        self.evaluation_mode = evaluation_mode
        self.conditions = self._normalize_conditions(conditions)
        self.default_node_id = default_node_id
        self.priority = config.EDGE_PRIORITY_CONDITIONAL  # 조건부는 최우선 평가

        # 커스텀 평가 함수 레지스트리
        self.custom_evaluators = {}

    def _normalize_conditions(self, conditions: list[dict]) -> list[dict]:
        """조건 정규화 및 검증"""
        normalized = []

        for idx, cond in enumerate(conditions):
            if not isinstance(cond, dict):
                logger.warning(f"[ConditionalEdge] Invalid condition at index {idx}, skipping")
                continue

            normalized_cond = {
                "condition": cond.get("condition", {}),
                "target": cond.get("target"),
                "priority": cond.get("priority", idx),
                "name": cond.get("name", f"condition_{idx}"),
            }

            normalized_cond["type"] = self._infer_condition_type(normalized_cond["condition"])

            normalized.append(normalized_cond)

        # priority 모드일 때 우선순위 정렬
        if self.evaluation_mode == "priority":
            normalized.sort(key=lambda x: x["priority"])

        return normalized

    async def traverse(self, context: dict[str, Any]) -> list[str]:
        """
        조건 평가를 통한 다음 노드 결정

        Args:
            context: 실행 컨텍스트

        Returns:
            조건을 만족하는 노드 ID 리스트
        """
        matched_targets = []

        for cond_info in self.conditions:
            if await self._evaluate_condition_value(cond_info["condition"], context, cond_info["type"]):
                target = cond_info["target"]
                logger.info(f"[ConditionalEdge] Condition '{cond_info['name']}' matched -> {target}")

                if self.evaluation_mode in ["first_match", "priority"]:
                    # first_match: 첫 번째 매치 반환
                    # priority: 우선순위 정렬 후 첫 번째 매치 반환 (이미 정렬됨)
                    return [target] if target else []
                else:
                    # all_matches: 모든 매치 수집
                    if target:
                        matched_targets.append(target)

        # all_matches 모드
        if matched_targets:
            return matched_targets

        # 기본값
        if self.default_node_id:
            logger.info(f"[ConditionalEdge] No conditions matched, using default: {self.default_node_id}")
            return [self.default_node_id]

        logger.info("[ConditionalEdge] No conditions matched and no default, ending")
        return []

    def register_custom_evaluator(self, name: str, evaluator: Callable):
        """커스텀 평가 함수 등록"""
        self.custom_evaluators[name] = evaluator
