"""Handler for API (manual) triggers."""

from __future__ import annotations

import logging

from .base import TriggerDispatchCallable, TriggerHandler, TriggerServiceContext

logger = logging.getLogger(__name__)


class ApiTriggerHandler(TriggerHandler):
    """The built-in HTTP/API trigger leaves orchestration unchanged."""

    async def _register_impl(
        self,
        *,
        services: TriggerServiceContext,
        dispatch: TriggerDispatchCallable,
    ) -> bool:
        logger.debug(
            "API trigger '%s' for AI %s registered (no additional wiring needed)",
            self.trigger_id,
            self.context.ai_instance_id,
        )
        # API triggers rely on existing HTTP entrypoints; nothing else to do.
        return True
