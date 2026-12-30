"""Wire protocol of the connector control plane (protocol 2) between the KAIT hub and the extension.

Transport: one WebSocket per trusted browser profile (and one per pairing in progress) at
``ws://127.0.0.1:<ephemeral port>/connector``. The native messaging helper
(``com.kait.browser_connector``) tells the extension where that port is; it never carries
secrets. ``kait_browser_extension/src/connector_protocol.js`` mirrors the constants here.

Before authentication (plain JSON frames)::

    extension -> hub   pair        {protocol:2, ticket, decision, ecdh_public?, client_nonce?,
                                    extension:{version, capabilities}, browser:{family, product, userAgent},
                                    fileAccess}
    hub -> extension   paired      {protocol:2, trust_id, install_id, client_name, account_hint,
                                    ecdh_public, server_nonce, key_confirm}
    extension -> hub   paired_ack  {key_confirm}
    hub -> extension   pair_declined {}
    extension -> hub   hello       {protocol:2, trust_id, install_id, client_nonce, extension, browser,
                                    fileAccess, paused, host:{version}|null}
    hub -> extension   challenge   {generation:1, server_nonce, server_proof}
    hub -> extension   auth_failed {code:"unknown_trust"}      (not authenticated; never a revoke)
    extension -> hub   auth        {client_proof}

After authentication every frame in both directions is an envelope ``{"f", "s", "m"}``
(``connector_crypto.seal_frame``) around one inner frame::

    hub -> extension   welcome{protocol, trust_id, install_id, client_name, account_hint, state}
                       state{connector:{enabled, reason}}
                       session_offer{session_key, relay, ai_label, expires_in_s}
                       session_end{session_key, reason}
                       revoke{reason} | revoked{} | pong{t}
    extension -> hub   ping{t} | session_accepted{session_key}
                       session_refused{session_key, code, message}
                       owner_stop{scope, session_key?, reason, paused} | owner_resume{}
                       revoke{reason} | revoke_ack{} | bye{reason}
                       status{paused, sessions:[{session_key, tabs}], fileAccess, capabilities, host_ok, host_version?}

The extension answers every welcome at once with ``status``. For a pairing that answer is part of
the handshake: the extension keeps its new key only if the welcome reaches it, so the hub counts the
pairing (approved, trust kept) only once the answer verifies inside the handshake deadline, and
deletes the new trust otherwise.

No control frame carries a page URL or title, and ``session_offer`` carries neither a token nor
policy: the relay token is derived on both sides and the extension owns its consent options.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from .connector_crypto import (
    ECDH_PUBLIC_CHARS,
    TICKET_CHARS,
    is_identifier,
    is_mac,
    is_nonce,
)

CONTROL_PROTOCOL_VERSION = 2
CONNECTOR_WS_PATH = "/connector"

CLOSE_NORMAL = 1000
CLOSE_GOING_AWAY = 1001
CLOSE_PROTOCOL = 4400
CLOSE_AUTH = 4401
CLOSE_FORBIDDEN = 4403
CLOSE_TIMEOUT = 4408
CLOSE_REPLACED = 4409
CLOSE_GONE = 4410
CLOSE_RATE_LIMITED = 4429

PLAIN_EXTENSION_TYPES = frozenset({"pair", "paired_ack", "hello", "auth"})
HUB_INNER_TYPES = frozenset({"welcome", "state", "session_offer", "session_end", "revoke", "revoked", "pong"})
EXTENSION_INNER_TYPES = frozenset(
    {
        "ping",
        "session_accepted",
        "session_refused",
        "owner_stop",
        "owner_resume",
        "revoke",
        "revoke_ack",
        "status",
        "bye",
    }
)

REFUSAL_PAUSED_BY_OWNER = "paused_by_owner"
REFUSAL_WINDOW_CREATE_FAILED = "window_create_failed"
REFUSAL_DEBUGGER_UNAVAILABLE = "debugger_unavailable"
REFUSAL_BUSY = "busy"
REFUSAL_RELOAD_REQUIRED = "reload_required"
REFUSAL_REVOKE_PENDING = "revoke_pending"
SESSION_REFUSAL_CODES = frozenset(
    {
        REFUSAL_PAUSED_BY_OWNER,
        REFUSAL_WINDOW_CREATE_FAILED,
        REFUSAL_DEBUGGER_UNAVAILABLE,
        REFUSAL_BUSY,
        REFUSAL_RELOAD_REQUIRED,
        REFUSAL_REVOKE_PENDING,
    }
)

STOP_POPUP = "popup_stop"
STOP_INFOBAR_CANCEL = "infobar_cancel"
STOP_WORKSPACE_CLOSED = "workspace_closed_by_owner"
OWNER_STOP_REASONS = frozenset({STOP_POPUP, STOP_INFOBAR_CANCEL, STOP_WORKSPACE_CLOSED})

SESSION_END_SESSION_ENDED = "session_ended"
SESSION_END_POLICY_DISABLED = "policy_disabled"
SESSION_END_REVOKED = "revoked"
SESSION_END_REASONS = frozenset({SESSION_END_SESSION_ENDED, SESSION_END_POLICY_DISABLED, SESSION_END_REVOKED})

REVOKE_FROM_KAIT = "revoked_in_kait"
REVOKE_FROM_BROWSER = "owner_disconnected_in_browser"

AUTH_FAILED_UNKNOWN_TRUST = "unknown_trust"

# The APIs a v2 service worker needs. A worker that runs v2 code with the v1 manifest's
# permissions (the owner has not reloaded the unpacked extension yet) lacks some of them.
REQUIRED_EXTENSION_CAPABILITIES = frozenset({"debugger", "tabs", "windows", "tabGroups", "nativeMessaging", "alarms"})

MAX_CONTROL_FRAME_BYTES = 64 * 1024
MAX_AI_LABEL_CHARS = 24
_SHORT_TEXT = 512
_CAPABILITY = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,31}$")
_BROWSER_FAMILY = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_AI_LABEL = re.compile(r"^[\w .\-]{1,24}$", re.UNICODE)
_MAX_CAPABILITIES = 16
_MAX_STATUS_SESSIONS = 16


class ControlProtocolError(ValueError):
    """A control frame does not match protocol 2."""


class UnsupportedControlProtocolError(ControlProtocolError):
    """The peer speaks another control protocol version (close 4400)."""


def sanitize_ai_label(value: object) -> str:
    """The label shown on the KAIT tab group: short, plain, or just "KAIT"."""
    if isinstance(value, str):
        text = value.strip()
        if text and _AI_LABEL.fullmatch(text):
            return text
    return "KAIT"


def decode_plain_frame(raw: object) -> dict[str, object]:
    """One pre-authentication frame from the extension."""
    if not isinstance(raw, str):
        raise ControlProtocolError("frames must be text")
    try:
        message = json.loads(raw)
    except ValueError as exc:
        raise ControlProtocolError("frame is not valid JSON") from exc
    if not isinstance(message, dict):
        raise ControlProtocolError("frame must be a JSON object")
    if message.get("type") not in PLAIN_EXTENSION_TYPES:
        raise ControlProtocolError("unexpected frame type before authentication")
    return message


def decode_envelope(raw: object) -> dict[str, object]:
    if not isinstance(raw, str):
        raise ControlProtocolError("frames must be text")
    try:
        message = json.loads(raw)
    except ValueError as exc:
        raise ControlProtocolError("frame is not valid JSON") from exc
    if not isinstance(message, dict):
        raise ControlProtocolError("frame must be a JSON object")
    return message


def _require_protocol(message: dict[str, object]) -> None:
    protocol = message.get("protocol")
    if not isinstance(protocol, int) or isinstance(protocol, bool):
        raise ControlProtocolError("'protocol' must be an integer")
    if protocol != CONTROL_PROTOCOL_VERSION:
        raise UnsupportedControlProtocolError(f"control protocol {protocol} is not supported (KAIT speaks 2)")


def _short_text(container: dict[str, object], key: str, *, required: bool = False) -> str:
    value = container.get(key, "" if not required else None)
    if not isinstance(value, str) or len(value) > _SHORT_TEXT:
        raise ControlProtocolError(f"'{key}' must be a short string")
    return value


def _object(message: dict[str, object], key: str) -> dict[str, object]:
    value = message.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ControlProtocolError(f"'{key}' must be an object")
    return value


def _optional_bool(message: dict[str, object], key: str) -> bool | None:
    value = message.get(key)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ControlProtocolError(f"'{key}' must be a boolean")
    return value


def _capabilities(extension: dict[str, object]) -> tuple[str, ...]:
    raw = extension.get("capabilities", [])
    if not isinstance(raw, list) or len(raw) > _MAX_CAPABILITIES:
        raise ControlProtocolError("'extension.capabilities' must be a short list")
    names: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not _CAPABILITY.fullmatch(item):
            raise ControlProtocolError("'extension.capabilities' holds an invalid name")
        if item not in names:
            names.append(item)
    return tuple(names)


@dataclass(frozen=True, slots=True)
class ExtensionDescription:
    version: str
    capabilities: tuple[str, ...]
    browser_family: str
    browser_product: str
    user_agent: str
    file_access: bool | None

    @property
    def reload_required(self) -> bool:
        return not REQUIRED_EXTENSION_CAPABILITIES.issubset(self.capabilities)


def _describe(message: dict[str, object]) -> ExtensionDescription:
    extension = _object(message, "extension")
    browser = _object(message, "browser")
    family = _short_text(browser, "family")
    if family and not _BROWSER_FAMILY.fullmatch(family):
        raise ControlProtocolError("'browser.family' must be a lowercase browser name")
    return ExtensionDescription(
        version=_short_text(extension, "version"),
        capabilities=_capabilities(extension),
        browser_family=family,
        browser_product=_short_text(browser, "product"),
        user_agent=_short_text(browser, "userAgent"),
        file_access=_optional_bool(message, "fileAccess"),
    )


@dataclass(frozen=True, slots=True)
class PairRequest:
    ticket: str
    approved: bool
    ecdh_public: str | None
    client_nonce: str | None
    description: ExtensionDescription

    def __repr__(self) -> str:  # the ticket is a secret
        return f"PairRequest(approved={self.approved})"


def parse_pair(message: dict[str, object]) -> PairRequest:
    _require_protocol(message)
    ticket = message.get("ticket")
    if not isinstance(ticket, str) or len(ticket) != TICKET_CHARS:
        raise ControlProtocolError("'ticket' has an invalid format")
    decision = message.get("decision")
    if decision not in ("approved", "denied"):
        raise ControlProtocolError("'decision' must be 'approved' or 'denied'")
    approved = decision == "approved"
    ecdh_public = message.get("ecdh_public")
    client_nonce = message.get("client_nonce")
    if approved:
        if not isinstance(ecdh_public, str) or len(ecdh_public) != ECDH_PUBLIC_CHARS:
            raise ControlProtocolError("'ecdh_public' has an invalid format")
        if not is_nonce(client_nonce):
            raise ControlProtocolError("'client_nonce' has an invalid format")
    return PairRequest(
        ticket=ticket,
        approved=approved,
        ecdh_public=ecdh_public if approved else None,  # type: ignore[arg-type]
        client_nonce=client_nonce if approved else None,  # type: ignore[arg-type]
        description=_describe(message),
    )


def parse_paired_ack(message: dict[str, object]) -> str:
    if message.get("type") != "paired_ack":
        raise ControlProtocolError("expected 'paired_ack'")
    key_confirm = message.get("key_confirm")
    if not is_mac(key_confirm):
        raise ControlProtocolError("'key_confirm' has an invalid format")
    assert isinstance(key_confirm, str)
    return key_confirm


@dataclass(frozen=True, slots=True)
class HelloRequest:
    trust_id: str
    install_id: str
    client_nonce: str
    description: ExtensionDescription
    paused: bool
    host_version: str | None


def parse_hello(message: dict[str, object]) -> HelloRequest:
    _require_protocol(message)
    trust_id, install_id, client_nonce = message.get("trust_id"), message.get("install_id"), message.get("client_nonce")
    if not is_identifier(trust_id) or not is_identifier(install_id):
        raise ControlProtocolError("'trust_id' and 'install_id' must be identifiers")
    if not is_nonce(client_nonce):
        raise ControlProtocolError("'client_nonce' has an invalid format")
    host = message.get("host")
    host_version: str | None = None
    if host is not None:
        if not isinstance(host, dict):
            raise ControlProtocolError("'host' must be an object or null")
        host_version = _short_text(host, "version")
    paused = _optional_bool(message, "paused")
    assert isinstance(trust_id, str) and isinstance(install_id, str) and isinstance(client_nonce, str)
    return HelloRequest(
        trust_id=trust_id,
        install_id=install_id,
        client_nonce=client_nonce,
        description=_describe(message),
        paused=bool(paused),
        host_version=host_version,
    )


def parse_auth(message: dict[str, object]) -> str:
    if message.get("type") != "auth":
        raise ControlProtocolError("expected 'auth'")
    proof = message.get("client_proof")
    if not is_mac(proof):
        raise ControlProtocolError("'client_proof' has an invalid format")
    assert isinstance(proof, str)
    return proof


# ---------------------------------------------------------------- inner frames (e2h)
@dataclass(frozen=True, slots=True)
class StatusReport:
    paused: bool
    sessions: tuple[tuple[str, int], ...]
    file_access: bool | None
    capabilities: tuple[str, ...]
    host_ok: bool | None
    #: The reconnect helper's version when it answers (it may start answering after the hello).
    host_version: str | None = None


def _session_key(inner: dict[str, object], key: str = "session_key") -> str:
    value = inner.get(key)
    if not is_identifier(value):
        raise ControlProtocolError(f"'{key}' must be a session key")
    assert isinstance(value, str)
    return value


def validate_extension_inner(inner: dict[str, object]) -> dict[str, object]:
    """Check one authenticated extension frame; returns it unchanged when valid."""
    kind = inner.get("type")
    if kind not in EXTENSION_INNER_TYPES:
        raise ControlProtocolError("unknown control frame type")
    if kind in ("session_accepted",):
        _session_key(inner)
    elif kind == "session_refused":
        _session_key(inner)
        if inner.get("code") not in SESSION_REFUSAL_CODES:
            raise ControlProtocolError("'code' is not a known refusal")
        _short_text(inner, "message")
    elif kind == "owner_stop":
        if inner.get("scope") not in ("all", "session"):
            raise ControlProtocolError("'scope' must be 'all' or 'session'")
        if inner.get("scope") == "session":
            _session_key(inner)
        if inner.get("reason") not in OWNER_STOP_REASONS:
            raise ControlProtocolError("'reason' is not a known stop reason")
        if not isinstance(inner.get("paused"), bool):
            raise ControlProtocolError("'paused' must be a boolean")
    elif kind == "revoke":
        if inner.get("reason") != REVOKE_FROM_BROWSER:
            raise ControlProtocolError("'reason' is not a known revoke reason")
    elif kind == "status":
        parse_status(inner)
    elif kind == "bye":
        _short_text(inner, "reason")
    return inner


def parse_status(inner: dict[str, object]) -> StatusReport:
    paused = inner.get("paused")
    if not isinstance(paused, bool):
        raise ControlProtocolError("'paused' must be a boolean")
    raw_sessions = inner.get("sessions", [])
    if not isinstance(raw_sessions, list) or len(raw_sessions) > _MAX_STATUS_SESSIONS:
        raise ControlProtocolError("'sessions' must be a short list")
    sessions: list[tuple[str, int]] = []
    for item in raw_sessions:
        if not isinstance(item, dict):
            raise ControlProtocolError("'sessions' entries must be objects")
        tabs = item.get("tabs")
        if not isinstance(tabs, int) or isinstance(tabs, bool) or tabs < 0:
            raise ControlProtocolError("'sessions[].tabs' must be a count")
        sessions.append((_session_key(item), tabs))
    return StatusReport(
        paused=paused,
        sessions=tuple(sessions),
        file_access=_optional_bool(inner, "fileAccess"),
        capabilities=_capabilities({"capabilities": inner.get("capabilities", [])}),
        host_ok=_optional_bool(inner, "host_ok"),
        host_version=_short_text(inner, "host_version") or None,
    )


__all__ = [
    "AUTH_FAILED_UNKNOWN_TRUST",
    "CLOSE_AUTH",
    "CLOSE_FORBIDDEN",
    "CLOSE_GOING_AWAY",
    "CLOSE_GONE",
    "CLOSE_NORMAL",
    "CLOSE_PROTOCOL",
    "CLOSE_RATE_LIMITED",
    "CLOSE_REPLACED",
    "CLOSE_TIMEOUT",
    "CONNECTOR_WS_PATH",
    "CONTROL_PROTOCOL_VERSION",
    "EXTENSION_INNER_TYPES",
    "HUB_INNER_TYPES",
    "MAX_AI_LABEL_CHARS",
    "MAX_CONTROL_FRAME_BYTES",
    "OWNER_STOP_REASONS",
    "REQUIRED_EXTENSION_CAPABILITIES",
    "REVOKE_FROM_BROWSER",
    "REVOKE_FROM_KAIT",
    "SESSION_END_REASONS",
    "SESSION_REFUSAL_CODES",
    "ControlProtocolError",
    "ExtensionDescription",
    "HelloRequest",
    "PairRequest",
    "StatusReport",
    "UnsupportedControlProtocolError",
    "decode_envelope",
    "decode_plain_frame",
    "parse_auth",
    "parse_hello",
    "parse_pair",
    "parse_paired_ack",
    "parse_status",
    "sanitize_ai_label",
    "validate_extension_inner",
]
