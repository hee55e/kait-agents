"""The two entry points a real phone call arrives through.

A call reaches us in two steps, and each step has a different thing proving it is
really Twilio:

1. Twilio fetches TwiML over HTTP.  That request carries ``X-Twilio-Signature``,
   so the signature is the authorization.
2. Twilio opens a Media Stream WebSocket.  **Twilio does not sign that socket.**
   So step 1 mints a short-lived token bound to this call and this conversation,
   and step 2 refuses to open without it.

Neither step has a logged-in user behind it — a phone call has no browser — so
the owner is resolved from the AI instance the number is wired to, not from a
session cookie.  Everything that needs a person's authority is therefore decided
by configuration the owner set, not by anything the caller sends.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID, uuid4

from ..runtime.twilio_signature import (
    build_reject_twiml,
    build_stream_twiml,
    verify_signature,
)
from ..runtime.twilio_stream_token import StreamTokenClaims, issue_stream_token, verify_stream_token

logger = logging.getLogger(__name__)

#: Path Twilio should be configured to call, appended to the public base URL.
TWILIO_VOICE_PATH = "/api/v1/voice/twilio/voice"
TWILIO_STREAM_PATH = "/api/v1/voice/twilio/stream"

#: Transcription model used when a call has no client payload to name one.
#: A web client sends ``sttModel`` with every request; a phone call cannot, and
#: without an explicit model the provider leaves input transcription off, so the
#: caller's speech never reaches the transcript.
#:
#: This is keyed by realtime provider on purpose.  The owner's ``voice.sttModel``
#: names a model for the *batch* STT path and is typically another vendor's
#: (``scribe_v2`` for ElevenLabs); handing that name to the realtime provider is a
#: category error that fails the whole call with ``model_not_found``.  Override
#: per call with ``voice.callSttModel`` or ``KAIT_CALL_STT_MODEL``.
DEFAULT_CALL_STT_MODEL_BY_PROVIDER: dict[str, str] = {
    "openai_realtime": "gpt-4o-transcribe",
}


def _websocket_url(public_base_url: str) -> str:
    """Turn the configured public origin into the stream's ``wss://`` URL."""

    base = str(public_base_url or "").strip().rstrip("/")
    if not base:
        return ""
    if base.startswith("https://"):
        base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://") :]
    return base + TWILIO_STREAM_PATH


def resolve_realtime_stt_model(voice_settings: dict[str, Any], provider_name: str) -> str:
    """Pick a transcription model that the *realtime* provider can actually load.

    ``voice.sttModel`` is deliberately not consulted.  It names a model for the
    batch STT path and is usually another vendor's (``scribe_v2`` for
    ElevenLabs); the realtime provider rejects it with ``model_not_found`` and
    the whole call dies before the first word.  An unknown provider therefore
    yields an empty model - transcription stays off and the call still works -
    rather than borrowing a name that belongs to a different API.
    """

    import os

    explicit = str(voice_settings.get("callSttModel") or "").strip()
    if explicit:
        return explicit
    from_env = str(os.getenv("KAIT_CALL_STT_MODEL", "") or "").strip()
    if from_env:
        return from_env
    return DEFAULT_CALL_STT_MODEL_BY_PROVIDER.get(
        str(provider_name or "").strip().lower(), ""
    )


async def _resolve_call_owner(db: Any, ai_instance_id: str) -> tuple[UUID, UUID] | None:
    """Return ``(user_id, ai_instance_id)`` for the AI this number answers as.

    The caller cannot choose who they are talking to; the configured AI decides.
    An unknown or inactive AI is a refusal, not a fallback to some default
    account.
    """

    from kait_os_main.db_models.cognitive_architecture import AIInstance

    try:
        ai_uuid = UUID(str(ai_instance_id))
    except (TypeError, ValueError):
        return None
    instance = await db.get(AIInstance, ai_uuid)
    if instance is None or not instance.is_active:
        return None
    return UUID(str(instance.user_id)), ai_uuid


