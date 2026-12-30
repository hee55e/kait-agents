"""Internal implementation package for the state_emitter facade."""

from .contracts import SSECallback
from .core import StateEmitter
from .runtime import (
    StateEmitterMixin,
    create_emitter_for_user,
    emit_connector_event,
    emit_to_global_channel,
    get_global_channel,
    set_global_channel,
)

__all__ = [
    "SSECallback",
    "StateEmitter",
    "StateEmitterMixin",
    "set_global_channel",
    "get_global_channel",
    "emit_to_global_channel",
    "create_emitter_for_user",
    "emit_connector_event",
]
