from __future__ import annotations

import logging
from typing import Any

from ..patterns import ErrorCategory
from .base import RecoveryContext, RecoveryStrategy, StrategyResult
from kait_os_main.core.common.path_usage_observability import record_path_usage

logger = logging.getLogger(__name__)


class FallbackStrategy(RecoveryStrategy):
    """폴백 전략 (대체 값 또는 대체 노드)"""

    def __init__(
        self,
        fallback_value: Any | None = None,
        fallback_node_id: str | None = None,
        fallback_config: dict[str, Any] | None = None,
        applicable_categories: list[ErrorCategory] | None = None,
    ):
        """
        Args:
            fallback_value: 대체 값 (노드 출력으로 사용)
            fallback_node_id: 대체 노드 ID
            fallback_config: 대체 설정
            applicable_categories: 적용 가능한 에러 카테고리들
        """
        self.fallback_value = fallback_value
        self.fallback_node_id = fallback_node_id
        self.fallback_config = fallback_config
        self.applicable_categories = applicable_categories or [
            ErrorCategory.LLM_ERROR,
            ErrorCategory.API_ERROR,
            ErrorCategory.TOOL_ERROR,
        ]

    @property
    def name(self) -> str:
        return "fallback"

    @property
    def priority(self) -> int:
        return 80

    def can_handle(self, ctx: RecoveryContext) -> bool:
        return ctx.error_category in self.applicable_categories and (
            self.fallback_value is not None or self.fallback_node_id is not None or self.fallback_config is not None
        )

    async def execute(self, ctx: RecoveryContext) -> StrategyResult:
        record_path_usage(
            "fallback_strategy_invocation",
            "recovery.strategies.FallbackStrategy.execute",
            detail=ctx.node_id,
        )
        if self.fallback_value is not None:
            logger.info("[FallbackStrategy] Using fallback value for node '%s'", ctx.node_id)
            return StrategyResult(
                success=True,
                action_taken="fallback_value",
                output=self.fallback_value,
                should_continue=True,
                message="대체 값 사용",
            )

        if self.fallback_config is not None:
            logger.info("[FallbackStrategy] Using fallback config for node '%s'", ctx.node_id)
            return StrategyResult(
                success=True,
                action_taken="fallback_config",
                should_continue=True,
                modified_config=self.fallback_config,
                message="대체 설정으로 재시도",
            )

        if self.fallback_node_id is not None:
            logger.info("[FallbackStrategy] Redirecting to fallback node '%s'", self.fallback_node_id)
            return StrategyResult(
                success=True,
                action_taken="fallback_node",
                should_continue=True,
                message=f"대체 노드 '{self.fallback_node_id}'로 전환",
                metadata={"fallback_node_id": self.fallback_node_id},
            )

        return StrategyResult(
            success=False,
            action_taken="fallback_failed",
            should_continue=False,
            message="폴백 옵션 없음",
        )
