from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from .base import RecoveryContext, RecoveryStrategy, StrategyResult

logger = logging.getLogger(__name__)

# A bare "token" keyword also matched "...without a final assistant output token"
# (NoFinalResponseTokenError, 2026-12-18 03:20Z), so the strategy claimed a
# non-length failure and truncated the input by half. Keep only length wording.
_LENGTH_ERROR_KEYWORDS = ("length", "too long", "max_tokens", "max tokens", "exceed", "limit")


class TransformStrategy(RecoveryStrategy):
    """변환 전략 (입력 변환 후 재시도)"""

    def __init__(
        self,
        transformer: Callable[[Any, RecoveryContext], Any] | None = None,
        truncate_on_length_error: bool = True,
        max_truncation_ratio: float = 0.5,
    ):
        """
        Args:
            transformer: 입력 변환 함수
            truncate_on_length_error: 길이 에러 시 자동 잘라내기
            max_truncation_ratio: 최대 잘라내기 비율 (0.5 = 50%)
        """
        self.transformer = transformer
        self.truncate_on_length_error = truncate_on_length_error
        self.max_truncation_ratio = max_truncation_ratio

    @property
    def name(self) -> str:
        return "transform"

    @property
    def priority(self) -> int:
        return 120  # 재시도보다 우선 실행되어야 함 (길이 에러는 재시도해도 실패하므로)

    @staticmethod
    def _is_length_related_error(error: Exception) -> bool:
        error_text = str(error).lower()
        return any(keyword in error_text for keyword in _LENGTH_ERROR_KEYWORDS)

    def can_handle(self, ctx: RecoveryContext) -> bool:
        # 길이 관련 에러
        if self.truncate_on_length_error and self._is_length_related_error(ctx.error):
            return True

        # 커스텀 트랜스포머가 있는 경우
        if self.transformer is not None:
            return True

        return False

    async def execute(self, ctx: RecoveryContext) -> StrategyResult:
        # 길이 에러 처리
        if self.truncate_on_length_error and self._is_length_related_error(ctx.error):
            if ctx.execution_context:
                current_input = getattr(ctx.execution_context, "current_input", "")
                if isinstance(current_input, str) and len(current_input) > 100:
                    # 입력을 잘라냄
                    new_length = int(len(current_input) * (1 - self.max_truncation_ratio))
                    truncated = current_input[:new_length]

                    logger.info(
                        "[TransformStrategy] Truncating input from %d to %d chars", len(current_input), len(truncated)
                    )

                    return StrategyResult(
                        success=True,
                        action_taken="truncate",
                        should_continue=True,
                        modified_input=truncated,
                        message=f"입력을 {len(current_input)}에서 {len(truncated)} 문자로 잘라냄",
                        metadata={
                            "original_length": len(current_input),
                            "new_length": len(truncated),
                        },
                    )

        # 커스텀 트랜스포머 적용
        if self.transformer is not None:
            try:
                if ctx.execution_context:
                    current_input = getattr(ctx.execution_context, "current_input", None)
                    transformed = self.transformer(current_input, ctx)

                    return StrategyResult(
                        success=True,
                        action_taken="transform",
                        should_continue=True,
                        modified_input=transformed,
                        message="입력 변환 완료",
                    )
            except Exception as e:
                logger.warning("[TransformStrategy] Transform failed: %s", e)

        return StrategyResult(
            success=False,
            action_taken="transform_failed",
            should_continue=False,
            message="변환 실패",
        )
