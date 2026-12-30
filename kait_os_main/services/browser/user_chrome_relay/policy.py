"""Configuration and CDP method policy for the user-Chrome relay.

The relay is the KAIT-operator side of the trust boundary. It decides which
CDP methods an AI runtime may send into the user's everyday Chrome. The
extension is the user-consent side (only tabs in the session's KAIT tab group are
shared; whether tabs the owner shared may be closed). Both sides enforce their own rules; neither
trusts the other to have done so.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

from .errors import CDP_METHOD_NOT_FOUND, CdpError

EXTENSION_ID_PATTERN = re.compile(r"^[a-p]{32}$")

# Domains chrome.debugger exposes on a tab (developer.chrome.com reference;
# verified against Chrome for Testing 151: other domains answer "wasn't found").
CHROME_DEBUGGER_DOMAINS = frozenset(
    {
        "Accessibility",
        "Audits",
        "CacheStorage",
        "Console",
        "CSS",
        "Database",
        "Debugger",
        "DOM",
        "DOMDebugger",
        "DOMSnapshot",
        "Emulation",
        "Fetch",
        "IO",
        "Input",
        "Inspector",
        "Log",
        "Network",
        "Overlay",
        "Page",
        "Performance",
        "Profiler",
        "Runtime",
        "Storage",
        "Target",
        "Tracing",
        "WebAudio",
        "WebAuthn",
    }
)

# CDP methods that read the whole cookie jar through the protocol. This includes
# HttpOnly and cross-site cookies that page script can never see, i.e. session
# credentials for every site the user is logged into.
COOKIE_READ_METHODS = frozenset(
    {
        "Network.getCookies",
        "Network.getAllCookies",
        "Storage.getCookies",
        "Page.getCookies",
    }
)
COOKIE_WRITE_METHODS = frozenset(
    {
        "Network.setCookie",
        "Network.setCookies",
        "Network.deleteCookies",
        "Storage.setCookies",
        "Page.deleteCookie",
    }
)
# Destroys user data outside the page (logs the user out, wipes caches/history).
BROWSING_DATA_CLEAR_METHODS = frozenset(
    {
        "Network.clearBrowserCookies",
        "Network.clearBrowserCache",
        "Storage.clearCookies",
        "Storage.clearDataForOrigin",
        "Storage.clearDataForStorageKey",
        "CacheStorage.deleteCache",
        "CacheStorage.deleteEntry",
        "Page.resetNavigationHistory",
    }
)
# The Storage domain acts on the whole profile (every origin), so only these
# frame-scoped lookups are open; cookie methods are governed by the flags above.
STORAGE_METHOD_ALLOWLIST = frozenset(
    {
        "Storage.getStorageKeyForFrame",
        "Storage.getStorageKey",
    }
)
# Methods that put local files from the KAIT host into the user's page.
FILE_UPLOAD_METHODS = frozenset({"DOM.setFileInputFiles", "Input.dispatchDragEvent"})
# Always refused on a user's tab, independent of policy flags:
# - Page.close / Page.crash would bypass the extension's tab-close consent.
# - Page.setDownloadBehavior would silently redirect the user's downloads.
# - Network.loadNetworkResource fetches arbitrary URLs (including file:) with the
#   user's credentials outside the navigation policy.
ALWAYS_DENIED_SESSION_METHODS = frozenset(
    {
        "Page.close",
        "Page.crash",
        "Page.setDownloadBehavior",
        "Network.loadNetworkResource",
    }
)
_COOKIE_HEADER_NAMES = frozenset({"cookie", "cookie2", "set-cookie", "set-cookie2"})
_REQUEST_COOKIE_HEADER_NAMES = frozenset({"cookie", "cookie2"})
_RESPONSE_COOKIE_HEADER_NAMES = frozenset({"set-cookie", "set-cookie2"})
# Target.* methods a page/child session may use. Everything else in the Target
# domain must go through the emulated browser (root) session so that the relay
# and the extension can apply tab consent.
SESSION_TARGET_METHOD_ALLOWLIST = frozenset(
    {
        "Target.setAutoAttach",
        "Target.getTargetInfo",
        "Target.detachFromTarget",
    }
)
NAVIGATION_METHODS_WITH_URL = frozenset({"Page.navigate", "Target.createTarget"})
# Focus emulation keeps a page rendering and makes it believe it has focus while its window is
# covered or minimized. Decision D10 (2026-09-24): only a tab in the session's KAIT tab group, the
# AI's own KAIT window, may get it, whether KAIT opened the tab or the owner moved it into the
# group. A tab without a group (a pop-up window a group tab opened) keeps its real focus. This is a
# fixed rule, not an operator option. The extension floor (tab_rules.js) enforces it too.
KAIT_GROUP_TAB_ONLY_METHODS = frozenset({"Emulation.setFocusEmulationEnabled"})

DEFAULT_ALLOWED_NAVIGATION_SCHEMES = frozenset({"http", "https"})
# ``about:`` URLs other than these are rewritten by Chrome to chrome:// pages.
DEFAULT_ALLOWED_ABOUT_URLS = frozenset({"about:blank"})
_C0_CONTROL_OR_SPACE = "".join(chr(code) for code in range(0x21))


@dataclass(frozen=True, slots=True)
class RelayMethodPolicy:
    """Operator policy for CDP traffic that reaches the user's real browser."""

    # Cookie values are credentials. When reads are disabled the relay also
    # strips Cookie/Set-Cookie data from Network/Fetch events (see
    # scrub_cookie_data); when writes are disabled it refuses Fetch/Network
    # header overrides that would set or inject cookies.
    allow_cookie_read: bool = False
    allow_cookie_write: bool = False
    allow_browsing_data_clear: bool = False
    allow_webauthn: bool = False
    # DOM.setFileInputFiles / file drag-and-drop read files from the KAIT host.
    # Enable only when KAIT's own filesystem gate authorised the upload source.
    allow_file_upload: bool = False
    allowed_navigation_schemes: frozenset[str] = DEFAULT_ALLOWED_NAVIGATION_SCHEMES
    allowed_about_urls: frozenset[str] = DEFAULT_ALLOWED_ABOUT_URLS

    def check(self, method: str, params: dict[str, object], *, session_level: bool) -> CdpError | None:
        """Return a :class:`CdpError` if ``method`` is refused, else ``None``."""
        if method in COOKIE_READ_METHODS and not self.allow_cookie_read:
            return CdpError.policy_denied(method, "reading the browser cookie jar is disabled")
        if method in COOKIE_WRITE_METHODS and not self.allow_cookie_write:
            return CdpError.policy_denied(method, "writing browser cookies is disabled")
        if method in BROWSING_DATA_CLEAR_METHODS and not self.allow_browsing_data_clear:
            return CdpError.policy_denied(method, "clearing browsing data is disabled")
        if method.startswith("WebAuthn.") and not self.allow_webauthn:
            return CdpError.policy_denied(method, "virtual WebAuthn authenticators are disabled")
        if session_level:
            domain = method.partition(".")[0]
            if domain not in CHROME_DEBUGGER_DOMAINS:
                return CdpError(
                    CDP_METHOD_NOT_FOUND,
                    f"'{method}' wasn't found (the {domain} domain is not available through chrome.debugger)",
                )
            if method in ALWAYS_DENIED_SESSION_METHODS:
                return CdpError.policy_denied(method, "this method is never allowed on a user's tab")
            if method.startswith("Target.") and method not in SESSION_TARGET_METHOD_ALLOWLIST:
                return CdpError.policy_denied(
                    method, "this Target command is only available on the browser (root) session"
                )
            if (
                domain == "Storage"
                and method not in STORAGE_METHOD_ALLOWLIST
                and method not in COOKIE_READ_METHODS | COOKIE_WRITE_METHODS | BROWSING_DATA_CLEAR_METHODS
            ):
                return CdpError.policy_denied(method, "profile-wide storage operations are disabled")
            if method in FILE_UPLOAD_METHODS and not self.allow_file_upload:
                if method == "DOM.setFileInputFiles" or _drag_event_has_files(params):
                    return CdpError.policy_denied(method, "uploading local files into the user's page is disabled")
            if not self.allow_cookie_write:
                refusal = _cookie_write_refusal(method, params)
                if refusal is not None:
                    return CdpError.policy_denied(method, refusal)
        if method in NAVIGATION_METHODS_WITH_URL:
            url = params.get("url")
            if method == "Target.createTarget" and url in (None, ""):
                return None  # Chrome treats a missing url as about:blank.
            refusal = self.navigation_refusal(url)
            if refusal is not None:
                return CdpError.policy_denied(method, refusal)
        return None

    def navigation_refusal(self, url: object) -> str | None:
        if not isinstance(url, str):
            return "url must be a string"
        # Chrome's URL parser strips leading/trailing C0 controls and spaces and
        # drops tab/newline anywhere; refuse inputs whose parsed form could
        # differ from what is inspected here.
        normalized = url.strip(_C0_CONTROL_OR_SPACE)
        if any(ch in normalized for ch in ("\t", "\n", "\r")):
            return "url contains control characters"
        try:
            scheme = urlsplit(normalized).scheme.lower()
        except ValueError:
            return "url is not a valid absolute URL"
        if not scheme:
            return "url must be absolute"
        if scheme == "about":
            if normalized.lower() in self.allowed_about_urls:
                return None
            return f"about: URL is not allowed (allowed: {sorted(self.allowed_about_urls)})"
        if scheme not in self.allowed_navigation_schemes:
            return f"URL scheme '{scheme}' is not allowed (allowed: {sorted(self.allowed_navigation_schemes)})"
        return None

    def scrub_event(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Remove cookie values from a tab event unless cookie reads are allowed."""
        if self.allow_cookie_read:
            return params
        return scrub_cookie_data(method, params)


def tab_method_refusal(method: str, *, kait_group_id: int | None) -> CdpError | None:
    """The tab-scoped floor on a tab's session: ``None`` when ``method`` may run on this tab.

    ``kait_group_id`` is the KAIT tab group the extension reported for the tab (``groupId`` of
    ``tab_shared``). It is None for a pop-up window opened from a group tab.
    """
    in_kait_group = isinstance(kait_group_id, int) and not isinstance(kait_group_id, bool) and kait_group_id >= 0
    if method in KAIT_GROUP_TAB_ONLY_METHODS and not in_kait_group:
        return CdpError.policy_denied(
            method, "focus emulation is allowed only on tabs in the KAIT tab group (the AI's own KAIT window)"
        )
    return None


def _drag_event_has_files(params: dict[str, object]) -> bool:
    data = params.get("data")
    return isinstance(data, dict) and bool(data.get("files"))


def _header_names(headers: object) -> set[str]:
    if isinstance(headers, dict):
        return {str(name).lower() for name in headers}
    if isinstance(headers, list):
        return {str(entry.get("name", "")).lower() for entry in headers if isinstance(entry, dict)}
    return set()


def _cookie_write_refusal(method: str, params: dict[str, object]) -> str | None:
    if method in ("Fetch.fulfillRequest", "Fetch.continueResponse"):
        if _header_names(params.get("responseHeaders")) & _RESPONSE_COOKIE_HEADER_NAMES:
            return "Set-Cookie response headers would write browser cookies"
        binary = params.get("binaryResponseHeaders")
        if isinstance(binary, str) and binary:
            try:
                decoded = base64.b64decode(binary, validate=True).decode("latin-1").lower()
            except (binascii.Error, ValueError):
                return "binaryResponseHeaders is not valid base64"
            if "set-cookie" in decoded:
                return "Set-Cookie response headers would write browser cookies"
    elif method == "Fetch.continueRequest":
        if _header_names(params.get("headers")) & _REQUEST_COOKIE_HEADER_NAMES:
            return "overriding the Cookie request header is disabled"
    elif method == "Network.setExtraHTTPHeaders":
        if _header_names(params.get("headers")) & _REQUEST_COOKIE_HEADER_NAMES:
            return "injecting a Cookie request header is disabled"
    return None


def _without_cookie_headers(headers: object) -> object:
    if isinstance(headers, dict):
        if not any(str(name).lower() in _COOKIE_HEADER_NAMES for name in headers):
            return headers
        return {name: value for name, value in headers.items() if str(name).lower() not in _COOKIE_HEADER_NAMES}
    if isinstance(headers, list):
        return [
            entry
            for entry in headers
            if not (isinstance(entry, dict) and str(entry.get("name", "")).lower() in _COOKIE_HEADER_NAMES)
        ]
    return headers


def _scrub_message(container: object, header_keys: tuple[str, ...], drop_keys: tuple[str, ...]) -> object:
    if not isinstance(container, dict):
        return container
    updated = dict(container)
    for key in header_keys:
        if key in updated:
            updated[key] = _without_cookie_headers(updated[key])
    for key in drop_keys:
        updated.pop(key, None)
    return updated


# event method -> (top-level header keys, top-level keys to drop, nested request/response keys)
_COOKIE_EVENT_RULES: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "Network.requestWillBeSentExtraInfo": (("headers",), ("associatedCookies",), ()),
    "Network.responseReceivedExtraInfo": (
        ("headers",),
        ("headersText", "blockedCookies", "exemptedCookies", "cookiePartitionKey"),
        (),
    ),
    "Network.requestWillBeSent": ((), (), ("request", "redirectResponse")),
    "Network.responseReceived": ((), (), ("response",)),
    "Network.webSocketWillSendHandshakeRequest": ((), (), ("request",)),
    "Network.webSocketHandshakeResponseReceived": ((), (), ("response",)),
    "Fetch.requestPaused": (("responseHeaders",), (), ("request",)),
    "Network.requestIntercepted": (("responseHeaders",), (), ("request",)),
}


def scrub_cookie_data(method: str, params: dict[str, Any]) -> dict[str, Any]:
    """Strip Cookie/Set-Cookie values and cookie lists from Network/Fetch events."""
    rule = _COOKIE_EVENT_RULES.get(method)
    if rule is None:
        return params
    header_keys, drop_keys, nested_keys = rule
    scrubbed = _scrub_message(params, header_keys, drop_keys)
    assert isinstance(scrubbed, dict)
    for key in nested_keys:
        if key in scrubbed:
            scrubbed[key] = _scrub_message(
                scrubbed[key], ("headers", "requestHeaders"), ("headersText", "requestHeadersText")
            )
    return scrubbed


CdpTokenTransport = Literal["path", "header"]


_SESSION_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]{22}$")
_SESSION_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{32,256}$")


@dataclass(frozen=True, slots=True)
class RelayConfig:
    """Runtime limits and security settings of one relay session."""

    # Extension IDs whose ``chrome-extension://<id>`` Origin may connect. The connector hub
    # passes exactly one: the extension id of the trust the session was offered to
    # (``hub.py``). Required: any other installed extension could otherwise try the socket.
    allowed_extension_ids: frozenset[str] | None = None
    # The session token the extension must present in ``hello``. The hub derives it from the
    # authenticated control connection (``connector_crypto.derive_relay_token``) and the
    # extension derives the same value; it is never sent to the extension. None = random
    # (offline tests that play the extension read it from the relay).
    pairing_token: str | None = field(default=None, repr=False)
    # The session key of the hub's ``session_offer``; the extension echoes it in ``hello``.
    session_key: str | None = None
    # Explicit development-only opt-out of pinning; records a security warning.
    allow_unpinned_extension_ids: bool = False
    client_name: str = "KAIT"
    # How the CDP client proves possession of the CDP capability token.
    # "header" (default): token must be sent as ``Authorization: Bearer``; pass
    #   ``RelayHandle.cdp_headers`` as Browser-Use ``headers=``. The URL is not secret.
    # "path": token is a path segment of cdp_http_url so a bare ``cdp_url`` works,
    #   but the secret then reaches httpx INFO request logs, Browser-Use debug logs
    #   and any state that records ``cdp_url``. Compatibility use only.
    cdp_token_transport: CdpTokenTransport = "header"
    pairing_timeout_s: float = 300.0
    hello_timeout_s: float = 10.0
    extension_heartbeat_timeout_s: float = 60.0
    command_timeout_s: float = 120.0
    tab_operation_timeout_s: float = 30.0
    max_message_bytes: int = 256 * 1024 * 1024
    max_outbound_queue_messages: int = 4096
    max_outbound_queue_bytes: int = 512 * 1024 * 1024
    max_pending_requests: int = 1024
    max_failed_auth_attempts: int = 5
    method_policy: RelayMethodPolicy = field(default_factory=RelayMethodPolicy)

    def __post_init__(self) -> None:
        if self.allowed_extension_ids is None:
            if not self.allow_unpinned_extension_ids:
                raise ValueError(
                    "allowed_extension_ids is required (set allow_unpinned_extension_ids=True only for development)"
                )
        else:
            ids = frozenset(self.allowed_extension_ids)
            if not ids:
                raise ValueError("allowed_extension_ids must be a non-empty set")
            for extension_id in ids:
                if not EXTENSION_ID_PATTERN.fullmatch(extension_id):
                    raise ValueError(f"invalid Chrome extension id: {extension_id!r}")
            object.__setattr__(self, "allowed_extension_ids", ids)
        if self.pairing_token is not None and not _SESSION_TOKEN_PATTERN.fullmatch(self.pairing_token):
            raise ValueError("pairing_token must be 32-256 base64url characters")
        if self.session_key is not None and not _SESSION_KEY_PATTERN.fullmatch(self.session_key):
            raise ValueError("session_key must be a 22 character identifier")
        if self.cdp_token_transport not in ("path", "header"):
            raise ValueError("cdp_token_transport must be 'path' or 'header'")
        if not re.fullmatch(r"[A-Za-z0-9 ._-]{1,40}", self.client_name):
            raise ValueError("client_name must be 1-40 characters of letters, digits, space, '.', '_' or '-'")
        for name in (
            "pairing_timeout_s",
            "hello_timeout_s",
            "extension_heartbeat_timeout_s",
            "command_timeout_s",
            "tab_operation_timeout_s",
        ):
            if not float(getattr(self, name)) > 0:
                raise ValueError(f"{name} must be positive")
        for name in (
            "max_message_bytes",
            "max_outbound_queue_messages",
            "max_outbound_queue_bytes",
            "max_pending_requests",
            "max_failed_auth_attempts",
        ):
            if int(getattr(self, name)) < 1:
                raise ValueError(f"{name} must be >= 1")
