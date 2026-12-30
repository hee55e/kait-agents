from __future__ import annotations

import os
from typing import Any

from kait_os_main.core.llm_direct.providers.kimi.formula import (
    DEFAULT_MOONSHOT_BASE_URL,
    KimiFormulaContractError,
    KimiFormulaService,
)
from kait_os_main.core.runtime.api_key_manager import APIKeyManager
from kait_os_main.tools.tool_context import get_client_secrets

from ..base import BaseHandler, HandlerContext


class KimiFormulaHandler(BaseHandler):
    """Execute an official Moonshot Formula function through its Fiber endpoint."""

    PROVIDER_TYPES = {"kimi_formula"}
    CATEGORY = "context"

    @staticmethod
    async def _resolve_api_key(context: HandlerContext) -> str | None:
        secrets = get_client_secrets() or {}
        for key_name in ("MOONSHOT_API_KEY", "KIMI_API_KEY"):
            value = str(secrets.get(key_name) or "").strip()
            if value:
                return value

        user_id = context.user_id if context is not None else None
        db = context.db if context is not None else None
        key = await APIKeyManager.get_api_key("moonshot", user_id=user_id, db=db)
        if key:
            return key
        return os.getenv("KIMI_API_KEY") or os.getenv("MOONSHOT_API_KEY")

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any],
        context: HandlerContext,
    ) -> str:
        formula_uri = str(provider.get("formula_uri") or "").strip()
        function_name = str(
            provider.get("function_name") or manual.get("name") or ""
        ).strip()
        if not formula_uri or not function_name:
            raise KimiFormulaContractError(
                "Formula manual requires formula_uri and function_name"
            )

        api_key = await self._resolve_api_key(context)
        if not api_key:
            raise KimiFormulaContractError(
                "Formula execution requires MOONSHOT_API_KEY or KIMI_API_KEY"
            )

        base_url = str(
            provider.get("base_url") or DEFAULT_MOONSHOT_BASE_URL
        ).strip().rstrip("/")
        service = KimiFormulaService(
            api_key=api_key,
            base_url=base_url,
            timeout_seconds=self.timeout_seconds,
        )
        return await service.execute(
            formula_uri=formula_uri,
            function_name=function_name,
            arguments=dict(args or {}),
        )
