"""Factory utilities for trigger handlers."""

from __future__ import annotations

from kait_os_main.schemas.cognitive_architecture import TriggerDefinition

from .base import TriggerContext, TriggerHandler


class TriggerFactory:
    """Simple registry-based factory for trigger handlers."""

    _registry: dict[str, type[TriggerHandler]] = {}

    @classmethod
    def register(cls, trigger_type: str, handler_cls: type[TriggerHandler]) -> None:
        key = (trigger_type or "").lower()
        if not key:
            return
        cls._registry[key] = handler_cls

    @classmethod
    def create(
        cls,
        definition: TriggerDefinition,
        context: TriggerContext,
    ) -> TriggerHandler | None:
        handler_cls = cls._registry.get((definition.type or "").lower())
        if not handler_cls:
            return None
        return handler_cls(definition, context)


def register_default_handlers() -> None:
    """Ensure built-in handlers are registered."""

    # Local imports avoid circular references during module import.
    from .api_trigger import ApiTriggerHandler
    from .event_bus_trigger import EventBusTriggerHandler
    from .schedule_trigger import ScheduleTriggerHandler
    from .webhook_trigger import WebhookTriggerHandler

    TriggerFactory.register("api", ApiTriggerHandler)
    TriggerFactory.register("schedule", ScheduleTriggerHandler)
    TriggerFactory.register("event_bus", EventBusTriggerHandler)
    TriggerFactory.register("event", EventBusTriggerHandler)
    TriggerFactory.register("webhook", WebhookTriggerHandler)


# Register handlers at import time.
register_default_handlers()
