"""Focus emulation for Browser-Use page sessions: which tabs may get it, and turning it on once.

A browser draws a tab only while it is the front tab of a shown window. A covered or minimized
window makes its tab ``hidden``: pointer commands stall or crawl, and a screenshot never gets a
frame. ``Emulation.setFocusEmulationEnabled`` (Playwright's Chromium default) keeps that one page
rendering and believing it has focus. It raises, restores or focuses no window, and keystrokes
still go only to the page they were sent to.

Which tabs may get it:

* A disposable browser that KAIT launched and owns (ephemeral runtime): every page, on its
  first touch (2026-09-23, S3).
* ``runtime='user_chrome'`` (decision D10, 2026-09-24): only tabs in the session's KAIT tab
  group. That group is the AI's own KAIT window: tabs KAIT opened (``agent``) and tabs the owner
  moved into the group (``user``). The relay reports group membership for each tab. A pop-up
  window opened from a group tab has no group, so it is outside the KAIT window. Outside the group
  the owner's tabs keep their real focus. Decision D5 applies there: real (slow) pointer input
  with an honest ``hidden`` report, and captures are refused at once.
* Nothing else (``cdp_url`` attach, remote, persistent profile, cloud).

For ``user_chrome`` three layers hold this rule. This module decides. The relay refuses the
method on a tab without a group (``user_chrome_relay.policy.tab_method_refusal``), and the
extension's floor (``kait_browser_extension/src/tab_rules.js``) refuses it as well.

Emulation is turned on once for each page CDP session, on the first pointer command or capture,
whether or not the tab is visible. If it is turned on only after a tab has gone hidden, the
selected tab of that window loses ``hasFocus`` and stops getting focus events (measured
2026-09-23). Detaching the debugger clears it, and so does a tab leaving the group, because the
extension detaches the tab it stops sharing. When it turns on for a KAIT-group tab, the page draws
once (two animation frames, bounded) before the caller sends anything: a click sent before that
first frame could miss a cross-site iframe while reporting success (2026-09-25). A page that did
not draw in time is reported (``first_frame``), never assumed drawn.

Focus emulation keeps the page believing it is in front, but a minimized window still produces
no new frames, and ``Page.captureScreenshot`` waits for one. On a page that is not changing none
may come for the whole capture budget. So a capture of a focus-emulated KAIT-group tab runs inside
``ScreencastFramePump``: a screencast on the same page session, started before the capture and
stopped right after it, makes the browser draw the tab (2026-09-25). The pixels still come from
``Page.captureScreenshot``; the page cannot observe a screencast, and no window moves.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
# quality-gate: allow-any because=Browser-Use/CDP sessions are untyped objects at this runtime boundary
from typing import Any

from kait_os_main.contracts.browser import BrowserRuntimeMode

#: A disposable browser KAIT launched: every page may be emulated.
FOCUS_SCOPE_KAIT_OWNED_BROWSER = "kait_owned_browser"
#: runtime='user_chrome', a tab in the session's KAIT tab group (the AI's own KAIT window).
FOCUS_SCOPE_KAIT_GROUP_TAB = "kait_group_tab"
#: runtime='user_chrome', any other tab (a pop-up window, or a tab the relay does not list).
FOCUS_SCOPE_OUTSIDE_KAIT_GROUP = "outside_kait_group"
EMULATED_FOCUS_SCOPES = frozenset({FOCUS_SCOPE_KAIT_OWNED_BROWSER, FOCUS_SCOPE_KAIT_GROUP_TAB})

#: Why a tab outside the KAIT group was not given focus emulation (typed, never prose).
FOCUS_EMULATION_NOT_ALLOWED = "not_allowed_outside_kait_group"
FOCUS_EMULATION_TIMEOUT_SECONDS = 0.75
# How many bounded attempts a capture of a focus-emulated KAIT-group tab gets inside its budget.
# Measured 2026-09-25 on headed Chromium 151 (disposable profile, KAIT window minimized): the
# first Page.captureScreenshot never returns, and a re-issued one returns soon after. With one
# 8 s attempt 0/4 captures succeeded. With three attempts they took 3.3-4.3 s and 1 in 7 failed.
# With five attempts 4/4 succeeded in 2.2-3.0 s. Edge 153 returned on the second request in
# every run (about 2.8 s with three attempts).
FOCUS_EMULATED_CAPTURE_ATTEMPTS = 5
# The frame pump's screencast. Measured 2026-09-25 on headed Chromium 151 (disposable profile, KAIT
# window minimized, AI tab focus-emulated, page unchanged since the window was minimized, 8 s
# budget, relay + extension in between):
#   capture attempts alone                                   7/14 got pixels, 2.1-5.5 s when they did
#   pump started after the first attempt timed out           15/20 (png 6/10, 64 px jpeg 9/10)
#   pump started before the first attempt, 64 px jpeg        5/10
#   pump started before the first attempt, full-size png     22/22, 0.4-1.6 s
# so the pump starts before the capture, with full-size png frames. The shipped capture path then
# got pixels in 16/16 on Chromium (0.4-0.6 s) and 16/16 on headed Edge 153 (0.03-0.11 s; Edge got
# them without the pump too, in about 1.7 s). The pixels still come from Page.captureScreenshot,
# and every trial that painted a new color before minimizing (8 per browser) captured that color.
# The screencast frames are never read or acknowledged, and the pump stops right after the capture:
# each capture let 2 frames through (8/8, 22 KB each on the test page). everyNthFrame=1000 let none
# through but left one Chromium capture waiting 6.75 s of 16, so every frame stays on.
FRAME_PUMP_SCREENCAST_PARAMS: dict[str, object] = {"format": "png", "everyNthFrame": 1}
FRAME_PUMP_COMMAND_TIMEOUT_SECONDS = 0.75
# After focus emulation turns on for a KAIT-group tab, the page draws once before anything else is
# sent. Measured 2026-09-25 on headed Chromium 151 (disposable profile, the KAIT window covered by
# the owner's focused window, a fresh group tab that had drawn nothing, its first pointer command a
# click on a button inside a cross-site iframe): with the click sent right after the command, 4 of
# 12 clicks were lost while the click reported success (and 2 of 6 in an earlier run); after two
# animation frames, 12 of 12 landed. The wait took 0.02-0.48 s and once reached its bound.
FIRST_FRAME_TIMEOUT_SECONDS = 1.0
FIRST_FRAME_EXPRESSION = "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))"
FIRST_FRAME_DRAWN = "drawn"
_MAX_DETAIL_CHARS = 300
_REGISTRY_ATTRIBUTE = "_focus_emulated_cdp_sessions"


@dataclass(frozen=True, slots=True)
class FocusEmulationOutcome:
    """What happened to focus emulation for one page CDP session.

    ``enabled`` means that the browser accepted the command for this session (now or earlier).
    It does not mean that any window has focus. ``first_frame`` is set only when this call turned
    emulation on for a KAIT-group tab: ``drawn``, or ``not_drawn:<error>`` when the page did not
    draw inside :data:`FIRST_FRAME_TIMEOUT_SECONDS` (pointer input sent then may be lost).
    """

    scope: str | None
    enabled: bool = False
    reason: str | None = None
    detail: str | None = None
    first_frame: str | None = None

    @property
    def attempted_and_failed(self) -> bool:
        return self.scope in EMULATED_FOCUS_SCOPES and not self.enabled

    @property
    def first_frame_missing(self) -> bool:
        return self.first_frame is not None and self.first_frame != FIRST_FRAME_DRAWN

    def capture_attempts(self, default: int) -> int:
        """Bounded capture attempts: more, shorter ones for a focus-emulated KAIT-group tab."""
        if self.scope == FOCUS_SCOPE_KAIT_GROUP_TAB and self.enabled:
            return FOCUS_EMULATED_CAPTURE_ATTEMPTS
        return default

    def report(self) -> dict[str, object]:
        """The ``focus_emulation`` block that hidden-tab results carry."""
        block: dict[str, object] = {"scope": self.scope, "enabled": self.enabled}
        if self.reason:
            block["reason"] = self.reason
        if self.detail:
            block["detail"] = self.detail
        if self.first_frame_missing:
            block["first_frame"] = self.first_frame
        return block


def owns_ephemeral_browser(session: Any) -> bool:
    """A disposable browser KAIT launched: the only whole browser KAIT may emulate focus in."""
    mode_reader = getattr(session, "resolved_runtime_mode", None)
    owns_reader = getattr(session, "_owns_runtime", None)
    if not callable(mode_reader) or not callable(owns_reader):
        return False
    return mode_reader() is BrowserRuntimeMode.EPHEMERAL and bool(owns_reader())


def _is_user_chrome(session: Any) -> bool:
    reader = getattr(session, "_resolved_user_chrome", None)
    return bool(reader()) if callable(reader) else False


def _relay_tab_groups(session: Any) -> dict[str, int | None]:
    """runtime='user_chrome': every tab the relay lists, target id -> its KAIT group (None: pop-up)."""
    reader = getattr(session, "user_chrome_tab_group_ids", None)
    if not callable(reader):
        return {}
    try:
        groups = reader()
    except Exception:
        return {}
    return groups if isinstance(groups, dict) else {}


def _valid_group_id(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def kait_group_id_of(session: Any, target_id: object) -> int | None:
    """runtime='user_chrome': the KAIT tab group that the relay reports for this target, else None."""
    if not isinstance(target_id, str) or not target_id:
        return None
    return _valid_group_id(_relay_tab_groups(session).get(target_id))


def is_outside_kait_window(session: Any, target_id: object) -> bool:
    """The relay lists this tab without a KAIT group: a pop-up window opened from a group tab.

    False when the relay does not list the tab at all - then nothing is known about its window.
    """
    if not _is_user_chrome(session) or not isinstance(target_id, str) or not target_id:
        return False
    groups = _relay_tab_groups(session)
    return target_id in groups and _valid_group_id(groups[target_id]) is None


def focus_emulation_scope(session: Any, target_id: object) -> str | None:
    """Which focus-emulation rule governs ``target_id``: a ``FOCUS_SCOPE_*`` value, or None when
    the runtime is neither KAIT's own disposable browser nor the owner's browser."""
    if owns_ephemeral_browser(session):
        return FOCUS_SCOPE_KAIT_OWNED_BROWSER
    if _is_user_chrome(session):
        if kait_group_id_of(session, target_id) is not None:
            return FOCUS_SCOPE_KAIT_GROUP_TAB
        return FOCUS_SCOPE_OUTSIDE_KAIT_GROUP
    return None


def outside_kait_window_recovery(browser_name: str) -> dict[str, object]:
    """Recovery for a hidden tab the relay lists outside the KAIT group (a pop-up window).

    Selecting its tab raises nothing, and focus emulation is only for tabs of the KAIT group,
    so the one thing that helps is the owner showing that window.
    """
    return {
        "next_action": "ask_owner_to_show_window",
        "safe_retry": True,
        "requires_owner_attention": True,
        "hint": (
            f"This tab is in a window of the owner's {browser_name} outside the KAIT window (a pop-up "
            "that a KAIT tab opened), and that window is covered or minimized. KAIT keeps only tabs of "
            "its own KAIT group rendering and never raises, restores or focuses the owner's windows: "
            "ask the owner to show that window. Keyboard, evaluate, navigate and snapshot still work."
        ),
    }


def unconfirmed_draw_recovery() -> dict[str, object]:
    """Recovery for pointer input sent to an emulated KAIT-group tab whose drawing was not confirmed.

    The first frame did not come in time, or the visibility read failed. The tab is already kept
    rendering, so selecting it or showing a window is not the fix; the input was sent and may or
    may not have landed, so repeating it blindly is not safe either (a second click on "Pay").
    """
    return {
        "next_action": "observe_state_then_retry",
        "safe_retry": False,
        "requires_owner_attention": False,
        "hint": (
            "KAIT keeps this KAIT-group tab rendering, but it could not confirm that the page had drawn "
            "when the input was sent, so the input may not have landed. Take a snapshot to see whether "
            "it did before repeating it. Selecting the tab or showing its window is not needed."
        ),
    }


def is_emulated_kait_group_tab(outcome: FocusEmulationOutcome | None) -> bool:
    """A tab of the KAIT group whose focus emulation the browser accepted."""
    return outcome is not None and outcome.scope == FOCUS_SCOPE_KAIT_GROUP_TAB and outcome.enabled


def _recording_screencast_active(session: Any, cdp_session: Any) -> bool:
    """Browser-Use's own video recorder already runs a screencast on this page session."""
    browser_session = getattr(session, "browser_session", None)
    watchdog = getattr(browser_session, "_recording_watchdog", None)
    return (
        watchdog is not None
        and getattr(watchdog, "_recorder", None) is not None
        and getattr(watchdog, "_current_session_id", None) == getattr(cdp_session, "session_id", None)
    )


