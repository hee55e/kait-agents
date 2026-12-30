"""
StateEmitter facade.

Public import path compatibility:
`kait_os_main.core.common.state_emitter`
"""

from __future__ import annotations

from .state_emitter_parts import (
    SSECallback,
    StateEmitter,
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
