"""
WebSocket authentication helpers.

Shared by multiple WebSocket endpoints (conversation, execution, etc.)
to avoid duplicated JWT parsing logic and keep the auth protocol consistent.
"""

from __future__ import annotations

import logging

from fastapi import WebSocket, WebSocketDisconnect
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.auth import crud_user
from kait_os_main.db_models.user import User
from .security import verify_token

logger = logging.getLogger(__name__)


class WebSocketAuthError(Exception):
    """Raised when a WebSocket client fails authentication."""


async def require_websocket_auth(websocket: WebSocket, db: AsyncSession | None = None) -> User:
    """
    Require WebSocket authentication via the first JSON message.

    Protocol:
      Client -> Server: { "type": "auth", "token": "<JWT>" }
      Server -> Client: { "event": "authenticated", "data": { "user_id": "...", "username": "..." } }
    """
    try:
        auth_message = await websocket.receive_json()
    except WebSocketDisconnect:
        raise
    except Exception as exc:  # receive_json raises on disconnect / invalid payload
        raise WebSocketAuthError("Invalid auth message") from exc

    if auth_message.get("type") != "auth":
        await websocket.send_json({"event": "error", "data": {"message": "First message must be authentication"}})
        raise WebSocketAuthError("First message must be authentication")

    token: str | None = auth_message.get("token")
    if not token:
        await websocket.send_json({"event": "error", "data": {"message": "Missing authentication token"}})
        raise WebSocketAuthError("Missing authentication token")

    try:
        token_data = verify_token(token, credentials_exception=WebSocketAuthError("Invalid token"))
    except Exception as exc:
        await websocket.send_json({"event": "error", "data": {"message": "JWT validation failed"}})
        raise WebSocketAuthError("JWT validation failed") from exc

    if db is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as short_db:
            user = await crud_user.get_user_by_email(short_db, email=token_data.email)
    else:
        user = await crud_user.get_user_by_email(db, email=token_data.email)
    if not user:
        await websocket.send_json({"event": "error", "data": {"message": "User not found"}})
        raise WebSocketAuthError("User not found")
    if not user.is_active:
        await websocket.send_json({"event": "error", "data": {"message": "Inactive user"}})
        raise WebSocketAuthError("Inactive user")

    await websocket.send_json(
        {
            "event": "authenticated",
            "data": {"user_id": str(user.user_id), "username": user.username},
        }
    )
    logger.info("[WebSocketAuth] Authenticated user=%s", user.username)
    return user
