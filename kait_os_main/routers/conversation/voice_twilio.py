"""Twilio call entry router: the HTTP TwiML fetch and the Media Stream socket.

This router does I/O only.  Authorization, owner resolution and session creation
live in the voice domain (``build_twilio_twiml`` / ``open_twilio_call``), so the
rules that decide who a caller is talking to are testable without a socket.

The two endpoints are deliberately asymmetric:

* the TwiML endpoint is authorized by Twilio's request signature, because that
  request is the only thing Twilio signs;
* the Media Stream socket is authorized by the short-lived token embedded in the
  TwiML URL, because Twilio does not sign WebSocket handshakes at all.

Both are public.  Neither has a logged-in user behind it, which is exactly why
neither may fall back to a default account when the configured AI is unknown.

The database session lives for the whole call rather than per step: the call
writes its turn when it ends, so closing the session before the audio starts
would leave the service holding a dead handle at exactly the moment it has
something to save.
"""

from __future__ import annotations

import logging
import os
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response

from kait_os_main.core.config import Config
from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.services.conversation.voice import (
    SIGNATURE_HEADER,
    TWILIO_VOICE_PATH,
    build_call_realtime_config,
    build_twilio_twiml,
    open_twilio_call,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _twilio_auth_token() -> str:
    """The account auth token Twilio signs with, or empty when unconfigured."""

    return os.getenv("TWILIO_AUTH_TOKEN", "").strip()


def _public_base_url() -> str:
    """The public origin Twilio must reach, as configured by the owner.

    A carrier needs an origin that resolves to this process.  That is a separate
    fact from the canonical app origin, so a dedicated value wins when set; the
    generic one remains the fallback for single-origin deployments.
    """

    dedicated = str(getattr(Config, "TWILIO_PUBLIC_BASE_URL", "") or "").strip()
    return dedicated or str(Config.EXTERNAL_URL or "").strip()


def _configured_ai_instance_id() -> str:
    """Which AI answers this number when the webhook URL does not name one."""

    return os.getenv("KAIT_TWILIO_AI_INSTANCE_ID", "").strip()


def _signed_url(request: Request) -> str:
    """Rebuild the exact URL Twilio signed.

    Twilio signs the URL as configured in the console.  Behind a proxy the
    request's own URL is the internal one, so the configured public base is used
    and the query string is appended verbatim — decoding or re-encoding it makes
    the signature fail.
    """

    url = f"{_public_base_url().rstrip('/')}{TWILIO_VOICE_PATH}"
    query = request.url.query
    return f"{url}?{query}" if query else url


@router.post("/twilio/voice")
async def twilio_voice_webhook(request: Request) -> Response:
    """Answer an inbound call with TwiML that connects its audio to us."""

    form = await request.form()
    params = {str(key): str(value) for key, value in form.items()}
    ai_instance_id = str(request.query_params.get("ai") or "").strip() or _configured_ai_instance_id()

    async with AsyncSessionLocal() as db:
        twiml = await build_twilio_twiml(
            db=db,
            auth_token=_twilio_auth_token(),
            signature=request.headers.get(SIGNATURE_HEADER),
            url=_signed_url(request),
            params=params,
            ai_instance_id=ai_instance_id,
            public_base_url=_public_base_url(),
            secret=Config.SECRET_KEY,
        )

    return Response(content=twiml, media_type="application/xml")


@router.websocket("/twilio/stream")
async def twilio_media_stream(websocket: WebSocket) -> None:
    """Run one call over Twilio's Media Stream socket."""

    token = websocket.query_params.get("token")

    async with AsyncSessionLocal() as db:
        opened = await open_twilio_call(db=db, token=token, secret=Config.SECRET_KEY)
        if opened is None:
            # The socket is the call: refuse before accepting it, so an
            # unverified client cannot speak into a conversation.
            await websocket.close(code=1008)
            return

        service, claims = opened
        # A call has no browser payload, so its provider, model and voice come
        # from the owner's saved settings instead of from the caller.
        realtime_config = await build_call_realtime_config(
            db, ai_instance_id=claims.ai_instance_id
        )

        if not realtime_config.get("provider"):
            # Accepting with no provider would open a socket that plays silence.
            logger.error(
                "Twilio call cannot start: no realtime provider is configured for "
                "this owner, so the call would connect to silence"
            )
            await websocket.close(code=1011)
            return

        await websocket.accept()
        await _run_call(
            websocket=websocket,
            service=service,
            claims=claims,
            realtime_config=realtime_config,
        )


async def _run_call(
    *,
    websocket: WebSocket,
    service: Any,
    claims: Any,
    realtime_config: dict[str, Any],
) -> None:
    """Bridge the socket to the voice service until Twilio ends the call."""

    async def send_frame(frame: dict[str, Any]) -> None:
        await websocket.send_json(frame)

    async def receive_frame() -> dict[str, Any] | None:
        try:
            message = await websocket.receive_json()
        except (WebSocketDisconnect, RuntimeError):
            return None
        return message if isinstance(message, dict) else None

    try:
        await service.stream_twilio_call(
            turn_id=str(uuid4()),
            session_id=claims.session_id,
            ai_instance_id=claims.ai_instance_id,
            realtime_config=realtime_config,
            send_frame=send_frame,
            receive_frame=receive_frame,
        )
    except WebSocketDisconnect:
        logger.info("Twilio media stream disconnected: call=%s", claims.call_sid)
    except Exception:  # noqa: BLE001 - a failed call must not take the worker down
        logger.exception("Twilio media stream failed: call=%s", claims.call_sid)
    finally:
        try:
            await websocket.close()
        except RuntimeError:
            pass


__all__ = ["router"]
