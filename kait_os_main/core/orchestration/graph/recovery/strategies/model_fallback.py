from __future__ import annotations

import logging

from ..patterns import ErrorCategory
from .base import RecoveryContext, RecoveryStrategy, StrategyResult
from kait_os_main.core.common.path_usage_observability import record_path_usage

logger = logging.getLogger(__name__)


class ModelFallbackStrategy(RecoveryStrategy):
    """모델 폴백 전략 (대체 LLM 모델 사용)"""

    # 모델 폴백 체인
    DEFAULT_FALLBACK_CHAIN = {
        "gpt-4o": ["gpt-4o-mini", "gpt-3.5-turbo"],
        "gpt-4-turbo": ["gpt-4o", "gpt-4o-mini"],
        "claude-3-opus": ["claude-3-sonnet", "claude-3-haiku"],
        "claude-3-sonnet": ["claude-3-haiku", "claude-3-5-sonnet"],
        "gemini-1.5-pro": ["gemini-1.5-flash", "gemini-1.0-pro"],
    }

    def __init__(
        self,
        fallback_chain: dict[str, list[str]] | None = None,
    ):
        self.fallback_chain = fallback_chain or self.DEFAULT_FALLBACK_CHAIN
        self._used_models: dict[str, set[str]] = {}  # node_id -> used models

    @property
    def name(self) -> str:
        return "model_fallback"

    @property
    def priority(self) -> int:
        return 90

    def can_handle(self, ctx: RecoveryContext) -> bool:
        if ctx.error_category not in [ErrorCategory.LLM_ERROR, ErrorCategory.RATE_LIMITED]:
            return False

        # 현재 모델 확인
        config = ctx.node_data.get("config") or ctx.node_data.get("llm_config") or {}
        current_model = config.get("model") or ctx.node_data.get("model")

        if not current_model:
            return False

        # 폴백 체인에 있는지 확인
        for chain_key in self.fallback_chain:
            if current_model.startswith(chain_key) or chain_key in current_model:
                # 사용 가능한 폴백이 있는지 확인
                used = self._used_models.get(ctx.node_id, set())
                fallbacks = self.fallback_chain[chain_key]
                available = [model for model in fallbacks if model not in used]
                if available:
                    return True

        return False

    async def execute(self, ctx: RecoveryContext) -> StrategyResult:
        record_path_usage(
            "fallback_strategy_invocation",
            "recovery.strategies.ModelFallbackStrategy.execute",
            detail=ctx.node_id,
        )
        config = ctx.node_data.get("config") or ctx.node_data.get("llm_config") or {}
        current_model = config.get("model") or ctx.node_data.get("model")

        # 폴백 모델 찾기
        fallback_model = None
        for chain_key, fallbacks in self.fallback_chain.items():
            if current_model.startswith(chain_key) or chain_key in current_model:
                used = self._used_models.get(ctx.node_id, set())
                used.add(current_model)
                self._used_models[ctx.node_id] = used

                available = [model for model in fallbacks if model not in used]
                if available:
                    fallback_model = available[0]
                    break

        if not fallback_model:
            return StrategyResult(
                success=False,
                action_taken="no_fallback_model",
                should_continue=False,
                message="사용 가능한 폴백 모델 없음",
            )

        logger.info(
            "[ModelFallbackStrategy] Falling back from '%s' to '%s' for node '%s'",
            current_model,
            fallback_model,
            ctx.node_id,
        )

        # 수정된 config 반환
        new_config = dict(config)
        new_config["model"] = fallback_model

        return StrategyResult(
            success=True,
            action_taken="model_fallback",
            should_continue=True,
            modified_config=new_config,
            message=f"모델을 '{current_model}'에서 '{fallback_model}'로 변경",
            metadata={
                "original_model": current_model,
                "fallback_model": fallback_model,
            },
        )
