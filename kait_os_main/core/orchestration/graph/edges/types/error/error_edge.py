# 파일명: core/orchestration/graph/edges/error.py
"""
ErrorEdge - 에러 처리 엣지
노드 실행 실패 시 에러 핸들링 경로를 제공
"""

import logging
from enum import Enum
from typing import Any

from kait_os_main.core.config import config
from kait_os_main.core.orchestration.graph.edges.base import EdgeBase
from kait_os_main.core.orchestration.graph.execution.context_keys import (
    COMPENSATION_REQUIRED,
    ERROR,
    ERROR_HANDLED,
    ERROR_IGNORED,
    ERROR_RETRY_STATE_KEY_PREFIX,
    ERROR_STRATEGY,
    FAILED_NODE_ID,
    IGNORED_ERROR,
    IS_RETRY,
    ORIGINAL_ERROR,
    PIPELINE_SHOULD_STOP,
    EXECUTED_NODES,
    PIPELINE_RUN_CACHE,
    RETRIES_EXHAUSTED,
    RETRY_COUNT,
    RETRY_DELAY,
    NODE_OUTPUTS,
)

logger = logging.getLogger(__name__)


class ErrorStrategy(Enum):
    """에러 처리 전략"""

    FAIL_FAST = "fail_fast"  # 즉시 실패 (파이프라인 종료)
    RETRY = "retry"  # 재시도 후 실패 시 에러 노드로
    FALLBACK = "fallback"  # 즉시 fallback 노드로
    IGNORE = "ignore"  # 에러 무시하고 다음 노드로
    COMPENSATE = "compensate"  # 보상 트랜잭션 실행


