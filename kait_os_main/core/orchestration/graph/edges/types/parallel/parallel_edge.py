# 파일명: core/orchestration/graph/edges/parallel.py
"""
ParallelEdge - 병렬 실행 엣지
여러 노드를 동시에 실행하고 결과를 집계하는 강력한 엣지
"""

import logging
from typing import Any

from kait_os_main.core.config import config
from kait_os_main.core.orchestration.graph.edges.base import EdgeBase
from kait_os_main.core.orchestration.graph.execution.parallel_policy import (
    ParallelAggregationMode as AggregationMode,
    ParallelExecutionPolicy,
)
from kait_os_main.core.orchestration.graph.execution.context_keys import (
    PARALLEL_AGGREGATOR,
    PARALLEL_CANCEL_REMAINING,
    PARALLEL_CUSTOM,
    PARALLEL_EXECUTION,
    PARALLEL_FIRST_COMPLETED,
    PARALLEL_MAJORITY,
    PARALLEL_MAJORITY_MERGE,
    PARALLEL_MERGE,
    PARALLEL_MERGE_STRATEGY,
    PARALLEL_MIN_AGREEMENT,
    PARALLEL_MERGE_TARGET,
    PARALLEL_RACE,
    PARALLEL_SELECT_FASTEST,
    PARALLEL_WAIT_ALL,
)

logger = logging.getLogger(__name__)


class ParallelEdge(EdgeBase):
    """
    병렬 엣지 - 여러 노드를 동시에 실행

    특징:
    - 비동기 병렬 실행
    - 다양한 집계 전략
    - 타임아웃 지원
    - 부분 실패 처리
    - 결과 병합 옵션
    """

    def __init__(
        self,
        source_node_id: str,
        target_node_ids: list[str],
        aggregation_mode: str = "wait_all",
        merge_node_id: str | None = None,
        timeout_seconds: float | None = None,
        continue_on_error: bool = True,
        max_concurrent: int | None = None,
        metadata: dict[str, Any] = None,
    ):
        """
        Args:
            source_node_id: 출발 노드 ID
            target_node_ids: 병렬 실행할 노드 ID 리스트
            aggregation_mode: 집계 모드
            merge_node_id: 병렬 실행 후 결과를 병합할 노드
            timeout_seconds: 전체 병렬 실행 타임아웃
            continue_on_error: 일부 실패 시 계속 진행 여부
            max_concurrent: 최대 동시 실행 수 (None = 무제한)
            metadata: 엣지 메타데이터
        """
        super().__init__(source_node_id, metadata)
        self.target_node_ids = target_node_ids
        self.policy = ParallelExecutionPolicy.build(
            mode=aggregation_mode,
            timeout_seconds=timeout_seconds,
            continue_on_error=continue_on_error,
            max_concurrent=max_concurrent,
        )
        self.aggregation_mode = self.policy.mode
        self.merge_node_id = merge_node_id
        self.timeout_seconds = self.policy.timeout_seconds
        self.continue_on_error = self.policy.continue_on_error
        self.max_concurrent = self.policy.max_concurrent
        self.priority = config.EDGE_PRIORITY_PARALLEL  # 병렬은 세번째 평가

        # 병렬 실행 결과 저장
        self.parallel_results = {}

        # 커스텀 집계 함수
        self.custom_aggregator = None

    async def traverse(self, context: dict[str, Any]) -> list[str]:
        """
        병렬 실행 및 다음 노드 결정

        Args:
            context: 실행 컨텍스트

        Returns:
            다음 실행할 노드 ID 리스트
        """
        if not self.target_node_ids:
            logger.warning("[ParallelEdge] No target nodes to execute in parallel")
            return []

        logger.info(f"[ParallelEdge] Starting parallel execution of {len(self.target_node_ids)} nodes")

        # 병렬 실행 준비
        context[PARALLEL_EXECUTION] = {
            "mode": self.aggregation_mode.value,
            "targets": self.target_node_ids,
            "source": self.source_node_id,
        }

        # 집계 모드에 따른 처리
        if self.aggregation_mode == AggregationMode.WAIT_ALL:
            return await self._wait_all(context)
        elif self.aggregation_mode == AggregationMode.FIRST_COMPLETED:
            return await self._first_completed(context)
        elif self.aggregation_mode == AggregationMode.RACE:
            return await self._race(context)
        elif self.aggregation_mode == AggregationMode.MERGE:
            return await self._merge(context)
        raise RuntimeError(f"Unsupported parallel aggregation mode: {self.aggregation_mode.value}")

    async def _wait_all(self, context: dict[str, Any]) -> list[str]:
        """
        모든 노드 완료 대기

        실제 병렬 실행은 GraphExecutor에서 처리
        여기서는 다음 노드만 결정
        """
        # 모든 타겟 노드를 실행하도록 지시
        context[PARALLEL_WAIT_ALL] = True

        if self.merge_node_id:
            context[PARALLEL_MERGE_TARGET] = self.merge_node_id

        return self.target_node_ids

    async def _first_completed(self, context: dict[str, Any]) -> list[str]:
        """
        첫 번째 완료 노드만 사용

        나머지는 취소됨
        """
        context[PARALLEL_FIRST_COMPLETED] = True

        # GraphExecutor에게 첫 번째 완료 시 나머지 취소 지시
        context[PARALLEL_CANCEL_REMAINING] = True

        return self.target_node_ids

    async def _race(self, context: dict[str, Any]) -> list[str]:
        """
        경쟁 모드 - 가장 빠른 응답 선택

        품질이 아닌 속도 기준
        """
        context[PARALLEL_RACE] = True

        # 첫 번째 완료와 유사하지만 결과를 선택
        context[PARALLEL_SELECT_FASTEST] = True

        return self.target_node_ids

    async def _merge(self, context: dict[str, Any]) -> list[str]:
        """
        병합 모드 - 모든 결과를 하나로 합침

        병렬 실행 결과를 단일 출력으로 병합
        """
        context[PARALLEL_MERGE] = True

        if not self.merge_node_id:
            logger.warning("[ParallelEdge] Merge mode requires merge_node_id")
            return self.target_node_ids

        context[PARALLEL_MERGE_TARGET] = self.merge_node_id

        # 병렬 실행 후 병합 노드로
        context[PARALLEL_MERGE_STRATEGY] = {
            "type": "concatenate",  # 기본: 연결
            "separator": "\n---\n",
            "format": "json",  # json, text, list
        }

        return self.target_node_ids

    def set_custom_aggregator(self, aggregator_func):
        """
        커스텀 집계 함수 설정

        Args:
            aggregator_func: 결과를 집계할 함수
                            (results: List[Any]) -> Any
        """
        self.custom_aggregator = aggregator_func

    def get_parallel_info(self) -> dict[str, Any]:
        """
        병렬 실행 정보 반환

        GraphExecutor가 병렬 실행을 수행하는데 필요한 정보
        """
        return {
            "type": "parallel",
            "source": self.source_node_id,
            "targets": self.target_node_ids,
            "mode": self.aggregation_mode.value,
            "merge_target": self.merge_node_id,
            "timeout": self.timeout_seconds,
            "continue_on_error": self.continue_on_error,
            "max_concurrent": self.max_concurrent,
            "policy": self.policy,
        }
