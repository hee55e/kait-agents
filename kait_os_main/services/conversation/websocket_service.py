"""Public websocket service facade for conversation routers."""

from .websocket import WebSocketAuthError, WebSocketService

__all__ = ["WebSocketAuthError", "WebSocketService"]
