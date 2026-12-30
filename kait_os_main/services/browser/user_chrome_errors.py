"""Typed failures of runtime='user_chrome' (the owner's own Chrome or Edge) and their recovery.

Every way a connection to the owner's browser can fail has its own ``error_code``, a
``recovery`` the AI and Studio can act on, and ``side_effect_started`` (did anything already
happen in the owner's browser - a KAIT window, a click?). ``services/browser/user_chrome.py`` raises
them; the viewport API returns them as HTTP 424 with the same fields, and the browser tool hands
them to the AI unchanged. Messages never carry tickets, tokens, keys or relay addresses.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from kait_os_main.services.browser.user_chrome_relay import BrowserNotFoundError, RelayClosedError, SessionOfferError
from kait_os_main.services.browser.user_chrome_relay import hub as hub_module
from kait_os_main.services.browser.user_chrome_relay import protocol as relay_wire
from kait_os_main.services.browser.user_chrome_relay.browsers import BROWSER_FAMILIES

JsonObject = dict[str, object]


class UserChromeConnectError(RuntimeError):
    """A connection to the owner's browser did not complete; nothing was left attached.

    ``side_effect_started`` says whether anything already happened in the owner's browser (for
    example a KAIT window was opened) before the failure.
    """

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        recovery: Mapping[str, object] | None = None,
        side_effect_started: bool | None = False,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.recovery: JsonObject = dict(recovery or {})
        self.side_effect_started = side_effect_started


def not_found_error(exc: BrowserNotFoundError) -> UserChromeConnectError:
    family = getattr(exc, "family", None)
    if family in BROWSER_FAMILIES:
        name = BROWSER_FAMILIES[family].display_name
        hint = f"Install {name}, or connect a browser this computer has (Google Chrome or Microsoft Edge)."
    else:
        hint = "Install Google Chrome or Microsoft Edge, then retry."
    return UserChromeConnectError(
        "browser_user_chrome_not_found",
        str(exc),
        recovery={
            "safe_retry": True,
            "requires_owner_action": True,
            "hint": hint,
            **({"browser": family} if family else {}),
        },
    )


# Loopback relay/hub addresses (a CDP connection error names them) never reach the model or events.
_LOOPBACK_ADDRESS = re.compile(r"\b(?:wss?|https?)://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?[^\s'\")]*", re.IGNORECASE)
_MAX_UNDERLYING_CHARS = 300


def display_safe_error_text(value: object) -> str | None:
    """An underlying error's text for a model-visible result: loopback addresses removed, bounded."""
    if value is None:
        return None
    text = _LOOPBACK_ADDRESS.sub("<local connection>", str(value)).strip()
    if len(text) > _MAX_UNDERLYING_CHARS:
        text = text[: _MAX_UNDERLYING_CHARS - 1] + "…"
    return text or None


def unavailable_error(message: str, *, reason: str | None = None) -> UserChromeConnectError:
    return UserChromeConnectError(
        "browser_user_chrome_unavailable",
        message,
        recovery={"safe_retry": False, **({"reason": reason} if reason else {})},
    )


def session_offer_error(exc: SessionOfferError, family: str) -> UserChromeConnectError:
    spec = BROWSER_FAMILIES.get(family)
    name = spec.display_name if spec is not None else "the browser"
    code = exc.code
    if code == hub_module.OFFER_ERROR_PAUSED:
        return UserChromeConnectError(
            "browser_user_chrome_paused_by_owner",
            f"The owner stopped KAIT in {name}. Only the owner can allow it again from the KAIT Connector button.",
            recovery={"safe_retry": True, "requires_owner_action": True, "next_action": "ask_owner_to_resume_in_browser"},
        )
    if code == hub_module.OFFER_ERROR_RELOAD_REQUIRED:
        return UserChromeConnectError(
            "browser_user_chrome_extension_reload_required",
            f"The KAIT Browser Connector in {name} must be reloaded before KAIT can use it.",
            recovery={
                "safe_retry": True,
                "requires_owner_action": True,
                "next_action": "ask_owner_to_reload_extension",
                **({"extensions_page": spec.extensions_page} if spec is not None else {}),
            },
        )
    if code == hub_module.OFFER_ERROR_TRUST_REVOKED:
        return UserChromeConnectError(
            "browser_user_chrome_trust_revoked",
            f"The pairing with {name} was revoked; the owner must connect it again.",
            recovery={"safe_retry": False, "requires_owner_action": True, "next_action": "ask_owner_to_connect_in_studio"},
        )
    if code == hub_module.OFFER_ERROR_NOT_CONNECTED:
        return UserChromeConnectError(
            "browser_user_chrome_waiting_for_extension",
            f"{name} disconnected from KAIT before the session started.",
            recovery={"safe_retry": True, "requires_owner_action": False, "next_action": "retry"},
        )
    if code == hub_module.OFFER_ERROR_POLICY_DISABLED:
        # KAIT's own switch refused (it was turned off between the gate and the offer): the browser
        # was never asked, so this is not the browser refusing.
        return UserChromeConnectError(
            "browser_user_chrome_turned_off",
            f"The owner's browser is switched off in KAIT's browser settings, so KAIT did not ask {name} for a session.",
            recovery={"safe_retry": False, "requires_owner_action": True, "next_action": "ask_owner_to_enable_in_studio"},
        )
    if code == hub_module.OFFER_ERROR_POLICY_UNAVAILABLE:
        return UserChromeConnectError(
            "browser_user_chrome_unavailable",
            f"KAIT could not read its browser settings, so it did not ask {name} for a session.",
            recovery={"safe_retry": True, "requires_owner_action": False, "next_action": "retry", "reason": "policy_unavailable"},
        )
    if code == hub_module.OFFER_ERROR_TIMEOUT:
        # The browser may have opened its KAIT window before the answer was late: unknown, not "no".
        return UserChromeConnectError(
            "browser_user_chrome_session_start_timeout",
            f"{name} did not answer the session request in time.",
            recovery={"safe_retry": True, "workspace_created": None},
            side_effect_started=None,
        )
    return UserChromeConnectError(
        "browser_user_chrome_session_refused",
        f"{name} refused the KAIT session ({exc.refusal_code or code}).",
        recovery={"safe_retry": code == hub_module.OFFER_ERROR_BUSY, "refusal": exc.refusal_code or code},
    )


