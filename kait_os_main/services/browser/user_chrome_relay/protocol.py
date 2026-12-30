"""Wire protocol between the relay and the KAIT Browser Connector extension (data plane, protocol 2).

Transport: one WebSocket per session at ``ws://127.0.0.1:<port>/extension``. All frames are
UTF-8 JSON objects with a ``type`` field. This module is the canonical description;
``kait_browser_extension/src/protocol.js`` mirrors the constants and both sides are covered by
contract tests.

A session is offered over the authenticated control channel (``hub.py``, ``hub_protocol.py``):
the hub starts a relay pinned to the one extension id of that trust and sends
``session_offer{session_key, relay}``. Neither side sends the relay token: both derive it from
the control connection's base key (``connector_crypto.derive_relay_token``). The extension opens
the socket (Origin ``chrome-extension://<id>``) and must send ``hello`` within
``hello_timeout_s``; the relay checks the protocol first (anything but 2 closes with 4400), then
the session key and the token in constant time (4401). After ``hello_ok`` the extension announces
the tabs of the session's KAIT tab group with ``tab_shared`` frames and then ``ready``.

Frame shapes (fields beyond ``type``)::

    hello          {protocol:2, token, sessionKey, mode:"group",
                    client:{extensionVersion, fileAccess?, capabilities?},
                    browser:{userAgent, product, family?}, policy:{allowCloseSharedTabs}}
    tab_shared     {tab:{tabId, targetId, url, title, origin, windowId?, openerTabId?, groupId?}}
    tab_updated    {tabId, url, title}
    tab_unshared   {tabId, reason}
    debugger_detached {tabId, reason}
    cdp_event      {tabId, sessionId|null, method, params}
    response       {id, result} | {id, error:{code, message}}
    request        {id, op, ...}  cdp: {tabId, sessionId|null, method, params}
                                  attach/detach/close_tab/activate_tab: {tabId}
                                  create_tab: {url, background, newWindow}
                                    -> result {tab, placement:"kait_group", windowCreated}
    shutdown       {reason, code}
    bye            {reason}   reason in EXTENSION_BYE_REASONS

Extension -> relay
    hello            first frame; carries the derived session token and the session key
    tab_shared       a tab joined the session (it is in the session's KAIT tab group, or is a
                     pop-up window opened from one); ``origin`` agent | user | opener
    ready            initial tab set announced; CDP traffic may start
    tab_updated      url/title of a shared tab changed
    tab_unshared     tab left the session (tab_closed, left_group, workspace_closed, ...)
    debugger_detached chrome.debugger detached (target_closed) but tab remains
    cdp_event        chrome.debugger.onEvent for a shared tab
    response         answer to a relay request
    policy_changed   the owner toggled a consent option in the extension (allowCloseSharedTabs)
    ping             heartbeat (every 20 s)
    bye              the session ended in the browser (owner stop, infobar Cancel, workspace closed, ...)

Tab origins: ``agent`` = opened by KAIT (and everything those tabs open), ``user`` = a tab the
owner put into the KAIT group, ``opener`` = opened by a ``user``/``opener`` tab. Only ``agent``
tabs may be closed without the owner's ``allowCloseSharedTabs``. No relay op moves an owner tab
into the group: sharing is the owner's own gesture.

``browser.family`` is the extension's own reading of its brand (``chrome``, ``edge``,
``chromium``). It is display information only: the session is authorized by the extension-id pin
and the derived token, never by this field.

Relay -> extension
    hello_ok         {protocol:2, sessionKey, clientName}
    request          op in {cdp, attach, detach, create_tab, close_tab, activate_tab}
    pong             heartbeat answer
    shutdown         session ended by KAIT; extension detaches everything
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

PROTOCOL_VERSION = 2
EXTENSION_WS_PATH = "/extension"

# WebSocket close codes (4000-4999 are application-defined).
CLOSE_NORMAL = 1000
CLOSE_GOING_AWAY = 1001
CLOSE_PROTOCOL_ERROR = 4400
CLOSE_UNAUTHORIZED = 4401
CLOSE_FORBIDDEN = 4403
CLOSE_CONFLICT = 4409
CLOSE_GONE = 4410
CLOSE_BACKPRESSURE = 4429
CLOSE_TIMEOUT = 4408

EXTENSION_MESSAGE_TYPES = frozenset(
    {
        "hello",
        "tab_shared",
        "ready",
        "tab_updated",
        "tab_unshared",
        "debugger_detached",
        "cdp_event",
        "response",
        "policy_changed",
        "ping",
        "bye",
    }
)
REQUEST_OPS = frozenset({"cdp", "attach", "detach", "create_tab", "close_tab", "activate_tab"})
TAB_ORIGINS = frozenset({"user", "agent", "opener"})
SESSION_MODE_GROUP = "group"

# Why a session ended, as a typed value (``RelayHandle.end_reason_code``); never parse prose.
# Sent by the extension in ``bye``:
END_REASON_OWNER_STOP = "owner_stop"
END_REASON_INFOBAR_CANCEL = "infobar_cancel"
END_REASON_WORKSPACE_CLOSED_BY_OWNER = "workspace_closed_by_owner"
END_REASON_REVOKED = "revoked"
END_REASON_SESSION_ENDED = "session_ended"
END_REASON_POLICY_DISABLED = "policy_disabled"
END_REASON_PAUSED = "paused"
EXTENSION_BYE_REASONS = frozenset(
    {
        END_REASON_OWNER_STOP,
        END_REASON_INFOBAR_CANCEL,
        END_REASON_WORKSPACE_CLOSED_BY_OWNER,
        END_REASON_REVOKED,
        END_REASON_SESSION_ENDED,
        END_REASON_POLICY_DISABLED,
        END_REASON_PAUSED,
    }
)
# Decided by the relay itself:
END_REASON_CLOSED_BY_KAIT = "closed_by_kait"
END_REASON_EXTENSION_DISCONNECTED = "extension_disconnected"
END_REASON_HEARTBEAT_LOST = "heartbeat_lost"
END_REASON_PROTOCOL_ERROR = "protocol_error"
END_REASON_PAIRING_EXPIRED = "pairing_expired"
END_REASON_AUTH_FAILED = "auth_failed"
END_REASON_QUEUE_OVERFLOW = "queue_overflow"
END_REASON_INTERNAL_ERROR = "internal_error"
END_REASON_CODES = EXTENSION_BYE_REASONS | frozenset(
    {
        END_REASON_CLOSED_BY_KAIT,
        END_REASON_EXTENSION_DISCONNECTED,
        END_REASON_HEARTBEAT_LOST,
        END_REASON_PROTOCOL_ERROR,
        END_REASON_PAIRING_EXPIRED,
        END_REASON_AUTH_FAILED,
        END_REASON_QUEUE_OVERFLOW,
        END_REASON_INTERNAL_ERROR,
    }
)

_TARGET_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_BROWSER_FAMILY_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_SESSION_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]{22}$")
_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{32,256}$")
_CAPABILITY_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,31}$")
_MAX_CAPABILITIES = 16
_MAX_URL_CHARS = 16 * 1024
_MAX_TITLE_CHARS = 4096
_MAX_SHORT_TEXT = 512


class ProtocolViolationError(ValueError):
    """The extension sent a frame that does not match the protocol."""


class UnsupportedProtocolError(ProtocolViolationError):
    """The extension speaks another data-plane protocol version (close 4400)."""


def _require_int(message: dict[str, Any], key: str, *, minimum: int | None = None) -> int:
    value = message.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ProtocolViolationError(f"'{key}' must be an integer")
    if minimum is not None and value < minimum:
        raise ProtocolViolationError(f"'{key}' must be >= {minimum}")
    return value


def _require_text(message: dict[str, Any], key: str, *, max_chars: int, allow_empty: bool = True) -> str:
    value = message.get(key)
    if not isinstance(value, str):
        raise ProtocolViolationError(f"'{key}' must be a string")
    if len(value) > max_chars:
        raise ProtocolViolationError(f"'{key}' is too long")
    if not allow_empty and not value:
        raise ProtocolViolationError(f"'{key}' must not be empty")
    return value


def _page_text(message: dict[str, Any], key: str, *, max_chars: int) -> str:
    """Page-controlled text (URL, title): type-checked, truncated rather than refused.

    Any web page in a shared tab controls these values, so an oversized one must
    not be able to end the whole pairing.
    """
    value = message.get(key)
    if not isinstance(value, str):
        raise ProtocolViolationError(f"'{key}' must be a string")
    return value[:max_chars]


def optional_session_id(message: dict[str, Any], key: str = "sessionId") -> str | None:
    value = message.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not _SESSION_ID_PATTERN.fullmatch(value):
        raise ProtocolViolationError(f"'{key}' must be a CDP session id string")
    return value


@dataclass(frozen=True, slots=True)
class TabDescriptor:
    tab_id: int
    target_id: str
    url: str
    title: str
    origin: str
    window_id: int | None
    opener_tab_id: int | None
    group_id: int | None = None


def parse_tab_descriptor(raw: object) -> TabDescriptor:
    if not isinstance(raw, dict):
        raise ProtocolViolationError("tab must be an object")
    tab_id = _require_int(raw, "tabId", minimum=0)
    target_id = _require_text(raw, "targetId", max_chars=128, allow_empty=False)
    if not _TARGET_ID_PATTERN.fullmatch(target_id):
        raise ProtocolViolationError("'targetId' has an invalid format")
    url = _page_text(raw, "url", max_chars=_MAX_URL_CHARS)
    title = _page_text(raw, "title", max_chars=_MAX_TITLE_CHARS)
    origin = _require_text(raw, "origin", max_chars=16, allow_empty=False)
    if origin not in TAB_ORIGINS:
        raise ProtocolViolationError("'origin' must be one of user, agent, opener")
    window_id = raw.get("windowId")
    if window_id is not None and (not isinstance(window_id, int) or isinstance(window_id, bool)):
        raise ProtocolViolationError("'windowId' must be an integer")
    opener = raw.get("openerTabId")
    if opener is not None and (not isinstance(opener, int) or isinstance(opener, bool)):
        raise ProtocolViolationError("'openerTabId' must be an integer")
    group_id = raw.get("groupId")
    if group_id is not None and (not isinstance(group_id, int) or isinstance(group_id, bool)):
        raise ProtocolViolationError("'groupId' must be an integer")
    return TabDescriptor(
        tab_id=tab_id,
        target_id=target_id,
        url=url,
        title=title,
        origin=origin,
        window_id=window_id,
        opener_tab_id=opener,
        group_id=group_id,
    )


@dataclass(frozen=True, slots=True)
class ExtensionHello:
    protocol: int
    token: str = field(repr=False)
    session_key: str = ""
    mode: str = SESSION_MODE_GROUP
    extension_version: str = ""
    user_agent: str = ""
    product: str = ""
    policy: dict[str, bool] = field(default_factory=dict)
    #: The browser brand the extension reports (``chrome``/``edge``/``chromium``); "" when it does
    #: not say. Informational; the extension-id pin and the derived token authorize the session.
    browser_family: str = ""
    #: chrome.extension.isAllowedFileSchemeAccess() at connect time (contract C3).
    #: Deliberately not part of policy: policy_changed replaces policy wholesale, and
    #: this value cannot change without the browser restarting the extension anyway.
    #: None means the extension does not report it.
    file_access: bool | None = None
    #: The chrome.* APIs the extension's service worker has (see hub_protocol).
    capabilities: tuple[str, ...] = ()


def _hello_capabilities(client: dict[str, object]) -> tuple[str, ...]:
    raw = client.get("capabilities", [])
    if not isinstance(raw, list) or len(raw) > _MAX_CAPABILITIES:
        raise ProtocolViolationError("'client.capabilities' must be a short list")
    names: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not _CAPABILITY_PATTERN.fullmatch(item):
            raise ProtocolViolationError("'client.capabilities' holds an invalid name")
        if item not in names:
            names.append(item)
    return tuple(names)


def _short_string(value: object, label: str) -> str:
    if not isinstance(value, str) or len(value) > _MAX_SHORT_TEXT:
        raise ProtocolViolationError(f"'{label}' must be a short string")
    return value


def parse_hello(message: dict[str, object]) -> ExtensionHello:
    """The extension's first frame. The protocol version is checked before anything else."""
    if message.get("type") != "hello":
        raise ProtocolViolationError("first frame must be 'hello'")
    protocol = _require_int(message, "protocol", minimum=1)
    if protocol != PROTOCOL_VERSION:
        raise UnsupportedProtocolError(
            f"the browser extension speaks protocol {protocol}, KAIT requires {PROTOCOL_VERSION}"
        )
    token = _require_text(message, "token", max_chars=256, allow_empty=False)
    if not _TOKEN_PATTERN.fullmatch(token):
        raise ProtocolViolationError("'token' has an invalid format")
    session_key = _require_text(message, "sessionKey", max_chars=22, allow_empty=False)
    if not _SESSION_KEY_PATTERN.fullmatch(session_key):
        raise ProtocolViolationError("'sessionKey' has an invalid format")
    if message.get("mode") != SESSION_MODE_GROUP:
        raise ProtocolViolationError("'mode' must be 'group'")
    raw_client = message.get("client")
    raw_browser = message.get("browser")
    client: dict[str, object] = raw_client if isinstance(raw_client, dict) else {}
    browser: dict[str, object] = raw_browser if isinstance(raw_browser, dict) else {}
    extension_version = _short_string(client.get("extensionVersion", ""), "extensionVersion")
    user_agent = _short_string(browser.get("userAgent", ""), "userAgent")
    product = _short_string(browser.get("product", ""), "product")
    browser_family = _short_string(browser.get("family", ""), "family")
    if browser_family and not _BROWSER_FAMILY_PATTERN.fullmatch(browser_family):
        raise ProtocolViolationError("'browser.family' must be a lowercase browser name")
    file_access = client.get("fileAccess")
    if file_access is not None and not isinstance(file_access, bool):
        raise ProtocolViolationError("'client.fileAccess' must be a boolean")
    return ExtensionHello(
        protocol=protocol,
        token=token,
        session_key=session_key,
        mode=SESSION_MODE_GROUP,
        extension_version=extension_version,
        user_agent=user_agent,
        product=product,
        policy=parse_policy(message.get("policy")),
        browser_family=browser_family,
        file_access=file_access,
        capabilities=_hello_capabilities(client),
    )


