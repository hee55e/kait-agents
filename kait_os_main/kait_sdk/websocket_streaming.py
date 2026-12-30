"""
WebSocket streaming support for KAIT SDK

Provides WebSocket-based streaming as an alternative to SSE.
"""

import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from typing import Protocol
from uuid import UUID

try:
    import websockets
except ImportError:
    WEBSOCKETS_AVAILABLE = False
    _websocket_connect = None
    ConnectionClosedBase = Exception
else:
    try:
        from websockets.asyncio.client import connect as _websocket_connect
    except ModuleNotFoundError as exc:
        if exc.name not in {"websockets.asyncio", "websockets.asyncio.client"}:
            raise
        from websockets import connect as _websocket_connect

    WEBSOCKETS_AVAILABLE = True
    ConnectionClosedBase = websockets.exceptions.ConnectionClosed


class WebSocketConnection(Protocol):
    async def send(self, message: str) -> None: ...

    async def recv(self) -> str | bytes: ...

    async def close(self) -> None: ...

from kait_os_main.kait_sdk.exceptions import AuthenticationError, KAITAPIException
from kait_os_main.kait_sdk.models import SSEEvent

logger = logging.getLogger(__name__)

TERMINAL_STREAM_EVENTS = {"pipeline_end", "pipeline_complete"}
NORMAL_WS_CLOSE_CODES = {1000, 1001}


def _classify_connection_closed(exc: Exception, *, terminal_event_received: bool) -> dict[str, object]:
    code = getattr(exc, "code", None)
    reason = getattr(exc, "reason", None)
    expected = bool(terminal_event_received or code in NORMAL_WS_CLOSE_CODES)
    return {
        "expected": expected,
        "code": code,
        "reason": reason,
    }


