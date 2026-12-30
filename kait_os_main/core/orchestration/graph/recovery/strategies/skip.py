from __future__ import annotations

import logging
from typing import Any

from ..patterns import ErrorCategory
from .base import RecoveryContext, RecoveryStrategy, StrategyResult

logger = logging.getLogger(__name__)


class SkipStrategy(RecoveryStrategy):
    """스킵 전략 (노드 건너뛰기)"""

    def __init__(
        self,
        skip_value: Any | None = None,
        skippable_categories: list[ErrorCategory] | None = None,
    ):
        """
        Args:
            skip_value: 스킵 시 사용할 기본 출력 값
            skippable_categories: 스킵 가능한 에러 카테고리들
        """
        self.skip_value = skip_value
        self.skippable_categories = skippable_categories or [
            ErrorCategory.VALIDATION_ERROR,
            ErrorCategory.DATA_ERROR,
            ErrorCategory.TOOL_ERROR,
        ]

    @property
    def name(self) -> str:
        return "skip"

    @property
    def priority(self) -> int:
        return 50

    def can_handle(self, ctx: RecoveryContext) -> bool:
        # 마지막 시도이거나 스킵 가능한 카테고리일 때
        return ctx.is_last_attempt or ctx.error_category in self.skippable_categories

    async def execute(self, ctx: RecoveryContext) -> StrategyResult:
        logger.info("[SkipStrategy] Skipping node '%s' due to error: %s", ctx.node_id, type(ctx.error).__name__)

        output = self.skip_value
        if output is None:
            # 이전 입력을 그대로 전달
            if ctx.execution_context:
                output = getattr(ctx.execution_context, "current_input", None)

        return StrategyResult(
            success=True,
            action_taken="skip",
            output=output,
            should_continue=True,
            message=f"노드 '{ctx.node_id}' 건너뜀",
            metadata={"error_type": type(ctx.error).__name__},
        )
