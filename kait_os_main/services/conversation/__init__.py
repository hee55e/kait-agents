"""
대화 서비스 퍼블릭 facade.

주의:
- package import 시 무거운 의존성을 즉시 로드하지 않도록 lazy export를 사용한다.
"""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .ai_interaction import AIInteractionService as AIInteractionService
    from .input_processor import InputProcessor as InputProcessor
    from .message_persistence import MessagePersistenceService as MessagePersistenceService
    from .stream_handler import StreamHandler as StreamHandler
    from .voice import VoiceService as VoiceService
    from .websocket_service import WebSocketAuthError as WebSocketAuthError
    from .websocket_service import WebSocketService as WebSocketService

__all__ = [
    "AIInteractionService",
    "InputProcessor",
    "MessagePersistenceService",
    "StreamHandler",
    "VoiceService",
    "WebSocketAuthError",
    "WebSocketService",
]


def __getattr__(name: str) -> Any:
    if name == "AIInteractionService":
        from .ai_interaction import AIInteractionService

        return AIInteractionService
    if name == "InputProcessor":
        from .input_processor import InputProcessor

        return InputProcessor
    if name == "MessagePersistenceService":
        from .message_persistence import MessagePersistenceService

        return MessagePersistenceService
    if name == "StreamHandler":
        from .stream_handler import StreamHandler

        return StreamHandler
    if name == "VoiceService":
        from .voice import VoiceService

        return VoiceService
    if name == "WebSocketAuthError":
        from .websocket_service import WebSocketAuthError

        return WebSocketAuthError
    if name == "WebSocketService":
        from .websocket_service import WebSocketService

        return WebSocketService
    raise AttributeError(name)
