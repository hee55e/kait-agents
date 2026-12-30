"""Short-lived download tickets for conversation results.

A mobile WebView cannot attach an ``Authorization`` header to a top-level
download, and the result endpoint is Bearer-only, so the file could never reach
the device. A ticket moves ownership into the URL instead: it names exactly one
message/result/user triple, expires in minutes, and is signed with a key derived
from ``SECRET_KEY`` for this purpose only.

The derived key is what keeps the two token families apart. A ticket cannot be
replayed as an access token (different key, different audience) and an access
token cannot be replayed as a ticket.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime, timedelta
from uuid import UUID

from jose import JWTError, jwt

from kait_os_main.core.config import Config

AUDIENCE = "kait-conversation-result-download"
TICKET_TTL = timedelta(minutes=5)
TICKET_TTL_SECONDS = int(TICKET_TTL.total_seconds())
_DERIVATION_LABEL = b"kait:conversation-result-download:v1"


class ResultDownloadTicketError(Exception):
    """The ticket is malformed, tampered with, expired, or of the wrong audience."""


def _signing_key() -> bytes:
    return hmac.new(Config.SECRET_KEY.encode("utf-8"), _DERIVATION_LABEL, hashlib.sha256).digest()


def issue_result_download_ticket(*, user_id: UUID, message_id: UUID, result_id: UUID) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "aud": AUDIENCE,
            "sub": str(user_id),
            "mid": str(message_id),
            "rid": str(result_id),
            "iat": int(now.timestamp()),
            "exp": now + TICKET_TTL,
        },
        _signing_key(),
        algorithm="HS256",
    )


def verify_result_download_ticket(ticket: str) -> tuple[UUID, UUID, UUID]:
    """Return ``(user_id, message_id, result_id)`` or raise ``ResultDownloadTicketError``."""
    if not isinstance(ticket, str) or not ticket:
        raise ResultDownloadTicketError
    try:
        claims = jwt.decode(
            ticket,
            _signing_key(),
            algorithms=["HS256"],
            audience=AUDIENCE,
            options={"require_exp": True, "require_aud": True, "require_sub": True},
        )
        return UUID(claims["sub"]), UUID(claims["mid"]), UUID(claims["rid"])
    except (JWTError, KeyError, TypeError, ValueError):
        raise ResultDownloadTicketError from None