def parse_policy(raw: object) -> dict[str, bool]:
    """The owner's consent options the extension reports; only ``allowCloseSharedTabs`` exists."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ProtocolViolationError("'policy' must be an object")
    parsed: dict[str, bool] = {}
    value = raw.get("allowCloseSharedTabs")
    if value is not None:
        if not isinstance(value, bool):
            raise ProtocolViolationError("policy.allowCloseSharedTabs must be a boolean")
        parsed["allowCloseSharedTabs"] = value
    return parsed


def bye_end_reason(raw: object) -> str:
    """The typed end reason of an extension ``bye`` (unknown text is a plain disconnect)."""
    return raw if isinstance(raw, str) and raw in EXTENSION_BYE_REASONS else END_REASON_EXTENSION_DISCONNECTED


def parse_response_error(raw: object) -> tuple[int, str]:
    if not isinstance(raw, dict):
        raise ProtocolViolationError("'error' must be an object")
    code = raw.get("code")
    message = raw.get("message")
    if not isinstance(code, int) or isinstance(code, bool):
        raise ProtocolViolationError("'error.code' must be an integer")
    if not isinstance(message, str):
        raise ProtocolViolationError("'error.message' must be a string")
    return code, message


def require_int(message: dict[str, Any], key: str, *, minimum: int | None = None) -> int:
    return _require_int(message, key, minimum=minimum)


def require_text(message: dict[str, Any], key: str, *, max_chars: int, allow_empty: bool = True) -> str:
    return _require_text(message, key, max_chars=max_chars, allow_empty=allow_empty)


MAX_URL_CHARS = _MAX_URL_CHARS
MAX_TITLE_CHARS = _MAX_TITLE_CHARS


def page_text(message: dict[str, Any], key: str, *, max_chars: int) -> str:
    return _page_text(message, key, max_chars=max_chars)
