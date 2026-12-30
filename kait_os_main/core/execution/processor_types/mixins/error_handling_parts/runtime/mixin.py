from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, TypeVar

from kait_os_main.core.common.enums import ErrorHandling

from ..contracts import ErrorResult

logger = logging.getLogger(__name__)

T = TypeVar("T")


class ErrorHandlingMixin:
    """
    프로세서 에러 처리 믹스인.
    """

    def get_error_handling_strategy(self, config: dict[str, Any]) -> ErrorHandling:
        strategy = config.get("error_handling", "stop")
        try:
            return ErrorHandling(strategy)
        except ValueError:
            logger.warning("Unknown error_handling strategy '%s', using STOP", strategy)
            return ErrorHandling.STOP

    def handle_error(
        self,
        error: Exception,
        operation_name: str,
        config: dict[str, Any],
        context: dict[str, Any],
        error_type: str = "tool_error",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        error_msg = str(error)
        strategy = self.get_error_handling_strategy(config)
        logger.error("[ErrorHandling] %s failed: %s (strategy=%s)", operation_name, error_msg, strategy.value)

        if strategy == ErrorHandling.CONTINUE:
            return ErrorResult(
                operation_name=operation_name,
                error_message=error_msg,
                error_type=error_type,
                continued=True,
                metadata=metadata,
            ).to_dict()

        if strategy == ErrorHandling.RETRY:
            return self._handle_retry(
                operation_name=operation_name,
                error_msg=error_msg,
                error_type=error_type,
                config=config,
                context=context,
                metadata=metadata,
            )

        if strategy == ErrorHandling.FALLBACK:
            fallback_value = config.get("fallback_value")
            if fallback_value is not None:
                logger.info("[ErrorHandling] Using fallback value for %s", operation_name)
                return {
                    "result": fallback_value,
                    "type": "fallback",
                    "original_error": error_msg,
                    "tool": operation_name,
                }
            logger.warning("[ErrorHandling] No fallback_value for %s, using STOP", operation_name)

        return ErrorResult(
            operation_name=operation_name,
            error_message=error_msg,
            error_type=error_type,
            metadata=metadata,
        ).to_dict()

    def _handle_retry(
        self,
        operation_name: str,
        error_msg: str,
        error_type: str,
        config: dict[str, Any],
        context: dict[str, Any],
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        max_retries = config.get("max_retries", 3)
        retry_count = context.get("_retry_count", 0)

        if retry_count < max_retries:
            logger.info("[ErrorHandling] Retry %s (attempt %s/%s)", operation_name, retry_count + 1, max_retries)
            context["_retry_count"] = retry_count + 1
            return ErrorResult(
                operation_name=operation_name,
                error_message=error_msg,
                error_type=error_type,
                should_retry=True,
                retry_count=retry_count + 1,
                max_retries=max_retries,
                metadata=metadata,
            ).to_dict()

        logger.warning("[ErrorHandling] %s failed after %s retries", operation_name, max_retries)
        return ErrorResult(
            operation_name=operation_name,
            error_message=error_msg,
            error_type=error_type,
            retries_exhausted=True,
            max_retries=max_retries,
            metadata=metadata,
        ).to_dict()

    def should_retry(self, result: dict[str, Any]) -> bool:
        return result.get("should_retry", False)

    def reset_retry_count(self, context: dict[str, Any]) -> None:
        if "_retry_count" in context:
            del context["_retry_count"]

    async def execute_with_retry(
        self,
        operation: Callable[..., T],
        operation_name: str,
        config: dict[str, Any],
        context: dict[str, Any],
        *args: Any,
        **kwargs: Any,
    ) -> T:
        max_retries = config.get("max_retries", 3)
        strategy = self.get_error_handling_strategy(config)

        for attempt in range(max_retries + 1):
            try:
                result = await operation(*args, **kwargs)
                self.reset_retry_count(context)
                return result
            except Exception as e:
                if strategy != ErrorHandling.RETRY or attempt >= max_retries:
                    return self.handle_error(
                        error=e,
                        operation_name=operation_name,
                        config=config,
                        context=context,
                    )
                logger.info("[ErrorHandling] Retry %s (attempt %s/%s)", operation_name, attempt + 2, max_retries + 1)
                context["_retry_count"] = attempt + 1

        return self.handle_error(
            error=Exception("Max retries exceeded"),
            operation_name=operation_name,
            config=config,
            context=context,
        )
