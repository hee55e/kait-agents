"""Verify that an inbound Twilio webhook really came from Twilio.

Twilio signs each webhook with ``X-Twilio-Signature``: an HMAC over the exact
webhook URL followed by every received form parameter, sorted by name.  That
signature is the only thing separating a real call from anyone who found our
public TwiML URL, so it is checked before a single byte of TwiML is returned.

Twilio's documentation recommends using their SDK validator instead of a local
implementation, and the stated reason matters: the parameter set grows without
notice, so a hardcoded parameter list silently stops matching.  This module has
no parameter list at all — it signs whatever was actually received, which
includes future parameters by construction.  The algorithm itself is fixed, and
``tests/test_voice_twilio_signature_contract.py`` pins it against Twilio's
published vector.

Two details decide whether a correct implementation still fails in production:

* the URL must be the one Twilio signed, character for character, including the
  query string and its percent-encoding.  Behind a proxy the request URL is not
  that value, so the caller supplies it from the configured public base.
* parameters are appended as ``name`` + ``value`` with no separator, sorted by
  name only.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from collections.abc import Mapping
from xml.sax.saxutils import escape, quoteattr

#: Header Twilio puts the signature in.
SIGNATURE_HEADER = "X-Twilio-Signature"


def compute_signature(
    url: str,
    params: Mapping[str, str],
    auth_token: str,
) -> str:
    """Return the base64 HMAC-SHA1 signature Twilio would send for this request."""

    payload = str(url)
    for name in sorted(params):
        payload += f"{name}{params[name]}"
    digest = hmac.new(
        str(auth_token).encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def verify_signature(
    *,
    url: str,
    params: Mapping[str, str],
    auth_token: str,
    signature: str | None,
) -> bool:
    """Whether ``signature`` proves this request came from Twilio.

    Fails closed: a missing token or missing signature is a rejection, never an
    accepted request.  An unconfigured auth token must not become an open door.
    """

    if not auth_token or not signature:
        return False
    expected = compute_signature(url, params, auth_token)
    return hmac.compare_digest(expected, str(signature))


def build_stream_twiml(stream_url: str) -> str:
    """Return TwiML that hands the call's audio to our Media Stream endpoint.

    The URL is attribute-quoted with ``quoteattr`` because it carries a query
    string; an unescaped ``&`` makes the document invalid XML and Twilio answers
    the call with an error instead of connecting the stream.
    """

    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response><Connect><Stream url="
        f"{quoteattr(str(stream_url))}"
        "/></Connect></Response>"
    )


def build_reject_twiml(message: str = "This call cannot be connected.") -> str:
    """Return TwiML that ends the call without connecting a stream."""

    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<Response><Say>{escape(str(message))}</Say><Hangup/></Response>"
    )


__all__ = [
    "SIGNATURE_HEADER",
    "build_reject_twiml",
    "build_stream_twiml",
    "compute_signature",
    "verify_signature",
]