async def build_twilio_twiml(
    *,
    db: Any,
    auth_token: str,
    signature: str | None,
    url: str,
    params: dict[str, str],
    ai_instance_id: str,
    public_base_url: str,
    secret: str,
) -> str:
    """Authorize an inbound call and return the TwiML that connects its audio.

    Returns TwiML in every path, including refusal: Twilio plays whatever we
    return, so a rejected call must still get a well-formed document that hangs
    up rather than an error the caller hears as silence.
    """

    if not verify_signature(
        url=url, params=params, auth_token=auth_token, signature=signature
    ):
        logger.warning("rejected Twilio TwiML request: signature did not verify")
        return build_reject_twiml("This call could not be verified.")

    stream_url = _websocket_url(public_base_url)
    if not stream_url:
        # Without a public origin Twilio has nowhere to send the audio.  Say so
        # in the log instead of returning TwiML that silently connects nothing.
        logger.error(
            "Twilio call refused: EXTERNAL_URL is not configured, so no public "
            "stream URL can be built"
        )
        return build_reject_twiml("This call cannot be connected right now.")

    owner = await _resolve_call_owner(db, ai_instance_id)
    if owner is None:
        logger.warning("rejected Twilio call: unknown or inactive AI %s", ai_instance_id)
        return build_reject_twiml("This number is not available.")
    user_id, ai_uuid = owner

    from kait_os_main.crud.chat.crud_chat_session import upsert_session

    call_sid = str(params.get("CallSid") or "").strip()
    from_number = str(params.get("From") or "").strip()
    session_id = uuid4()
    await upsert_session(
        db,
        session_id=session_id,
        user_id=user_id,
        ai_instance_id=ai_uuid,
        name=f"전화 통화 {from_number or call_sid}".strip(),
    )
    await db.commit()

    token = issue_stream_token(
        secret=secret,
        session_id=str(session_id),
        ai_instance_id=str(ai_uuid),
        call_sid=call_sid,
    )
    logger.info(
        "Twilio call accepted: session=%s ai=%s call=%s", session_id, ai_uuid, call_sid
    )
    return build_stream_twiml(f"{stream_url}?token={token}")


async def open_twilio_call(
    *, db: Any, token: str | None, secret: str
) -> tuple[Any, StreamTokenClaims] | None:
    """Authorize a Media Stream socket and return the service that will run it.

    Returns ``None`` when the token does not prove this socket belongs to a call
    we started.  The socket is the call itself — opening it means speaking into
    the conversation — so an unverified socket is closed, never downgraded.
    """

    claims = verify_stream_token(token, secret=secret)
    if claims is None:
        logger.warning("rejected Twilio media stream: stream token did not verify")
        return None

    owner = await _resolve_call_owner(db, claims.ai_instance_id)
    if owner is None:
        logger.warning(
            "rejected Twilio media stream: unknown or inactive AI %s",
            claims.ai_instance_id,
        )
        return None
    user_id, _ai_uuid = owner

    from kait_os_main.db_models.user import User

    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        logger.warning("rejected Twilio media stream: owner %s is not active", user_id)
        return None

    from .service import VoiceService

    return VoiceService(db, user), claims


async def build_call_realtime_config(
    db: Any, *, ai_instance_id: str
) -> dict[str, Any]:
    """Build the realtime session config for a call that has no browser payload.

    A web client sends its provider, model and voice with every request.  A phone
    call cannot: the only thing that arrives is audio.  So the same values come
    from what the owner already configured in their voice settings, and the
    assistant's instructions come from the AI instance this number answers as.
    Nothing here is invented at call time.
    """

    import os

    from kait_os_main.crud.user.crud_user_executor_config import get_user_config
    from kait_os_main.db_models.cognitive_architecture import AIInstance
    from kait_os_main.services.llm.voice_provider_resolver import get_voice_settings

    instance = await db.get(AIInstance, UUID(str(ai_instance_id)))
    if instance is None:
        raise ValueError(f"unknown AI instance for call: {ai_instance_id}")

    config = await get_user_config(db, UUID(str(instance.user_id)))
    voice_settings = get_voice_settings(config.custom_settings if config else None)

    provider_name = str(
        voice_settings.get("realtimeProvider")
        or os.getenv("KAIT_REALTIME_PROVIDER", "")
        or ""
    ).strip()

    instructions = "\n\n".join(
        part
        for part in (
            str(instance.name or "").strip(),
            str(instance.description or "").strip(),
            str(instance.purpose or "").strip(),
        )
        if part
    )

    return {
        "provider": provider_name,
        "model": voice_settings.get("realtimeModel"),
        "voice": voice_settings.get("realtimeVoice"),
        # A phone call carries no client payload, so nothing turns input
        # transcription on unless the server asks for it.  Without this the
        # caller's side of the conversation is never transcribed, and only
        # Aria's replies reach the session transcript - half a call.
        "sttModel": resolve_realtime_stt_model(voice_settings, provider_name),
        "instructions": instructions or None,
    }


__all__ = [
    "DEFAULT_CALL_STT_MODEL_BY_PROVIDER",
    "TWILIO_STREAM_PATH",
    "TWILIO_VOICE_PATH",
    "build_call_realtime_config",
    "build_twilio_twiml",
    "open_twilio_call",
    "resolve_realtime_stt_model",
]
