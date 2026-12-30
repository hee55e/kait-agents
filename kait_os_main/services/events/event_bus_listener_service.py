"""Event bus listener service used to hook trigger definitions."""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)

EventCallback = Callable[[dict[str, Any]], Awaitable[None]]


# The authenticated ``/events/emit`` endpoint is a user-facing test ingress,
# not a trusted runtime producer. These top-level fields belong to the
# server-owned execution/admission envelope and must not replace values from a
# persisted trigger definition.
_RESERVED_PUBLIC_EVENT_PAYLOAD_KEYS = frozenset(
    {
        "_trigger_execution_id",
        "account_id",
        "actor",
        "ai_instance_id",
        "chat_session_id",
        "delegation",
        "durable_owner_input_boundary",
        "durable_actor_input_boundary",
        "execution_id",
        "goal_continuation",
        "goal_continue",
        "input_injection_owner",
        "owner_profile_id",
        "owner_user_id",
        "parent_execution_id",
        "parent_tool_call_id",
        "processor_termination",
        "projection_kind",
        "projection_source",
        "result_digest",
        "result_ssot",
        "runtime_wake",
        "session_binding",
        "session_id",
        "source",
        "start_node_id",
        "target_execution_id",
        "ticket_id",
        "tool_call_id",
        "user_id",
        "worker_execution_id",
        "worker_fact_result_digest",
        "worker_fact_result_ssot",
        "worker_fact_terminal_parent_continuation",
        "world_session_id",
    }
)


def sanitize_public_event_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Remove server-owned authority fields from public test-event data."""

    if not isinstance(payload, dict):
        return {}
    return {
        str(key): value
        for key, value in payload.items()
        if str(key).strip().lower() not in _RESERVED_PUBLIC_EVENT_PAYLOAD_KEYS
    }


class EventBusListenerService:
    """In-memory pub/sub facade until a real event bus is connected."""

    def __init__(self) -> None:
        self._subscriptions: defaultdict[str, dict[str, EventCallback]] = defaultdict(dict)
        self._subscription_owner_user_ids: defaultdict[str, dict[str, str]] = defaultdict(dict)

    async def subscribe(
        self,
        topic: str,
        callback: EventCallback,
        subscriber_id: str | None = None,
        *,
        owner_user_id: UUID | str | None = None,
    ) -> str | None:
        if not topic:
            logger.warning("Cannot subscribe to empty topic")
            return None

        has_explicit_subscriber_id = bool(subscriber_id)
        if not subscriber_id:
            subscriber_id = f"cb_{id(callback)}"

        # Runtime trigger registrations use one stable ``AI:trigger`` identity.
        # When that trigger changes topic during reload, move the named
        # subscription instead of leaving a stale callback on the old topic.
        # Generated anonymous callback ids retain their historical per-topic
        # behavior.
        if has_explicit_subscriber_id:
            for existing_topic, callbacks in list(self._subscriptions.items()):
                if existing_topic == topic or subscriber_id not in callbacks:
                    continue
                callbacks.pop(subscriber_id, None)
                owners = self._subscription_owner_user_ids.get(existing_topic)
                if owners is not None:
                    owners.pop(subscriber_id, None)
                    if not owners:
                        self._subscription_owner_user_ids.pop(existing_topic, None)
                if not callbacks:
                    self._subscriptions.pop(existing_topic, None)

        self._subscriptions[topic][subscriber_id] = callback
        owner_user_id_text = str(owner_user_id or "").strip()
        if owner_user_id_text:
            self._subscription_owner_user_ids[topic][subscriber_id] = owner_user_id_text
        else:
            self._subscription_owner_user_ids.get(topic, {}).pop(subscriber_id, None)
        logger.info("Registered event-bus subscription for topic '%s' (%s)", topic, subscriber_id)
        return subscriber_id

    async def unsubscribe(self, topic: str, subscriber_id: str) -> bool:
        if not topic or not subscriber_id:
            return False
        callbacks = self._subscriptions.get(topic)
        if not callbacks or subscriber_id not in callbacks:
            return False
        callbacks.pop(subscriber_id, None)
        owners = self._subscription_owner_user_ids.get(topic)
        if owners is not None:
            owners.pop(subscriber_id, None)
            if not owners:
                self._subscription_owner_user_ids.pop(topic, None)
        if not callbacks:
            self._subscriptions.pop(topic, None)
        logger.info("Unregistered event-bus subscription for topic '%s' (%s)", topic, subscriber_id)
        return True

    def prune_subscriptions_for_instance(self, ai_instance_id: str, active_trigger_ids: set[str]) -> int:
        """Remove event-bus subscriptions that no longer exist for an AI instance."""
        if not ai_instance_id:
            return 0

        prefix = f"{ai_instance_id}:"
        removed = 0
        for topic, callbacks in list(self._subscriptions.items()):
            for subscriber_id in list(callbacks.keys()):
                if not subscriber_id.startswith(prefix):
                    continue
                trigger_id = subscriber_id[len(prefix) :]
                if trigger_id in active_trigger_ids:
                    continue
                callbacks.pop(subscriber_id, None)
                owners = self._subscription_owner_user_ids.get(topic)
                if owners is not None:
                    owners.pop(subscriber_id, None)
                removed += 1
            if not callbacks:
                self._subscriptions.pop(topic, None)
            owners = self._subscription_owner_user_ids.get(topic)
            if owners is not None and not owners:
                self._subscription_owner_user_ids.pop(topic, None)
        return removed

    async def emit(self, topic: str, payload: dict[str, Any]) -> None:
        """Utility to simulate an incoming event."""

        callbacks = list(self._subscriptions.get(topic, {}).values())
        await self._emit_callbacks(topic, payload, callbacks)

    @staticmethod
    async def _emit_callbacks(topic: str, payload: dict[str, Any], callbacks: list[EventCallback]) -> int:
        if not callbacks:
            logger.debug("No subscribers for topic '%s'", topic)
            return 0

        for callback in callbacks:
            try:
                await callback(payload)
            except Exception:  # pragma: no cover - defensive logging
                logger.exception("Event callback for topic '%s' failed", topic)
        return len(callbacks)

    async def emit_for_user(self, topic: str, payload: dict[str, Any], *, user_id: UUID | str) -> int:
        """Emit only to subscriptions owned by ``user_id``.

        This is intentionally separate from :meth:`emit`: trusted internal
        producers retain the existing all-subscriber behavior, while the
        authenticated test route cannot cross account boundaries.
        """

        user_id_text = str(user_id or "").strip()
        if not user_id_text:
            return 0
        owners = self._subscription_owner_user_ids.get(topic, {})
        callbacks_by_id = self._subscriptions.get(topic, {})
        callbacks = [
            callback
            for subscriber_id, callback in callbacks_by_id.items()
            if owners.get(subscriber_id) == user_id_text
        ]
        return await self._emit_callbacks(topic, payload, callbacks)

    def list_subscription_counts_for_user(self, user_id: UUID | str) -> dict[str, int]:
        """Return subscription counts scoped to one authenticated owner."""

        user_id_text = str(user_id or "").strip()
        if not user_id_text:
            return {}
        counts: dict[str, int] = {}
        for topic, callbacks_by_id in self._subscriptions.items():
            owners = self._subscription_owner_user_ids.get(topic, {})
            count = sum(1 for subscriber_id in callbacks_by_id if owners.get(subscriber_id) == user_id_text)
            if count:
                counts[topic] = count
        return counts
