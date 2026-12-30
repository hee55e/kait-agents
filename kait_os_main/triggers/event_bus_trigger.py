"""Event bus trigger handler."""

from __future__ import annotations

import logging

from .base import TriggerDispatchCallable, TriggerHandler, TriggerServiceContext

logger = logging.getLogger(__name__)


class EventBusTriggerHandler(TriggerHandler):
    """Registers event-bus subscriptions for triggers."""

    async def _register_impl(
        self,
        *,
        services: TriggerServiceContext,
        dispatch: TriggerDispatchCallable,
    ) -> bool:
        event_bus = services.event_bus_service
        if not event_bus:
            logger.warning(
                "Event bus trigger '%s' cannot be registered without EventBusListenerService",
                self.trigger_id,
            )
            return False

        topic = self.definition.config.get("topic")
        if not topic:
            logger.warning(
                "Event bus trigger '%s' missing topic in config",
                self.trigger_id,
            )
            return False

        async def _callback(message: dict[str, object]):
            payload_override = message if isinstance(message, dict) else {}
            await self.fire(dispatch, payload_override=payload_override)

        subscriber_id = f"{self.context.ai_instance_id}:{self.trigger_id}"
        await event_bus.subscribe(
            topic,
            _callback,
            subscriber_id=subscriber_id,
            owner_user_id=self.context.user_id,
        )
        return True
