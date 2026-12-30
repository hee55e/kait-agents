"""Core abstractions for KAIT trigger handlers."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from kait_os_main.schemas.cognitive_architecture import TriggerDefinition

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kait_os_main.services.events.event_bus_listener_service import EventBusListenerService
    from kait_os_main.services.events.webhook_service import WebhookService
    from kait_os_main.services.execution.scheduler_service import SchedulerService

logger = logging.getLogger(__name__)

TriggerDispatchCallable = Callable[[UUID, TriggerDefinition, dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True)
class TriggerContext:
    """Contextual information required to execute a trigger."""

    ai_instance_id: UUID
    user_id: UUID | None = None
    schedule_last_triggered_at_by_trigger_id: dict[str, datetime] = field(default_factory=dict)

    def get_schedule_last_triggered_at(self, trigger_id: str) -> datetime | None:
        return self.schedule_last_triggered_at_by_trigger_id.get(trigger_id)


@dataclass
class TriggerServiceContext:
    """Holds optional service dependencies available to trigger handlers."""

    scheduler_service: SchedulerService | None = None
    event_bus_service: EventBusListenerService | None = None
    webhook_service: WebhookService | None = None


class TriggerHandler(ABC):
    """Base class for runtime trigger handlers."""

    def __init__(self, definition: TriggerDefinition, context: TriggerContext):
        self.definition = definition
        self.context = context

    @property
    def trigger_id(self) -> str:
        return self.definition.trigger_id

    @property
    def trigger_type(self) -> str:
        return (self.definition.type or "").lower()

    def get_start_node_id(self) -> str | None:
        start_node_id = self.definition.config.get("start_node_id")
        if isinstance(start_node_id, str) and start_node_id:
            return start_node_id
        return None

    def get_input_payload(self) -> dict[str, Any]:
        payload = self.definition.config.get("input_payload")
        merged = dict(payload) if isinstance(payload, dict) else {}

        # Top-level session selectors are mirrored into runtime payload for consistency.
        session_id = self.definition.config.get("session_id")
        if isinstance(session_id, str) and session_id.strip():
            merged.setdefault("session_id", session_id.strip())

        world_session_id = self.definition.config.get("world_session_id")
        if isinstance(world_session_id, str) and world_session_id.strip():
            merged.setdefault("world_session_id", world_session_id.strip())

        return merged

    async def register(
        self,
        services: TriggerServiceContext,
        dispatch: TriggerDispatchCallable,
    ) -> bool:
        """Register the trigger with the runtime services."""

        try:
            return await self._register_impl(services=services, dispatch=dispatch)
        except Exception:  # pragma: no cover - defensive logging
            logger.exception("Failed to register trigger %s", self.trigger_id)
            return False

    @abstractmethod
    async def _register_impl(
        self,
        *,
        services: TriggerServiceContext,
        dispatch: TriggerDispatchCallable,
    ) -> bool:
        """Implement registration for the concrete trigger type."""

    async def fire(self, dispatch: TriggerDispatchCallable, payload_override: dict[str, Any] | None = None) -> None:
        """Execute the trigger immediately for manual invocations."""

        payload = self.get_input_payload().copy()
        if payload_override:
            payload.update(payload_override)
        await dispatch(self.context.ai_instance_id, self.definition, payload)
