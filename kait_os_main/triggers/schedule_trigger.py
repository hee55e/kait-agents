"""Schedule trigger handler."""

from __future__ import annotations

import logging

from .base import TriggerDispatchCallable, TriggerHandler, TriggerServiceContext

logger = logging.getLogger(__name__)


class ScheduleTriggerHandler(TriggerHandler):
    """Registers cron-based triggers with the scheduler service."""

    async def _register_impl(
        self,
        *,
        services: TriggerServiceContext,
        dispatch: TriggerDispatchCallable,
    ) -> bool:
        scheduler = services.scheduler_service
        if not scheduler:
            logger.warning(
                "Schedule trigger '%s' cannot be registered without SchedulerService",
                self.trigger_id,
            )
            return False

        async def _callback() -> None:
            await self.fire(dispatch)

        registered = await scheduler.register_schedule(
            ai_instance_id=self.context.ai_instance_id,
            trigger=self.definition,
            callback=_callback,
            last_triggered_at=self.context.get_schedule_last_triggered_at(self.trigger_id),
            distributed_ownership=True,
        )
        if not registered:
            return False
        scheduler.start()
        return True
