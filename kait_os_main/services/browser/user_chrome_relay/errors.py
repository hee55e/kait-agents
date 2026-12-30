"""Error types for the user-Chrome relay.

Two families live here:

* :class:`CdpError` is a protocol-level error that is returned to the CDP
  client (Browser-Use) as ``{"error": {"code", "message"}}``. The relay never
  answers an unsupported or refused command with a fabricated success.
* :class:`UserChromeRelayError` subclasses are raised to the KAIT host process
  (dispatcher) through :class:`~.relay.RelayHandle`.
"""

from __future__ import annotations

# JSON-RPC / CDP error codes as used by Chromium's DevTools protocol handler.
CDP_PARSE_ERROR = -32700
CDP_INVALID_REQUEST = -32600
CDP_METHOD_NOT_FOUND = -32601
CDP_INVALID_PARAMS = -32602
CDP_SERVER_ERROR = -32000
CDP_SESSION_NOT_FOUND = -32001

_MAX_ERROR_MESSAGE_CHARS = 2000


class CdpError(Exception):
    """A CDP protocol error destined for the CDP client."""

    def __init__(self, code: int, message: str) -> None:
        text = str(message)
        if len(text) > _MAX_ERROR_MESSAGE_CHARS:
            text = text[:_MAX_ERROR_MESSAGE_CHARS] + "..."
        super().__init__(text)
        self.code = int(code)
        self.message = text

    def to_wire(self) -> dict[str, object]:
        return {"code": self.code, "message": self.message}

    @classmethod
    def unsupported(cls, method: str, detail: str = "") -> "CdpError":
        suffix = f": {detail}" if detail else ""
        return cls(CDP_SERVER_ERROR, f"{method} is not supported by the KAIT user Chrome relay{suffix}")

    @classmethod
    def policy_denied(cls, method: str, detail: str) -> "CdpError":
        return cls(CDP_SERVER_ERROR, f"KAIT user Chrome relay policy denied {method}: {detail}")


class UserChromeRelayError(RuntimeError):
    """Base class for relay errors surfaced to the KAIT host process."""


class RelayClosedError(UserChromeRelayError):
    """The session has ended; the relay cannot be used any more.

    ``code`` is the typed end reason (``protocol.END_REASON_*``); ``reason`` is prose for logs.
    """

    def __init__(self, reason: str, *, code: str | None = None) -> None:
        super().__init__(f"KAIT user Chrome relay is closed: {reason}")
        self.reason = reason
        self.code = code


class PairingDeniedError(RelayClosedError):
    """The owner declined the pairing request on the connector's approval page."""


class ExtensionConnectTimeoutError(UserChromeRelayError, TimeoutError):
    """The extension did not start the offered session (or finish pairing) in the requested time."""


class ConnectorHubError(UserChromeRelayError):
    """A connector hub operation failed; ``code`` is the stable reason Studio and the AI see."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class PairingFailedError(ConnectorHubError):
    """A pairing ticket did not produce a trust (expired, burned, interrupted, id not pinned)."""


class SessionOfferError(ConnectorHubError):
    """A session could not be offered to, or was refused by, the owner's browser.

    ``refusal_code`` is the browser's own refusal (``hub_protocol.SESSION_REFUSAL_CODES``) when
    the extension refused; None when KAIT decided before asking.
    """

    def __init__(self, code: str, message: str, *, refusal_code: str | None = None) -> None:
        super().__init__(code, message)
        self.refusal_code = refusal_code


class BrowserNotFoundError(UserChromeRelayError):
    """The owner's browser (a family of ``browsers.BROWSER_FAMILIES``) could not be located.

    ``family`` names the browser that was asked for; it is None when no connectable
    browser at all was found.
    """

    def __init__(self, message: str, *, family: str | None = None) -> None:
        super().__init__(message)
        self.family = family


# The name from when Google Chrome was the only browser KAIT could connect to.
ChromeNotFoundError = BrowserNotFoundError