class ErrorEdge(EdgeBase):
    """
    에러 엣지 - 노드 실행 실패 시 라우팅

    특징:
    - 에러 타입별 다른 핸들러 지정
    - 재시도 로직 내장
    - 보상 트랜잭션 지원
    - 에러 컨텍스트 전달
    """

    def __init__(
        self,
        source_node_id: str,
        error_node_id: str,  # 에러 시 이동할 노드
        strategy: str = "fallback",
        retry_count: int = 0,  # 재시도 횟수 (0 = 재시도 안함)
        retry_delay: float = 1.0,  # 재시도 간격 (초)
        error_types: list[str] | None = None,  # 처리할 에러 타입 (None = 모든 에러)
        continue_node_id: str | None = None,  # 에러 처리 후 계속할 노드
        metadata: dict[str, Any] = None,
    ):
        """
        Args:
            source_node_id: 출발 노드 ID
            error_node_id: 에러 발생 시 이동할 노드
            strategy: 에러 처리 전략
            retry_count: 재시도 횟수
            retry_delay: 재시도 간격
            error_types: 처리할 에러 타입 리스트
            continue_node_id: 에러 처리 후 계속할 노드
            metadata: 엣지 메타데이터
        """
        super().__init__(source_node_id, metadata)
        self.error_node_id = error_node_id
        self.strategy = ErrorStrategy(strategy)
        self.retry_count = retry_count
        self.retry_delay = retry_delay
        self.error_types = error_types  # None이면 모든 에러 처리
        self.continue_node_id = continue_node_id
        self.priority = config.EDGE_PRIORITY_ERROR  # 에러는 최우선

        # 재시도 상태 (run_cache로 관리)
        self._retry_state_key = f"{ERROR_RETRY_STATE_KEY_PREFIX}{source_node_id}"

    async def traverse(self, context: dict[str, Any]) -> list[str]:
        """
        에러 상태 확인 및 라우팅

        에러 엣지는 정상 실행 시에는 평가되지 않음.
        GraphExecutor가 에러 발생 시에만 이 엣지를 평가.

        Args:
            context: 실행 컨텍스트 (에러 정보 포함)

        Returns:
            다음 노드 ID 리스트
        """
        error_info = context.get(ERROR)

        if not error_info:
            # 에러가 없으면 이 엣지는 건너뜀
            return []

        error_type = error_info.get("type", "unknown")
        error_message = error_info.get("message", "")

        # 특정 에러 타입만 처리하는 경우
        if self.error_types and error_type not in self.error_types:
            logger.debug(f"[ErrorEdge] Error type '{error_type}' not in handled types: {self.error_types}")
            return []

        logger.info(f"[ErrorEdge] Handling error: {error_type} - {error_message[:100]}")

        # 전략에 따른 처리
        if self.strategy == ErrorStrategy.FAIL_FAST:
            return await self._handle_fail_fast(context, error_info)
        elif self.strategy == ErrorStrategy.RETRY:
            return await self._handle_retry(context, error_info)
        elif self.strategy == ErrorStrategy.FALLBACK:
            return await self._handle_fallback(context, error_info)
        elif self.strategy == ErrorStrategy.IGNORE:
            return await self._handle_ignore(context, error_info)
        elif self.strategy == ErrorStrategy.COMPENSATE:
            return await self._handle_compensate(context, error_info)
        else:
            return [self.error_node_id]

    async def _handle_fail_fast(self, context: dict, error_info: dict) -> list[str]:
        """즉시 실패 - 에러 노드로 이동 후 파이프라인 종료"""
        context[PIPELINE_SHOULD_STOP] = True
        context[ERROR_HANDLED] = True
        context[ERROR_STRATEGY] = "fail_fast"

        logger.info("[ErrorEdge] FAIL_FAST: Moving to error node and stopping pipeline")
        return [self.error_node_id]

    async def _handle_retry(self, context: dict, error_info: dict) -> list[str]:
        """재시도 전략"""
        run_cache = context.get(PIPELINE_RUN_CACHE)
        if not isinstance(run_cache, dict):
            run_cache = {}
            context[PIPELINE_RUN_CACHE] = run_cache
        retry_state = run_cache.get(self._retry_state_key, {"count": 0})

        if retry_state["count"] < self.retry_count:
            # 재시도
            retry_state["count"] += 1
            run_cache[self._retry_state_key] = retry_state

            logger.info(f"[ErrorEdge] RETRY {retry_state['count']}/{self.retry_count}: Retrying source node")

            # 재시도 지연 정보 전달
            context[RETRY_DELAY] = self.retry_delay
            context[IS_RETRY] = True
            context[RETRY_COUNT] = retry_state["count"]

            # 소스 노드로 다시 돌아감
            return [self.source_node_id]
        else:
            # 재시도 소진 - 에러 노드로
            logger.info(f"[ErrorEdge] RETRY exhausted ({self.retry_count}): Moving to error node")

            # 재시도 상태 정리
            run_cache.pop(self._retry_state_key, None)
            context[ERROR_HANDLED] = True
            context[RETRIES_EXHAUSTED] = True

            return [self.error_node_id]

    async def _handle_fallback(self, context: dict, error_info: dict) -> list[str]:
        """Fallback 전략 - 에러 노드로 이동"""
        context[ERROR_HANDLED] = True
        context[ERROR_STRATEGY] = "fallback"

        # 에러 정보를 에러 노드에서 사용할 수 있게 전달
        context[ORIGINAL_ERROR] = error_info
        context[FAILED_NODE_ID] = self.source_node_id

        logger.info(f"[ErrorEdge] FALLBACK: Moving to error node '{self.error_node_id}'")
        return [self.error_node_id]

    async def _handle_ignore(self, context: dict, error_info: dict) -> list[str]:
        """에러 무시 - 다음 노드로 계속"""
        context[ERROR_IGNORED] = True
        context[IGNORED_ERROR] = error_info

        if self.continue_node_id:
            logger.info(f"[ErrorEdge] IGNORE: Continuing to '{self.continue_node_id}'")
            return [self.continue_node_id]
        else:
            # continue_node_id가 없으면 빈 리스트 반환 (파이프라인 종료)
            logger.info("[ErrorEdge] IGNORE: No continue node, ending pipeline")
            return []

    async def _handle_compensate(self, context: dict, error_info: dict) -> list[str]:
        """보상 트랜잭션 - 에러 노드에서 롤백/정리 수행"""
        context[COMPENSATION_REQUIRED] = True
        context[FAILED_NODE_ID] = self.source_node_id
        context[ORIGINAL_ERROR] = error_info

        # 이전에 실행된 노드들의 정보 전달 (롤백용)
        run_cache = context.get(PIPELINE_RUN_CACHE)
        if not isinstance(run_cache, dict):
            run_cache = {}
            context[PIPELINE_RUN_CACHE] = run_cache
        context[EXECUTED_NODES] = list(run_cache.get(NODE_OUTPUTS, {}).keys())

        logger.info("[ErrorEdge] COMPENSATE: Moving to error node for rollback")
        return [self.error_node_id]

    def get_error_info(self) -> dict[str, Any]:
        """에러 엣지 정보"""
        return {
            "type": "error",
            "source": self.source_node_id,
            "error_node": self.error_node_id,
            "strategy": self.strategy.value,
            "retry_count": self.retry_count,
            "error_types": self.error_types,
            "continue_node": self.continue_node_id,
        }

    def should_handle(self, error_type: str) -> bool:
        """이 에러 엣지가 해당 에러 타입을 처리해야 하는지"""
        if self.error_types is None:
            return True
        return error_type in self.error_types
