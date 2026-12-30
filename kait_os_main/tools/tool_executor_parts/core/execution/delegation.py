"""Execution delegation mixin for tool executor."""

from __future__ import annotations

import logging
from typing import Any
from kait_os_main.tools.handlers.registry import resolve_handler_registry_snapshot
from kait_os_main.tools.tool_executor_parts.core.operation_secret_projection import (
    project_handler_execution_context,
)

logger = logging.getLogger(__name__)


class ToolExecutorExecutionMixin:
    async def _delegate_execution(
        self,
        manual: dict[str, Any],
        args: dict[str, Any],
        provider: dict[str, Any],
        context: dict[str, Any] | None,
    ) -> Any:
        """Provider 타입에 따라 샌드박스/레지스트리/커스텀 경로로 실행."""
        provider_type = provider.get("provider_type", "").lower()
        if not provider_type:
            handler = manual.get("handler", "")
            provider_type = "native" if handler.lower() == "native" else "http"

        implementation = manual.get("implementation") or provider.get("implementation") or {}
        context = project_handler_execution_context(context)
        if implementation.get("type") == "python" and implementation.get("code"):
            return await self._execute_user_code_sandboxed(
                python_code=implementation["code"],
                args=args,
                context=context,
                manual=manual,
            )

        handler_registry = resolve_handler_registry_snapshot()
        if handler_registry.has_handler(provider_type) or provider_type in {"http", "https"}:
            return await self._execute_via_registry(
                provider_type,
                provider,
                args,
                manual,
                execution_context=context,
            )

        return await self._execute_custom_provider(provider_type, provider, args, manual)

    async def _execute_custom_provider(
        self,
        provider_type: str,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any],
    ) -> str:
        """커스텀 provider 타입 처리."""
        del provider
        from kait_os_main.core.exceptions import ToolExecutionError

        message = f"Unknown provider type: {provider_type}."
        logger.warning(message)
        raise ToolExecutionError(
            message,
            tool_name=manual.get("name", "unknown_tool"),
            tool_args=args,
            provider_type=provider_type,
        )