class WebSocketConversationClient:
    """
    WebSocket 기반 대화 스트리밍 클라이언트

    SSE 대신 WebSocket을 사용하여 양방향 통신을 지원합니다.
    """

    def __init__(self, base_url: str, token: str):
        """
        Initialize WebSocket client

        Args:
            base_url: KAIT API base URL (http://localhost:8000)
            token: JWT access token
        """
        if not WEBSOCKETS_AVAILABLE:
            raise ImportError("websockets library not installed. Install it with: pip install websockets")

        # Convert HTTP URL to WebSocket URL
        self.ws_url = base_url.replace("http://", "ws://").replace("https://", "wss://")
        self.ws_url = f"{self.ws_url.rstrip('/')}/api/v1/conversation/ws"
        self.token = token
        self.websocket: WebSocketConnection | None = None
        self._authenticated = False

    async def connect(self) -> None:
        """Connect to WebSocket server and authenticate"""
        if self.websocket is not None:
            logger.warning("WebSocket already connected")
            return

        logger.info(f"🔌 Connecting to WebSocket: {self.ws_url}")

        try:
            if _websocket_connect is None:
                raise RuntimeError("websockets connector is unavailable despite availability flag")
            self.websocket = await _websocket_connect(self.ws_url)
            logger.info("✅ WebSocket connected")

            # Send authentication
            await self._authenticate()

        except Exception as e:
            logger.error(f"❌ WebSocket connection failed: {e}")
            raise AuthenticationError(f"WebSocket connection failed: {str(e)}")

    async def _authenticate(self) -> None:
        """Authenticate with server"""
        if not self.websocket:
            raise RuntimeError("WebSocket not connected")

        auth_message = {"type": "auth", "token": self.token}

        await self.websocket.send(json.dumps(auth_message))
        logger.info("🔑 Sent authentication message")

        # Wait for authentication response
        response = await self.websocket.recv()
        event = json.loads(response)

        if event.get("event") == "authenticated":
            self._authenticated = True
            logger.info(f"✅ Authenticated as: {event['data'].get('username')}")
        elif event.get("event") == "error":
            error_msg = event.get("data", {}).get("message", "Authentication failed")
            raise AuthenticationError(error_msg)
        else:
            raise AuthenticationError(f"Unexpected auth response: {event}")

    async def stream_conversation(
        self, ai_instance_id: UUID, message: str, session_id: UUID | None = None, **kwargs
    ) -> AsyncGenerator[SSEEvent, None]:
        """
        Stream conversation via WebSocket

        Args:
            ai_instance_id: AI Instance ID
            message: User message
            session_id: Session ID (optional)
            **kwargs: Additional parameters (attachments, metadata, etc.)

        Yields:
            SSEEvent: Real-time events (same format as SSE)

        Example:
            >>> client = WebSocketConversationClient(base_url, token)
            >>> await client.connect()
            >>> async for event in client.stream_conversation(ai_id, "Hello"):
            ...     print(event.event, event.data)
            >>> await client.close()
        """
        if not self._authenticated:
            raise RuntimeError("Not authenticated. Call connect() first.")

        # Prepare request data
        request_data = {
            "ai_instance_id": str(ai_instance_id),
            "user_message": message,
            "session_id": str(session_id) if session_id else None,
            **kwargs,
        }

        # Remove None values
        request_data = {k: v for k, v in request_data.items() if v is not None}

        # Send conversation turn request
        message_to_send = {"type": "conversation_turn", "data": request_data}

        await self.websocket.send(json.dumps(message_to_send))
        logger.info(f"📨 Sent conversation request: {ai_instance_id}")

        terminal_event_received = False

        # Receive events
        try:
            while True:
                response = await self.websocket.recv()
                event_json = json.loads(response)

                event_type = event_json.get("event")
                event_data = event_json.get("data")
                if isinstance(event_data, dict):
                    normalized_event_data = event_data
                elif event_data is None:
                    normalized_event_data = {}
                else:
                    normalized_event_data = {"value": event_data}

                # Convert to SSEEvent format (compatible with existing SDK)
                sse_event = SSEEvent(event=event_type, data=normalized_event_data)

                yield sse_event

                is_idle_status_update = (
                    event_type == "pipeline_status_update"
                    and isinstance(normalized_event_data.get("status"), str)
                    and normalized_event_data.get("status", "").strip().lower() == "idle"
                )

                # Stop after terminal completion or idle transition.
                if event_type in TERMINAL_STREAM_EVENTS or is_idle_status_update:
                    terminal_event_received = True
                    logger.info(f"✅ Conversation completed: {event_type}")
                    break

                # Handle errors
                if event_type == "error":
                    error_msg = normalized_event_data.get("message", "Unknown error")
                    logger.error(f"❌ Server error: {error_msg}")
                    raise KAITAPIException(status_code=500, detail=error_msg)

        except ConnectionClosedBase as exc:
            close_info = _classify_connection_closed(exc, terminal_event_received=terminal_event_received)
            close_code = close_info.get("code")
            close_reason = close_info.get("reason")
            if close_info.get("expected"):
                logger.info(
                    "🔌 WebSocket connection closed by server (expected): code=%s reason=%s terminal_event=%s",
                    close_code,
                    close_reason,
                    terminal_event_received,
                )
                return

            detail = (
                "WebSocket closed unexpectedly before terminal event "
                f"(code={close_code}, reason={close_reason})."
            )
            logger.warning("🔌 %s", detail)
            raise KAITAPIException(status_code=502, detail=detail) from exc
        except Exception as e:
            logger.error(f"❌ WebSocket streaming error: {e}")
            raise

    async def ping(self) -> bool:
        """Send ping to keep connection alive"""
        if not self.websocket:
            return False

        try:
            await self.websocket.send(json.dumps({"type": "ping"}))
            response = await asyncio.wait_for(self.websocket.recv(), timeout=5.0)
            event = json.loads(response)
            return event.get("event") == "pong"
        except Exception as e:
            logger.error(f"Ping failed: {e}")
            return False

    async def close(self) -> None:
        """Close WebSocket connection"""
        if not self.websocket:
            return

        try:
            # Send close message
            await self.websocket.send(json.dumps({"type": "close"}))
            await asyncio.sleep(0.1)  # Wait for server to process

            # Close connection
            await self.websocket.close()
            logger.info("🔌 WebSocket closed")
        except Exception as e:
            logger.error(f"Error closing WebSocket: {e}")
        finally:
            self.websocket = None
            self._authenticated = False

    async def __aenter__(self):
        """Context manager support"""
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Context manager support"""
        await self.close()
