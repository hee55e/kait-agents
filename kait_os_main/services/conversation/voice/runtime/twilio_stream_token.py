"""Authorize the WebSocket half of a Twilio call.

Twilio signs the HTTP webhook that starts a call, but it does **not** sign the
Media Stream WebSocket that follows.  That socket is the call itself: whoever
opens it can speak into the conversation and hear the reply.  So the TwiML we
return carries a short-lived token this module issues, and the socket refuses to
open without a valid one.

The token is bound to the exact call and conversation it was minted for, so a
token captured from one call cannot be replayed onto another, and it expires so
a leaked URL stops working on its own.  Signature comparison is constant-time.

Signing uses the application ``SECRET_KEY`` — the same owner that signs user
JWTs — rather than a new secret, because a second secret is a second thing that
can be left unconfigured.  A missing key fails closed.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Any

#: How long a stream token stays usable.  Twilio opens the socket within
#: seconds of fetching the TwiML; this only has to survive that gap plus
#: ordinary clock skew, not the call itself.
STREAM_TOKEN_TTL_SECONDS = 300


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _sign(payload: str, secret: str) -> str:
    digest = hmac.new(
        str(secret).encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return _b64encode(digest)


def issue_stream_token(
    *,
    secret: str,
    session_id: str,
    ai_instance_id: str,
    call_sid: str,
    ttl_seconds: int = STREAM_TOKEN_TTL_SECONDS,
    now: float | None = None,
) -> str:
    """Mint the token that lets one call open its Media Stream socket."""

    if not secret:
        raise ValueError("stream token requires a signing secret")
    issued_at = time.time() if now is None else float(now)
    claims = {
        "sid": str(session_id),
        "ai": str(ai_instance_id),
        "call": str(call_sid),
        "exp": int(issued_at + max(1, int(ttl_seconds))),
    }
    payload = _b64encode(
        json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    return f"{payload}.{_sign(payload, secret)}"


@dataclass(frozen=True)
class StreamTokenClaims:
    """What a verified stream token asserts."""

    session_id: str
    ai_instance_id: str
    call_sid: str
    expires_at: int


def verify_stream_token(
    token: str | None,
    *,
    secret: str,
    now: float | None = None,
) -> StreamTokenClaims | None:
    """Return the claims a valid token asserts, or ``None`` if it is not valid.

    Fails closed on every path: missing secret, missing token, malformed token,
    bad signature, expired token, or claims of the wrong shape.
    """

    if not secret or not token:
        return None
    payload, _, signature = str(token).partition(".")
    if not payload or not signature:
        return None
    if not hmac.compare_digest(_sign(payload, secret), signature):
        return None
    try:
        claims: Any = json.loads(_b64decode(payload))
    except (ValueError, TypeError):
        return None
    if not isinstance(claims, dict):
        return None
    session_id = str(claims.get("sid") or "").strip()
    ai_instance_id = str(claims.get("ai") or "").strip()
    call_sid = str(claims.get("call") or "").strip()
    try:
        expires_at = int(claims.get("exp"))
    except (TypeError, ValueError):
        return None
    if not session_id or not ai_instance_id or not call_sid:
        return None
    current = time.time() if now is None else float(now)
    if current >= expires_at:
        return None
    return StreamTokenClaims(
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        call_sid=call_sid,
        expires_at=expires_at,
    )


__all__ = [
    "STREAM_TOKEN_TTL_SECONDS",
    "StreamTokenClaims",
    "issue_stream_token",
    "verify_stream_token",
]
