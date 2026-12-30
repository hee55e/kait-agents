from __future__ import annotations

from uuid import UUID

from kait_os_main.tools.handlers.base import HandlerContext

from .runtime_context import get_context_with_fallback, resolve_active_processor


class RuntimeContextMixin:
    def _get_context_with_fallback(self, context: HandlerContext | None) -> dict:
        return get_context_with_fallback(context)

    async def _resolve_active_processor(self, context: dict, user_id: UUID):
        return await resolve_active_processor(context, user_id)