def user_chrome_session_end_error(
    code: str | None, family: str | None, *, side_effect_started: bool | None = None
) -> UserChromeConnectError:
    """What the AI learns when the owner's browser ended its session (typed by the relay end code).

    ``side_effect_started`` is None by default: an action that was running when the session ended
    may or may not have reached the page, and KAIT does not guess.
    """
    spec = BROWSER_FAMILIES.get(family or "")
    name = spec.display_name if spec is not None else "the browser"
    if code in (relay_wire.END_REASON_OWNER_STOP, relay_wire.END_REASON_INFOBAR_CANCEL, relay_wire.END_REASON_PAUSED):
        return UserChromeConnectError(
            "browser_user_chrome_stopped_by_owner",
            f"The owner stopped KAIT in {name}. Only the owner can allow it again from the KAIT Connector button.",
            recovery={"safe_retry": False, "requires_owner_action": True, "next_action": "ask_owner_to_resume_in_browser"},
            side_effect_started=side_effect_started,
        )
    if code == relay_wire.END_REASON_WORKSPACE_CLOSED_BY_OWNER:
        return UserChromeConnectError(
            "browser_user_chrome_workspace_closed_by_owner",
            f"The owner closed the KAIT window in {name}. Do not reopen it in this turn without asking.",
            recovery={"safe_retry": False, "requires_owner_action": True, "next_action": "ask_owner_before_reopening"},
            side_effect_started=side_effect_started,
        )
    if code == relay_wire.END_REASON_REVOKED:
        return UserChromeConnectError(
            "browser_user_chrome_trust_revoked",
            f"The pairing with {name} was revoked; the owner must connect it again.",
            recovery={"safe_retry": False, "requires_owner_action": True, "next_action": "ask_owner_to_connect_in_studio"},
            side_effect_started=side_effect_started,
        )
    if code == relay_wire.END_REASON_POLICY_DISABLED:
        return UserChromeConnectError(
            "browser_user_chrome_closed",
            f"The owner switched off KAIT's use of {name} (browser connector settings).",
            recovery={"safe_retry": False, "requires_owner_action": True, "reason": code},
            side_effect_started=side_effect_started,
        )
    return UserChromeConnectError(
        "browser_user_chrome_closed",
        f"The {name} session ended ({code or 'closed'}).",
        recovery={"safe_retry": True, "reason": code or "closed"},
        side_effect_started=side_effect_started,
    )


def closed_during_start_error(exc: RelayClosedError, family: str) -> UserChromeConnectError:
    # The KAIT window was already being set up in the owner's browser.
    error = user_chrome_session_end_error(exc.code, family, side_effect_started=True)
    if error.error_code == "browser_user_chrome_closed" and exc.code not in (relay_wire.END_REASON_POLICY_DISABLED,):
        spec = BROWSER_FAMILIES.get(family)
        name = spec.display_name if spec is not None else "the browser"
        return UserChromeConnectError(
            "browser_user_chrome_closed",
            f"The {name} session ended before it was ready ({exc.code or 'closed'}).",
            recovery={"safe_retry": True},
            side_effect_started=True,
        )
    return error


def waiting_error(running: dict[str, bool | None], *, host_healthy: bool | None = None) -> UserChromeConnectError:
    names = " or ".join(BROWSER_FAMILIES[item].display_name for item in running if item in BROWSER_FAMILIES) or "the browser"
    values = list(running.values())
    if values and all(value is False for value in values):
        return UserChromeConnectError(
            "browser_user_chrome_waiting_for_browser",
            f"{names} is not running. KAIT never starts the owner's browser; ask the owner to open it.",
            recovery={
                "safe_retry": True,
                "requires_owner_action": True,
                "browser_running": False,
                "next_action": "ask_owner_to_open_browser",
            },
        )
    return UserChromeConnectError(
        "browser_user_chrome_waiting_for_extension",
        f"{names} is paired with KAIT but its connector did not reconnect. "
        "Ask the owner to press [다시 연결] (Reconnect) for this browser in KAIT Studio.",
        recovery={
            "safe_retry": True,
            "requires_owner_action": True,
            "browser_running": True if any(value is True for value in values) else None,
            "next_action": "ask_owner_to_reconnect_in_studio",
            "host_healthy": host_healthy,
        },
    )


__all__ = [
    "UserChromeConnectError",
    "closed_during_start_error",
    "not_found_error",
    "session_offer_error",
    "unavailable_error",
    "user_chrome_session_end_error",
    "waiting_error",
]
