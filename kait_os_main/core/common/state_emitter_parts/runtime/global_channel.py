"""Global-channel helper functions for StateEmitter."""

from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.common.events import EventType, ExecutionEvent

from ..contracts import StateEventChannelPort
from ..core import StateEmitter

logger = logging.getLogger(__name__)

_global_channel: StateEventChannelPort | None = None


def set_global_channel(channel: StateEventChannelPort) -> None:
    """Set global state channel (typically at app startup)."""
    global _global_channel
    _global_channel = channel


def get_global_channel() -> StateEventChannelPort | None:
    """Return global state channel."""
    return _global_channel


async def emit_to_global_channel(
    user_id: str,
    event_type: EventType,
    data: dict[str, Any] | None = None,
    execution_id: str | None = None,
) -> None:
    """Emit an ExecutionEvent directly to global channel."""
    if _global_channel is None:
        logger.debug("Global channel not set, skipping event: %s", event_type)
        return

    event = ExecutionEvent(
        event_type=event_type,
        data=data or {},
        execution_id=execution_id,
    )
    await _global_channel.publish(user_id, event)


def create_emitter_for_user(
    user_id: str,
    execution_id: str | None = None,
) -> StateEmitter:
    """Create user-scoped StateEmitter backed by global channel."""
    return StateEmitter(
        global_channel=_global_channel,
        user_id=user_id,
        execution_id=execution_id,
    )


async def emit_connector_event(
    user_id: str,
    action: str,
    connector_id: str,
    connector_type: str,
    data: dict[str, Any] | None = None,
) -> None:
    """Emit a standardized connector lifecycle event."""
    event_map = {
        "connected": EventType.CONNECTOR_CONNECTED,
        "disconnected": EventType.CONNECTOR_DISCONNECTED,
        "updated": EventType.CONNECTOR_UPDATED,
    }
    event_type = event_map.get(action)
    if not event_type:
        logger.warning("[StateEmitter] Invalid connector action: %s", action)
        return

    payload = {
        "connector_id": connector_id,
        "connector_type": connector_type,
        **(data or {}),
    }

    await emit_to_global_channel(user_id, event_type, payload)