class ScreencastFramePump:
    """Keeps a focus-emulated KAIT-group tab producing frames while a capture waits for one.

    ``start`` runs ``Page.startScreencast`` on the page session the capture uses; ``stop`` ends
    only a screencast this pump started. Neither raises: ``state`` records what happened
    (``idle``, ``started``, ``stopped``, ``skipped:<why>``, ``failed:<error>``,
    ``stop_failed:<error>``), and ``report()`` is the ``frame_pump`` block a result carries.
    """

    def __init__(self, session: Any, cdp_session: Any) -> None:
        self._session = session
        self._cdp_session = cdp_session
        self.state = "idle"
        self.detail: str | None = None

    async def start(self) -> None:
        if self.state != "idle":
            return
        if _recording_screencast_active(self._session, self._cdp_session):
            # Frames already flow, and stopping that screencast would end the owner's recording.
            self.state = "skipped:recording_screencast_active"
            return
        try:
            await asyncio.wait_for(
                self._cdp_session.cdp_client.send.Page.startScreencast(
                    params=dict(FRAME_PUMP_SCREENCAST_PARAMS), session_id=self._cdp_session.session_id,
                ),
                timeout=FRAME_PUMP_COMMAND_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            self.state = f"failed:{type(exc).__name__}"
            self.detail = _cdp_error_detail(exc)
            return
        self.state = "started"

    async def stop(self) -> None:
        if self.state != "started":
            return
        try:
            await asyncio.wait_for(
                self._cdp_session.cdp_client.send.Page.stopScreencast(params={}, session_id=self._cdp_session.session_id),
                timeout=FRAME_PUMP_COMMAND_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            self.state = f"stop_failed:{type(exc).__name__}"
            self.detail = _cdp_error_detail(exc)
            return
        self.state = "stopped"

    def report(self) -> dict[str, object]:
        block: dict[str, object] = {"kind": "screencast", "state": self.state}
        if self.detail:
            block["detail"] = self.detail
        return block


def frame_pump_for(session: Any, cdp_session: Any, outcome: FocusEmulationOutcome | None) -> ScreencastFramePump | None:
    """A pump for a focus-emulated tab of the KAIT group; None for every other capture (not measured)."""
    if cdp_session is None or not is_emulated_kait_group_tab(outcome):
        return None
    return ScreencastFramePump(session, cdp_session)


def frame_timeout_details(
    outcome: FocusEmulationOutcome | None, pump: ScreencastFramePump | None,
) -> dict[str, Any]:
    """What a capture that got no frame reports about focus emulation and the frame pump.

    A focus-emulated KAIT-group tab is already drawn as far as KAIT can make it: selecting it
    changes nothing and KAIT never raises, restores or focuses a window. So its recovery is
    another capture, and the owner showing the KAIT window if captures keep failing.
    """
    details: dict[str, Any] = {}
    if outcome is not None and outcome.scope is not None:
        details["focus_emulation"] = outcome.report()
    if pump is not None:
        details["frame_pump"] = pump.report()
    if is_emulated_kait_group_tab(outcome):
        details["recovery"] = {
            "next_action": "retry",
            "safe_retry": True,
            "requires_owner_attention": False,
            "hint": (
                "This tab of the KAIT group has focus emulation, yet the browser delivered no frame "
                "inside the capture budget; the KAIT window is probably minimized. Capture again. If "
                "captures keep failing, ask the owner to show the KAIT window: KAIT never raises, "
                "restores or focuses it. Snapshot, extract and evaluate keep working meanwhile."
            ),
        }
    return details


def _cdp_error_detail(exc: BaseException) -> str | None:
    """The CDP error message (relay or extension refusal) without the exception's repr."""
    payload = exc.args[0] if exc.args else None
    message = payload.get("message") if isinstance(payload, dict) else payload
    if not isinstance(message, str) or not message.strip():
        return None
    text = " ".join(message.split())
    return text[:_MAX_DETAIL_CHARS]


def _registry(session: Any) -> set[str]:
    enabled = getattr(session, _REGISTRY_ATTRIBUTE, None)
    if not isinstance(enabled, set):
        enabled = set()
        setattr(session, _REGISTRY_ATTRIBUTE, enabled)
    return enabled


async def enable_focus_emulation_once(session: Any, cdp_session: Any, *, scope: str | None = None) -> FocusEmulationOutcome:
    """Send ``Emulation.setFocusEmulationEnabled`` once per page CDP session, whatever its scope.

    Callers decide eligibility (``ensure_focus_emulation``). The command is bounded because a
    tab with an open JavaScript dialog never answers it. When it turns emulation on for a
    KAIT-group tab, the page then draws once (:func:`_await_first_frame`) before this returns.
    """
    session_id = getattr(cdp_session, "session_id", None)
    enabled = _registry(session)
    if session_id in enabled:
        return FocusEmulationOutcome(scope=scope, enabled=True)
    try:
        await asyncio.wait_for(
            cdp_session.cdp_client.send.Emulation.setFocusEmulationEnabled(
                params={"enabled": True}, session_id=session_id,
            ),
            timeout=FOCUS_EMULATION_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        return FocusEmulationOutcome(
            scope=scope, enabled=False,
            reason=f"focus_emulation_unavailable:{type(exc).__name__}", detail=_cdp_error_detail(exc),
        )
    if isinstance(session_id, str):
        enabled.add(session_id)
    # Measured for KAIT-group tabs only (FIRST_FRAME_TIMEOUT_SECONDS); a KAIT-owned browser keeps
    # its measured behaviour.
    first_frame = await _await_first_frame(cdp_session) if scope == FOCUS_SCOPE_KAIT_GROUP_TAB else None
    return FocusEmulationOutcome(scope=scope, enabled=True, first_frame=first_frame)


async def _await_first_frame(cdp_session: Any) -> str:
    """Two animation frames on the page, bounded: the tab has drawn since emulation turned on.

    A tab of a covered KAIT window may have drawn nothing yet; pointer input the browser routes
    before the page's next frame can reach the wrong frame (a cross-site iframe's button missed).
    """
    try:
        await asyncio.wait_for(
            cdp_session.cdp_client.send.Runtime.evaluate(
                params={"expression": FIRST_FRAME_EXPRESSION, "awaitPromise": True, "returnByValue": True},
                session_id=getattr(cdp_session, "session_id", None),
            ),
            timeout=FIRST_FRAME_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        return f"not_drawn:{type(exc).__name__}"
    return FIRST_FRAME_DRAWN


async def ensure_focus_emulation(session: Any, cdp_session: Any) -> FocusEmulationOutcome:
    """Turn focus emulation on for this page session when its scope allows it; never otherwise."""
    scope = focus_emulation_scope(session, getattr(cdp_session, "target_id", None))
    if scope not in EMULATED_FOCUS_SCOPES:
        return FocusEmulationOutcome(
            scope=scope, enabled=False,
            reason=FOCUS_EMULATION_NOT_ALLOWED if scope == FOCUS_SCOPE_OUTSIDE_KAIT_GROUP else None,
        )
    return await enable_focus_emulation_once(session, cdp_session, scope=scope)


__all__ = [
    "EMULATED_FOCUS_SCOPES",
    "FIRST_FRAME_DRAWN",
    "FIRST_FRAME_EXPRESSION",
    "FIRST_FRAME_TIMEOUT_SECONDS",
    "FOCUS_EMULATED_CAPTURE_ATTEMPTS",
    "FOCUS_EMULATION_NOT_ALLOWED",
    "FOCUS_EMULATION_TIMEOUT_SECONDS",
    "FOCUS_SCOPE_KAIT_GROUP_TAB",
    "FOCUS_SCOPE_KAIT_OWNED_BROWSER",
    "FOCUS_SCOPE_OUTSIDE_KAIT_GROUP",
    "FRAME_PUMP_COMMAND_TIMEOUT_SECONDS",
    "FRAME_PUMP_SCREENCAST_PARAMS",
    "FocusEmulationOutcome",
    "ScreencastFramePump",
    "enable_focus_emulation_once",
    "ensure_focus_emulation",
    "focus_emulation_scope",
    "frame_pump_for",
    "frame_timeout_details",
    "is_emulated_kait_group_tab",
    "is_outside_kait_window",
    "kait_group_id_of",
    "outside_kait_window_recovery",
    "owns_ephemeral_browser",
    "unconfirmed_draw_recovery",
]
