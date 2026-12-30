"""Contract C3: when file chooser interception is on, and what the answer says about it.

Split out of ``browser_use_file_chooser`` so the arming policy has one owner. The module
next door owns the chooser records and the three upload routes; this one owns:

* **arming and release** - ``Page.enable`` then ``Page.setInterceptFileChooserDialog`` on
  each CDP session, and the release that turns interception back off. On an action-scoped
  connection (an attached Chrome, the owner's own Chrome) releasing is not housekeeping: a
  session this call armed and never released goes on intercepting **the owner's own** file
  choosers, so their "Open" dialog simply stops appearing. Both guarded lanes therefore
  take the arming once and release it in a single ``finally`` that covers every exit -
  including the refusals that never touch the page - the way the Desktop lane holds and
  releases its lease (``kait_desktop/src/browser/fileChooserGuard.ts``).
* **the state** - ``armed`` answers for the CDP session this action's input is dispatched
  on, never "some session somewhere armed".
* **the refusal** - while the guard is off, a click whose target opens a file chooser is
  not sent at all, and the caller is handed the file input to fill instead.

Nothing here knows about chooser records, result annotations or the upload routes.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from kait_os_main.contracts.browser import (
    BrowserActionKind,
    BrowserActionRequest,
    BrowserActionResult,
)
from kait_os_main.services.browser.runtime_adapters.browser_use_upload_common import (
    FileChooserRuntimePorts,
    resolved_target_payload,
    send_cdp,
    text_of,
    upload_control_of,
)

if TYPE_CHECKING:  # the journal's owner imports this module, so only the name crosses
    from kait_os_main.services.browser.runtime_adapters.browser_use_file_chooser import FileChooserJournal

logger = logging.getLogger(__name__)

#: Actions that may make a page open a file chooser. ``upload`` owns its own arming.
GUARDED_ACTION_KINDS = frozenset({
    BrowserActionKind.CLICK,
    BrowserActionKind.DOUBLE_CLICK,
    BrowserActionKind.KEY,
    BrowserActionKind.PRESS,
    BrowserActionKind.KEY_DOWN,
    BrowserActionKind.KEY_UP,
    BrowserActionKind.TYPE,
    BrowserActionKind.MOUSE_DOWN,
    BrowserActionKind.MOUSE_UP,
    BrowserActionKind.DRAG_AND_DROP,
    BrowserActionKind.FILL,
    BrowserActionKind.CHECK,
    BrowserActionKind.UNCHECK,
})

#: Contract C3: the guard says what it was doing, in these words, on every guarded
#: action - including the ones where nothing opened. Desktop's ``aiControlService.ts``
#: repeats the same field and the same four reasons; a parity test reads both sources,
#: because "the guard was off" is only useful to the model if every lane spells it alike.
FILE_CHOOSER_GUARD_KEY = "file_chooser_guard"
GUARD_STATE_ARMED = "armed"
GUARD_STATE_UNAVAILABLE = "unavailable"
GUARD_SCOPE_ALWAYS_ON = "always_on"
GUARD_SCOPE_ACTION_SCOPED = "action_scoped"
GUARD_REASON_ON = "interception_on"
GUARD_REASON_UNSUPPORTED = "interception_unsupported"
GUARD_REASON_CDP_UNAVAILABLE = "cdp_unavailable"
GUARD_REASON_ARM_FAILED = "arm_failed"

#: Only activation opens a chooser, so only an activating click is refused when the
#: guard is off. A keystroke or a drag on an unrelated element keeps working.
CHOOSER_TARGET_ACTION_KINDS = frozenset({BrowserActionKind.CLICK, BrowserActionKind.DOUBLE_CLICK})

GUARD_REFUSAL_ERROR_CODE = "browser_upload_chooser_unavailable"
GUARD_REFUSAL_MESSAGE = (
    "File chooser interception could not be armed and this target opens a file chooser, so nothing "
    "was clicked; a system Open dialog would have opened on the owner's screen instead"
)


# ----------------------------------------------------------------------- CDP io


async def arm_sessions(ports: FileChooserRuntimePorts, cdp: object, session_ids: Sequence[str | None]) -> dict[str, object]:
    """Enable Page then interception on each session; report exactly what was armed."""
    journal = ports.journal
    armed: list[str] = []
    failed: list[str] = []
    for session_id in session_ids:
        if session_id is None:
            continue
        try:
            await send_cdp(cdp, "Page", "enable", {}, session_id)
            await send_cdp(cdp, "Page", "setInterceptFileChooserDialog", {"enabled": True}, session_id)
        except Exception:
            failed.append(session_id)
            # A session that cannot be armed is usually one a reconnect left behind.
            if journal is not None:
                journal.forget(session_id)
            logger.debug("Could not arm file chooser interception on session %s", session_id, exc_info=True)
            continue
        armed.append(session_id)
        if journal is not None:
            journal.note_armed(session_id)
    if journal is not None:
        journal.mark_arm_requested(bool(armed))
    return {"armed": armed, "failed": failed}


async def disarm_sessions(ports: FileChooserRuntimePorts, cdp: object, session_ids: Sequence[str]) -> None:
    journal = ports.journal
    for session_id in session_ids:
        try:
            await send_cdp(cdp, "Page", "setInterceptFileChooserDialog", {"enabled": False}, session_id)
        except Exception:
            logger.debug("Could not release file chooser interception on session %s", session_id, exc_info=True)
        if journal is not None:
            journal.forget(session_id)
    if journal is not None:
        journal.mark_arm_requested(False)


# ------------------------------------------------------------------ guard state


def guard_state(
    *,
    armed: bool,
    reason: str,
    scoped: bool,
    armed_sessions: Sequence[str] = (),
    failed_sessions: Sequence[str] = (),
) -> dict[str, object]:
    """The C3 guard block: what interception was doing while this action ran.

    ``armed`` is about **the session this action's input goes to**, never "some session
    somewhere armed". A session a reconnect left behind can arm while the focused page
    session refuses; calling that ``armed`` tells the model the click was covered when a
    native "Open" dialog on the owner's screen is exactly what it would get.

    ``armed_sessions``/``failed_sessions`` ride along only when a session failed to arm:
    with nothing to explain, the answer stays the three fields both runtimes promise.
    """
    state: dict[str, object] = {
        "state": GUARD_STATE_ARMED if armed else GUARD_STATE_UNAVAILABLE,
        "reason": reason,
        "scope": GUARD_SCOPE_ACTION_SCOPED if scoped else GUARD_SCOPE_ALWAYS_ON,
    }
    if failed_sessions:
        state["armed_sessions"] = list(armed_sessions)
        state["failed_sessions"] = list(failed_sessions)
    return state


@dataclass(frozen=True, slots=True)
class ArmingOutcome:
    """What arming reached, and the lease whoever armed has to release afterwards.

    ``input_session`` is the CDP session this action's input is dispatched on (the focused
    page session). Everything else in ``armed`` is defence in depth - useful, never the
    reason to claim the input was guarded.

    Invariant: ``armed`` is non-empty only together with the ``cdp`` it was armed through,
    so ``release_arming`` can always turn back off what this call turned on - even when a
    later attempt lost CDP entirely.
    """

    cdp: object | None = None
    armed: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    input_session: str | None = None
    reason: str = GUARD_REASON_ARM_FAILED

    @property
    def input_armed(self) -> bool:
        return self.input_session is not None and self.input_session in self.armed

    def report(self, *, scoped: bool) -> dict[str, object]:
        """The C3 guard block for this outcome: the one place the state is read off it."""
        return guard_state(
            armed=self.input_armed, reason=self.reason, scoped=scoped,
            armed_sessions=self.armed, failed_sessions=self.failed,
        )


def _session_ids(value: object) -> tuple[str, ...]:
    return tuple(item for item in value if isinstance(item, str)) if isinstance(value, (list, tuple)) else ()


def arming_outcome_of(
    sent: Mapping[str, object],
    *,
    cdp: object,
    input_session: str | None,
    already_armed: Sequence[str] = (),
) -> ArmingOutcome:
    """Read one ``arm_sessions`` reply, so both guarded lanes answer from the same rule.

    A session counts as failed only while nothing armed it: an earlier attempt that
    reached it is the better fact. The input's own session is named among the failures
    even if the reply never mentioned it - "unavailable" has to say what stayed uncovered.
    """
    armed = tuple(dict.fromkeys((*already_armed, *_session_ids(sent.get("armed")))))
    failed = tuple(name for name in _session_ids(sent.get("failed")) if name not in armed)
    if input_session is not None and input_session not in armed and input_session not in failed:
        failed = (*failed, input_session)
    on_input = input_session is not None and input_session in armed
    return ArmingOutcome(
        cdp=cdp,
        armed=tuple(sorted(armed)),
        failed=failed,
        input_session=input_session,
        reason=GUARD_REASON_ON if on_input else GUARD_REASON_ARM_FAILED,
    )


async def arm_with_retry(ports: FileChooserRuntimePorts, journal: FileChooserJournal) -> ArmingOutcome:
    """Arm every candidate session, and once more when the input's own session is not among them.

    The second attempt re-reads the focused session on purpose: the usual reason the first
    one missed it is a session a reconnect replaced between two actions. A stale session
    that armed neither ends the retry nor counts as "the guard is on".
    """
    outcome = ArmingOutcome()
    for attempt in (1, 2):
        try:
            cdp = await ports.focused_session()
            input_session = text_of(getattr(cdp, "session_id", None))
            sent = await arm_sessions(ports, cdp, journal.candidate_sessions(input_session))
        except Exception:
            logger.debug("File chooser guard could not reach CDP on attempt %d", attempt, exc_info=True)
            # Whatever the first attempt armed stays in the outcome with the transport it
            # was armed through: losing CDP now must not turn a lease into a leak.
            outcome = replace(outcome, reason=GUARD_REASON_CDP_UNAVAILABLE)
            continue
        outcome = arming_outcome_of(sent, cdp=cdp, input_session=input_session, already_armed=outcome.armed)
        if outcome.input_armed:
            break
    return outcome


async def release_arming(ports: FileChooserRuntimePorts, outcome: ArmingOutcome) -> None:
    """Turn interception back off for everything this call armed, on an action-scoped lane.

    The single exit both guarded lanes release through, so a new refusal cannot be written
    that forgets one. ``scoped`` is an attached Chrome or the owner's own Chrome, where a
    session left armed keeps intercepting the owner's own file choosers; a KAIT-launched
    browser is armed for its whole life on purpose and has nothing to release.
    """
    if not ports.scoped or outcome.cdp is None or not outcome.armed:
        return
    await disarm_sessions(ports, outcome.cdp, outcome.armed)


# --------------------------------------------------------------------- refusal


def _upload_probe_request(request: BrowserActionRequest) -> BrowserActionRequest:
    """The same element, asked for with ``upload``'s resolution rules and nothing else.

    ``upload_target`` is what makes the resolver report ``upload_control``; re-asking
    for it here keeps one owner for "does activating this open a chooser?" instead of
    a second copy of the label/descendant walk living in the guard.
    """
    return BrowserActionRequest(
        kind=BrowserActionKind.UPLOAD,
        target=request.target,
        ref_hint=request.ref_hint,
        target_generation=request.target_generation,
        basis_frame_id=request.basis_frame_id,
    )


async def chooser_click_control(
    ports: FileChooserRuntimePorts,
    kind: BrowserActionKind,
    request: BrowserActionRequest | None,
) -> dict[str, object] | None:
    """The file input this click would open a chooser for, or None when it opens none.

    None also covers "we could not tell": a coordinate click, an unresolvable target,
    a frame we cannot reach. An ordinary click must not start failing because the
    guard could not answer a question about it.
    """
    if kind not in CHOOSER_TARGET_ACTION_KINDS or request is None:
        return None
    try:
        probe = _upload_probe_request(request)
    except (ValueError, TypeError):
        return None
    try:
        target = await ports.resolve_target(probe)
    except Exception:
        logger.debug("File chooser guard could not resolve the click target", exc_info=True)
        return None
    if not isinstance(target, Mapping):
        return None
    control = upload_control_of(target)
    if control is None:
        return None
    detail: dict[str, object] = {"upload_control": control}
    try:
        detail["resolved_target"] = resolved_target_payload(probe, target)
    except Exception:
        logger.debug("File chooser guard could not describe the refused click target", exc_info=True)
    return detail


def guard_refusal(
    request: BrowserActionRequest, guard: Mapping[str, object], detail: Mapping[str, object],
) -> BrowserActionResult:
    """Refuse before the input, and hand back the input the caller should fill instead."""
    control = detail.get("upload_control")
    token = text_of(control.get("element_token")) if isinstance(control, Mapping) else None
    hint = (
        f"Nothing was clicked. Fill the input directly with upload target={{'element_token': '{token}'}} "
        "and sources, or retry once this tab's CDP connection is live."
        if token is not None else
        "Nothing was clicked. Retry once this tab's CDP connection is live."
    )
    return BrowserActionResult(
        kind=request.kind,
        success=False,
        payload={
            "error_code": GUARD_REFUSAL_ERROR_CODE,
            "side_effect_started": False,
            FILE_CHOOSER_GUARD_KEY: dict(guard),
            **dict(detail),
            "recovery": {"safe_retry": True, "hint": hint},
        },
        error=GUARD_REFUSAL_MESSAGE,
    )
