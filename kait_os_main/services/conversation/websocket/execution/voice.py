"""Public voice mixin composition for websocket service."""

from __future__ import annotations

from .voice_interrupt import WebSocketVoiceInterruptMixin
from .voice_realtime import WebSocketVoiceRealtimeMixin
from .voice_turn import WebSocketVoiceTurnMixin
from .voice_types import VoiceTurnContext


class WebSocketVoiceMixin(WebSocketVoiceTurnMixin, WebSocketVoiceInterruptMixin, WebSocketVoiceRealtimeMixin):
    """Composed voice lifecycle mixin for websocket runtime."""


__all__ = ["WebSocketVoiceMixin", "VoiceTurnContext"]
