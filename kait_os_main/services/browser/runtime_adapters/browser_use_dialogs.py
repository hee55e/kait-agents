"""KAIT's controller for JavaScript dialogs in a Browser-Use session.

Browser-Use's PopupsWatchdog used to answer every dialog the moment it opened
(alert/confirm/beforeunload accepted, prompt dismissed).  KAIT now *holds* them
instead, which is what Playwright, Puppeteer and Chrome DevTools MCP do: the
page stays paused until ``dialog_accept``/``dialog_dismiss`` answers it, so the
AI - not the runtime - chooses, and a prompt can receive text.

A held dialog blocks the whole renderer of its tab, and of every tab that tab
opened with ``window.open`` (measured 2026-09-23: a popup's ``Runtime.evaluate``
stalled while its opener held a confirm).  So this module owns three things:

* the record of every dialog Chrome reported, per tab, merged across the several
  CDP sessions Browser-Use keeps on one tab;
* the opener chain and the iframe-to-page map used to decide *which* tabs a held
  dialog blocks;
* ``run_page_work_until_dialog``, the single gate every page-thread entry runs
  through, which refuses before sending anything when a dialog is already open
  and races the work against a dialog opening in the middle of it.

Dialogs that opened before this CDP connection existed - or before a Browser-Use
websocket reconnect - can be neither seen nor answered by the new client
(measured: ``Page.enable`` never answered and ``handleJavaScriptDialog`` replied
"No dialog is showing").  Those are marked orphaned and reported as
``browser_dialog_unreachable`` with ``tab_close`` as the recovery.  A record retires
the moment its tab goes away - ``Target.targetDestroyed``, or KAIT's own verified
``tab_close`` - because a dialog on a tab that no longer exists holds nothing.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import weakref
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

# The result shapes have their own owner module; re-exported here so every call site
# keeps reading them from this one (browser_use_dialogs.dialog_open_payload, ...).
from kait_os_main.services.browser.runtime_adapters.browser_use_dialog_payloads import (
    DialogHeldError,
    PageWorkOutcome,
    dialog_open_payload,
    dialog_opened_payload,
    dialog_unreachable_payload,
    merged_payload,
    page_unresponsive_payload,
    payload_from_held,
)

# quality-gate: allow-any because=this module is the adapter boundary to Browser-Use's
# untyped CDP client, event registry and browser-session objects; `Any` appears only on
# those foreign runtime handles, while every KAIT-owned value here is precisely typed.

logger = logging.getLogger(__name__)

_OPENING = "Page.javascriptDialogOpening"
_CLOSED = "Page.javascriptDialogClosed"
_DOWNLOAD_WILL_BEGIN = "Browser.downloadWillBegin"
_ATTACHED_TO_TARGET = "Target.attachedToTarget"
_TARGET_INFO_CHANGED = "Target.targetInfoChanged"
_TARGET_DESTROYED = "Target.targetDestroyed"
_OBSERVED_EVENTS = frozenset({
    _OPENING, _CLOSED, _DOWNLOAD_WILL_BEGIN, _ATTACHED_TO_TARGET, _TARGET_INFO_CHANGED, _TARGET_DESTROYED,
})

_JOURNAL_LIMIT = 64
_MESSAGE_LIMIT = 500
_OPENER_LIMIT = 256

#: Set on a Browser-Use ``BrowserSession`` that KAIT holds dialogs for.  The
#: versioned source patch reads it to keep PopupsWatchdog from auto-answering.
BROWSER_USE_HOLDS_JS_DIALOGS_ATTRIBUTE = "_kait_holds_js_dialogs"

#: How long a ``Page.handleJavaScriptDialog`` answer may take before it is a failure.
DIALOG_ANSWER_TIMEOUT_SECONDS = 3.0
#: How long an interrupted action's cancelled task is collected for after an answer.
INTERRUPTED_ACTION_DRAIN_SECONDS = 2.0

STATUS_OPEN = "open"
STATUS_ACCEPTED = "accepted"
STATUS_DISMISSED = "dismissed"
STATUS_ORPHANED = "orphaned"
#: The tab was destroyed while this dialog was up: nobody answered it, and it holds nothing.
STATUS_TAB_CLOSED = "tab_closed"

ANSWERED_BY_KAIT = "kait"
ANSWERED_BY_KAIT_ARMED = "kait_armed"
ANSWERED_BY_OUTSIDE_KAIT = "outside_kait"


@dataclass(frozen=True, slots=True)
class BrowserUseDialogRecord:
    """One JavaScript dialog Chrome reported, and what actually happened to it."""

    seq: int
    type: str | None
    message: str
    session_id: str | None = None
    url: str | None = None
    # The tab that showed it, resolved when the event arrived (sessions can go away later).
    target_id: str | None = None
    default_prompt: str | None = None
    has_browser_handler: bool = False
    status: str = STATUS_OPEN
    answered_by: str | None = None
    # CDP cannot say who opened a dialog; this is the observable fact KAIT judges by.
    opened_during_kait_action: bool = False
    user_input: str | None = None

    @property
    def accepted(self) -> bool | None:
        """What the page got: True for OK, False for Cancel, None while unanswered."""
        if self.status == STATUS_ACCEPTED:
            return True
        if self.status == STATUS_DISMISSED:
            return False
        return None

    @property
    def is_open(self) -> bool:
        return self.status == STATUS_OPEN

    @property
    def is_orphaned(self) -> bool:
        return self.status == STATUS_ORPHANED

    def dialog_payload(self) -> dict[str, object]:
        """The shared ``dialog`` block every runtime reports (contract C4)."""
        payload: dict[str, object] = {"type": self.type, "message": self.message}
        if self.default_prompt is not None:
            payload["default_prompt"] = self.default_prompt
        if self.url:
            payload["url"] = self.url
        if self.target_id:
            payload["target_id"] = self.target_id
        return payload

    def to_payload(self) -> dict[str, object]:
        payload = self.dialog_payload()
        payload.update(
            status=self.status,
            accepted=self.accepted,
            opened_during_kait_action=self.opened_during_kait_action,
        )
        if self.answered_by is not None:
            payload["answered_by"] = self.answered_by
        if self.user_input is not None:
            payload["user_input"] = self.user_input
        return payload


@dataclass(frozen=True, slots=True)
class DialogArm:
    """A one-shot pre-armed answer: it covers the next page action only."""

    accept: bool
    prompt_text: str | None
    armed_at_seq: int
    armed_at: str

    def to_payload(self) -> dict[str, object]:
        """Contract C4, identical on visible: action, prompt_text, applies_to, armed_at."""
        return {
            "armed": True,
            "applies_to": "next_page_action",
            "action": "accept" if self.accept else "dismiss",
            "accept": self.accept,
            "prompt_text": self.prompt_text,
            "armed_at": self.armed_at,
        }


class BrowserUseDialogController:
    """Per-browser-session record of dialogs, opener chains and pending waiters."""

    def __init__(
        self,
        target_of: Callable[[str | None], str | None] | None = None,
        *,
        generation_of: Callable[[str | None], int | None] | None = None,
    ) -> None:
        self._records: deque[BrowserUseDialogRecord] = deque(maxlen=_JOURNAL_LIMIT)
        self._seq = 0
        self._open_by_session: dict[str | None, int] = {}
        self._target_of = target_of or (lambda _session_id: None)
        self._generation_of = generation_of or (lambda _target_id: None)
        self._waiters: dict[str | None, list[asyncio.Future[int]]] = {}
        self._active_actions: dict[str | None, int] = {}
        self._arm: DialogArm | None = None
        self._arm_consumed_seqs: list[int] = []
        self._openers: dict[str, str] = {}
        self._frame_owner: dict[str, str] = {}
        self._download_seq = 0
        self._connection_generation = 0
        self._answer_window_seq = 0
        self._last_page_work_generation: dict[str, int] = {}
        self._interrupted: dict[str, tuple[str, asyncio.Task[object]]] = {}
        self._answer_dispatch: Callable[[str | None, dict[str, object]], None] | None = None
        self._subscriptions: list[tuple[frozenset[str], Callable[[str, object, str | None], None]]] = []
        self._subscribed_methods: frozenset[str] = frozenset()

    # ------------------------------------------------------------------ reads

    @property
    def last_seq(self) -> int:
        return self._seq

    @property
    def connection_generation(self) -> int:
        return self._connection_generation

    @property
    def answer_window_seq(self) -> int:
        """Where "answered outside KAIT" starts counting: KAIT's own last page action.

        A session's whole journal is the wrong window.  Dialogs the Owner answers in the
        browser are normal (decision D4), so counting them forever would make arming an
        answer impossible for the rest of the session.
        """
        return self._answer_window_seq

    def since(self, seq: int) -> list[BrowserUseDialogRecord]:
        return [record for record in self._records if record.seq > seq]

    def open_dialogs(self) -> list[BrowserUseDialogRecord]:
        return [record for record in self._records if record.is_open]

    def answerable_dialogs(self) -> list[BrowserUseDialogRecord]:
        """Open dialogs this CDP connection can still answer (not orphaned)."""
        return [record for record in self._records if record.is_open and record.session_id is not None]

    def unreachable_dialogs(self, target_id: str | None = None) -> list[BrowserUseDialogRecord]:
        """Orphaned dialogs; with a target, only the ones that can be holding *that* tab.

        An orphan on another tab explains nothing about this one, so naming it as the
        reason for this tab's trouble would state a cause nobody observed.
        """
        orphans = [record for record in self._records if record.is_orphaned]
        if target_id is None or not orphans:
            return orphans
        chain = set(self.blocking_chain(target_id))
        if not chain:
            # The tab could not be resolved, so every held dialog is a possible blocker.
            return orphans
        return [record for record in orphans if record.target_id is None or record.target_id in chain]

    def answered_outside_since(self, seq: int) -> list[BrowserUseDialogRecord]:
        return [record for record in self.since(seq) if record.answered_by == ANSWERED_BY_OUTSIDE_KAIT]

    def kait_action_answers_taken_outside(self) -> list[BrowserUseDialogRecord]:
        """Dialogs a KAIT action opened, since its last page work, that someone else answered.

        These are the only outside answers worth refusing an answer request over: the page
        continued with an answer the AI did not choose while the AI was acting.  A dialog
        the Owner opened and answered themselves in their own Chrome is normal (decision
        D4) and says nothing about the answer the AI is asking to arm.
        """
        return [
            record
            for record in self.answered_outside_since(self._answer_window_seq)
            if record.opened_during_kait_action
        ]

    def consume_answered_outside(self, record: BrowserUseDialogRecord) -> None:
        """Report one outside answer once: a told fact must not block the next answer."""
        self._answer_window_seq = max(self._answer_window_seq, record.seq)

    def resolve_page_target(self, target_id: str | None) -> str | None:
        """Map an OOPIF target to the page it is attached under."""
        if target_id is None:
            return None
        seen: set[str] = set()
        current = target_id
        while current in self._frame_owner and current not in seen:
            seen.add(current)
            current = self._frame_owner[current]
        return current

    def blocking_chain(self, target_id: str | None) -> list[str]:
        """The target plus every tab that opened it: one held dialog stalls them all."""
        page_target = self.resolve_page_target(target_id)
        if page_target is None:
            return []
        chain = [page_target]
        seen = {page_target}
        current = page_target
        while current in self._openers and self._openers[current] not in seen:
            current = self._openers[current]
            seen.add(current)
            chain.append(current)
        return chain

    def blocking_dialog(self, target_id: str | None) -> BrowserUseDialogRecord | None:
        """The dialog that stops page work on this tab: its own, or an opener's."""
        chain = self.blocking_chain(target_id)
        candidates = [record for record in self._records if record.is_open or record.is_orphaned]
        if not candidates:
            return None
        if not chain:
            # Without a resolved target every held dialog is a possible blocker.
            return candidates[0] if candidates else None
        for wanted in chain:
            for record in candidates:
                if record.target_id == wanted:
                    return record
        # A dialog whose tab Chrome never mapped could belong to this tab.
        return next((record for record in candidates if record.target_id is None), None)

    def pending_payload(self) -> dict[str, object]:
        """``observed.dialogs`` in the shape the visible runtime already publishes."""
        pending = [record.dialog_payload() for record in self._records if record.is_open]
        unreachable = [record.dialog_payload() for record in self._records if record.is_orphaned]
        payload: dict[str, object] = {"pending": pending}
        if unreachable:
            payload["unreachable"] = unreachable
        return payload

    def target_generation_for(self, target_id: str | None) -> int | None:
        try:
            return self._generation_of(target_id)
        except Exception:
            logger.debug("Dialog controller could not read a target generation", exc_info=True)
            return None

    # ----------------------------------------------------------------- writes

    def mark_connection_restart(self) -> None:
        """A new CDP client cannot see or answer dialogs the old one left open."""
        self._connection_generation += 1
        for index, record in enumerate(self._records):
            if record.is_open:
                self._records[index] = replace(record, status=STATUS_ORPHANED, session_id=None)
        self._open_by_session.clear()
        # Whatever happened on the old connection is history the new one cannot act on.
        self._answer_window_seq = self._seq
        for waiters in self._waiters.values():
            for waiter in waiters:
                if not waiter.done():
                    waiter.cancel()
        self._waiters.clear()

    def note_tab_close_started(self, target_id: str | None) -> frozenset[int]:
        """The dialogs this tab is holding right now, named before a close is sent.

        Chrome reports ``Page.javascriptDialogClosed`` when the renderer dies with the
        dialog still up, and that event rewrites the record that is already there.  Naming
        the held dialogs first is what lets the close say "this tab died" instead of
        letting the record claim somebody answered it.
        """
        if target_id is None:
            return frozenset()
        return frozenset(
            record.seq
            for record in self._records
            if record.target_id == target_id and (record.is_open or record.is_orphaned)
        )

    def forget_target(self, target_id: str | None, *, held_at_close: frozenset[int] = frozenset()) -> list[int]:
        """A tab that no longer exists takes its dialogs with it.

        Chrome reports ``Target.targetDestroyed`` for every page it discovers, including
        one whose renderer was paused by a dialog (measured 2026-09-23 with Browser-Use's
        own ``setDiscoverTargets`` filter: ``closeTarget`` in 16ms, then
        ``javascriptDialogClosed``, ``detachedFromTarget`` and ``targetDestroyed``).
        Without retiring on it an orphaned record outlived its tab and kept refusing every
        later answer with ``browser_dialog_unreachable`` naming a tab that was already gone.

        ``held_at_close`` (from :meth:`note_tab_close_started`) also retires dialogs this
        tab was holding when KAIT's own ``tab_close`` was sent: the close event that
        followed is the tab dying, not somebody answering the question.
        """
        if target_id is None:
            return []
        retired: list[int] = []
        for index, record in enumerate(self._records):
            if record.target_id != target_id:
                continue
            if not (record.is_open or record.is_orphaned or record.seq in held_at_close):
                continue
            self._records[index] = replace(
                record, status=STATUS_TAB_CLOSED, session_id=None, answered_by=None, user_input=None,
            )
            retired.append(record.seq)
        if retired:
            gone = set(retired)
            for session_id in [key for key, seq in self._open_by_session.items() if seq in gone]:
                self._open_by_session.pop(session_id, None)
        self._openers.pop(target_id, None)
        self._frame_owner.pop(target_id, None)
        self._last_page_work_generation.pop(target_id, None)
        return retired

    def begin_action(self, target_id: str | None) -> None:
        key = self.resolve_page_target(target_id) or target_id
        self._active_actions[key] = self._active_actions.get(key, 0) + 1

    def end_action(self, target_id: str | None) -> None:
        key = self.resolve_page_target(target_id) or target_id
        remaining = self._active_actions.get(key, 0) - 1
        if remaining > 0:
            self._active_actions[key] = remaining
        else:
            self._active_actions.pop(key, None)

    def action_in_progress(self, target_id: str | None) -> bool:
        key = self.resolve_page_target(target_id) or target_id
        return bool(self._active_actions.get(key)) or bool(self._active_actions.get(None))

    def arm(self, *, accept: bool, prompt_text: str | None) -> DialogArm:
        self._arm = DialogArm(
            accept=accept, prompt_text=prompt_text, armed_at_seq=self._seq,
            armed_at=datetime.now(UTC).isoformat(),
        )
        self._arm_consumed_seqs = []
        return self._arm

    def take_unused_arm(self) -> DialogArm | None:
        arm, self._arm = self._arm, None
        return arm

    def take_arm_consumption(self) -> list[BrowserUseDialogRecord]:
        seqs, self._arm_consumed_seqs = self._arm_consumed_seqs, []
        return [record for record in self._records if record.seq in set(seqs)]

    def mark_page_work_started(self) -> None:
        """Open a fresh "answered outside KAIT" window for the action about to run."""
        self._answer_window_seq = self._seq

    def note_page_work_completed(self, target_id: str | None) -> None:
        page_target = self.resolve_page_target(target_id)
        if page_target is not None:
            self._last_page_work_generation[page_target] = self._connection_generation

    def page_work_predates_this_connection(self, target_id: str | None) -> bool:
        """True when a reconnect happened and nothing has answered on this tab since.

        On the first connection this is always False: a slow page is a slow page, and
        turning every ordinary timeout into "a dialog may be holding it" would be a guess.
        """
        if self._connection_generation == 0:
            return False
        page_target = self.resolve_page_target(target_id)
        if page_target is None:
            return True
        return self._last_page_work_generation.get(page_target, -1) < self._connection_generation

    def remember_interrupted(self, target_id: str | None, kind: str, task: asyncio.Task[object]) -> None:
        key = self.resolve_page_target(target_id) or "*"
        self._interrupted[key] = (kind, task)

    async def collect_interrupted(self, target_id: str | None) -> dict[str, object] | None:
        """Await the cancelled action briefly so its tail input cannot run later."""
        key = self.resolve_page_target(target_id) or "*"
        entry = self._interrupted.pop(key, None)
        if entry is None:
            return None
        kind, task = entry
        cancelled = True
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=INTERRUPTED_ACTION_DRAIN_SECONDS)
            cancelled = False
        except asyncio.CancelledError:
            cancelled = True
        except TimeoutError:
            logger.debug("Interrupted browser action %s did not finish unwinding in time", kind)
            return {"kind": kind, "cancelled": True, "collected": False}
        except Exception:
            logger.debug("Interrupted browser action %s ended with an error", kind, exc_info=True)
            cancelled = False
        return {"kind": kind, "cancelled": cancelled, "collected": True}

    def wait_opened(self, target_id: str | None) -> asyncio.Future[int]:
        key = self.resolve_page_target(target_id) or target_id
        waiter: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        self._waiters.setdefault(key, []).append(waiter)
        return waiter

    def cancel_waiter(self, target_id: str | None, waiter: asyncio.Future[int]) -> None:
        key = self.resolve_page_target(target_id) or target_id
        waiters = self._waiters.get(key)
        if waiters is not None and waiter in waiters:
            waiters.remove(waiter)
            if not waiters:
                self._waiters.pop(key, None)
        if not waiter.done():
            waiter.cancel()

    def record_answer(self, seq: int, *, accepted: bool, answered_by: str, user_input: str | None) -> None:
        """Write down that KAIT answered this dialog, keeping its CDP sessions mapped.

        The mapping is what ``Page.javascriptDialogClosed`` resolves the record by.
        Dropping it here made Chrome's own (later) close land in the "closed without an
        observed opening" branch, which filed KAIT's own answer as ``outside_kait``.
        """
        for index, record in enumerate(self._records):
            if record.seq != seq:
                continue
            self._records[index] = replace(
                record,
                status=STATUS_ACCEPTED if accepted else STATUS_DISMISSED,
                answered_by=answered_by,
                user_input=user_input,
            )
            return

    # --------------------------------------------------------------- downloads

    def download_marker(self) -> int:
        return self._download_seq

    def download_began_since(self, marker: int) -> bool:
        """Whether Chrome reported ``Browser.downloadWillBegin`` after the marker."""
        return self._download_seq > marker

    def bind_answer_dispatch(self, dispatch: Callable[[str | None, dict[str, object]], None] | None) -> None:
        """How an armed answer reaches Chrome without blocking the CDP event loop."""
        self._answer_dispatch = dispatch

    def subscribe(
        self,
        methods: Iterable[str],
        subscriber: Callable[[str, object, str | None], None],
    ) -> bool:
        """Route more CDP events through this one tap instead of wrapping handle_event again.

        Two wrappers around ``handle_event`` are two things a Browser-Use upgrade can
        drop independently; one tap with subscribers fails visibly or not at all.
        """
        wanted = frozenset(method for method in methods if isinstance(method, str) and method)
        if not wanted:
            return False
        self._subscriptions.append((wanted, subscriber))
        self._subscribed_methods |= wanted
        return True

    def observes(self, method: str) -> bool:
        """Whether this tap has any reason to look at ``method``."""
        return method in _OBSERVED_EVENTS or method in self._subscribed_methods

    def _notify_subscribers(self, method: str, params: object, session_id: str | None) -> None:
        for wanted, subscriber in self._subscriptions:
            if method not in wanted:
                continue
            try:
                subscriber(method, params, session_id)
            except Exception:  # a subscriber must never break CDP event delivery
                logger.debug("A CDP event subscriber failed on %s", method, exc_info=True)

    # ------------------------------------------------------------ event intake

    def record(self, method: str, params: object, session_id: str | None) -> None:
        """Compatibility entry: record one CDP event without the hold decision."""
        self.handle_cdp_event(method, params, session_id)

    def handle_cdp_event(self, method: str, params: object, session_id: str | None) -> bool:
        """Record a CDP event; return True when the watchdog must not also see it."""
        self._notify_subscribers(method, params, session_id)
        values = params if isinstance(params, Mapping) else {}
        if method == _ATTACHED_TO_TARGET:
            self._record_attachment(values, session_id)
            return False
        if method == _TARGET_INFO_CHANGED:
            self._record_target_info(values.get("targetInfo"))
            return False
        if method == _TARGET_DESTROYED:
            self.forget_target(_text(values.get("targetId")))
            return False
        if method == _DOWNLOAD_WILL_BEGIN:
            self._download_seq += 1
            return False
        if method == _OPENING:
            self._record_opening(values, session_id)
            return True
        if method == _CLOSED:
            self._record_closed(values, session_id)
            return False
        return False

    def _record_attachment(self, values: Mapping[str, object], outer_session_id: str | None) -> None:
        target_info = values.get("targetInfo")
        self._record_target_info(target_info)
        if not isinstance(target_info, Mapping):
            return
        target_id = _text(target_info.get("targetId"))
        if target_id is None or str(target_info.get("type") or "") not in {"iframe", "webview"}:
            return
        # The session the attachment arrived on belongs to the parent page: that is the
        # only place CDP tells us which page an out-of-process iframe lives under.
        owner = self._resolve_target(outer_session_id)
        if owner and owner != target_id:
            self._remember(self._frame_owner, target_id, owner)

    def _record_target_info(self, target_info: object) -> None:
        if not isinstance(target_info, Mapping):
            return
        target_id = _text(target_info.get("targetId"))
        opener_id = _text(target_info.get("openerId"))
        if target_id and opener_id and opener_id != target_id:
            self._remember(self._openers, target_id, opener_id)

    @staticmethod
    def _remember(store: dict[str, str], key: str, value: str) -> None:
        store[key] = value
        while len(store) > _OPENER_LIMIT:
            store.pop(next(iter(store)))

    def _resolve_target(self, session_id: str | None) -> str | None:
        try:
            return self._target_of(session_id)
        except Exception:
            logger.debug("Dialog controller could not resolve a CDP session's target", exc_info=True)
            return None

    def _record_opening(self, values: Mapping[str, object], session_id: str | None) -> None:
        target_id = self._resolve_target(session_id)
        page_target = self.resolve_page_target(target_id) or target_id
        record = BrowserUseDialogRecord(
            seq=self._seq + 1,
            type=(str(values.get("type") or "alert").strip().lower() or None),
            message=str(values.get("message") or "")[:_MESSAGE_LIMIT],
            session_id=session_id,
            url=_text(values.get("url")),
            target_id=page_target,
            default_prompt=_text(values.get("defaultPrompt")),
            has_browser_handler=bool(values.get("hasBrowserHandler")),
            opened_during_kait_action=self.action_in_progress(page_target),
        )
        # A tab has one dialog at a time, but Chrome reports it on every CDP session
        # attached to that tab (Browser-Use keeps several): one dialog, one record.
        open_seqs = set(self._open_by_session.values())
        for existing in self._records:
            if (
                existing.seq in open_seqs and existing.is_open
                and existing.target_id is not None and existing.target_id == record.target_id
                and (existing.type, existing.message, existing.url) == (record.type, record.message, record.url)
            ):
                self._open_by_session[session_id] = existing.seq
                return
        self._seq = record.seq
        self._open_by_session[session_id] = record.seq
        self._records.append(record)
        if self._answer_armed(record, session_id):
            # Pre-armed: the answer is on its way, so the action that opened it continues.
            return
        self._wake_waiters(record)

    def _answer_armed(self, record: BrowserUseDialogRecord, session_id: str | None) -> bool:
        """Deliver a pre-armed answer without awaiting CDP inside the event hook.

        Measured 2026-09-23: awaiting ``Page.handleJavaScriptDialog`` inline from the
        event handler stalls the CDP dispatch loop for a full second.
        """
        dispatch = self._answer_dispatch
        if dispatch is None or self.pending_arm_for(record) is None:
            return False
        arm = self.consume_arm(record)
        if arm is None:
            return False
        params: dict[str, object] = {"accept": arm.accept}
        if arm.accept and arm.prompt_text is not None:
            params["promptText"] = arm.prompt_text
        try:
            dispatch(session_id, params)
        except Exception:
            logger.debug("Armed JavaScript dialog answer could not be dispatched", exc_info=True)
            return False
        # The record stays open until Chrome's javascriptDialogClosed confirms it; the
        # answer is in flight, never assumed. answered_by already says who sent it.
        return True

    def _record_closed(self, values: Mapping[str, object], session_id: str | None) -> None:
        accepted = bool(values.get("result"))
        user_input = _text(values.get("userInput"))
        seq = self._open_by_session.pop(session_id, None)
        for index, record in enumerate(self._records):
            if record.seq != seq:
                continue
            if record.answered_by is None:
                # Nobody inside KAIT answered it: the owner or the page did.
                self._records[index] = replace(
                    record,
                    status=STATUS_ACCEPTED if accepted else STATUS_DISMISSED,
                    answered_by=ANSWERED_BY_OUTSIDE_KAIT,
                    user_input=user_input,
                )
            elif record.is_open:
                self._records[index] = replace(
                    record,
                    status=STATUS_ACCEPTED if accepted else STATUS_DISMISSED,
                    user_input=user_input or record.user_input,
                )
            return
        if seq is not None:
            return  # a copy of this dialog's close on another session of the tab
        if self._kait_answer_awaits_close(session_id):
            # KAIT answered this tab's dialog and Chrome is confirming it on one more of
            # the tab's CDP sessions. Filing that as a second, outside-answered dialog
            # would say KAIT's own answer came from outside KAIT.
            return
        # Closed without an observed opening (the hook arrived mid-dialog): still an outcome.
        self._seq += 1
        self._records.append(BrowserUseDialogRecord(
            seq=self._seq, type=None, message="", session_id=session_id,
            status=STATUS_ACCEPTED if accepted else STATUS_DISMISSED,
            answered_by=ANSWERED_BY_OUTSIDE_KAIT, user_input=user_input,
            target_id=self._resolve_target(session_id),
        ))

    def _kait_answer_awaits_close(self, session_id: str | None) -> bool:
        """True when the newest dialog recorded for this tab is one KAIT itself answered."""
        target = self.resolve_page_target(self._resolve_target(session_id))
        for record in reversed(self._records):
            if record.target_id != target:
                continue
            return record.answered_by in {ANSWERED_BY_KAIT, ANSWERED_BY_KAIT_ARMED}
        return False

    def _wake_waiters(self, record: BrowserUseDialogRecord) -> None:
        """Wake every action this dialog can be holding, including via an opener chain.

        A dialog Chrome reported on a CDP session KAIT cannot map to a tab wakes them all:
        a waiter left asleep would sit there until the authority timeout with no reason.
        """
        for key in list(self._waiters):
            if (
                record.target_id is not None
                and key is not None
                and record.target_id not in self.blocking_chain(key)
            ):
                continue
            for waiter in self._waiters.pop(key, []):
                if not waiter.done():
                    waiter.set_result(record.seq)

    # ------------------------------------------------------------- armed answer

    def pending_arm_for(self, record: BrowserUseDialogRecord) -> DialogArm | None:
        """An armed answer applies only to a dialog a KAIT action itself opened."""
        if self._arm is None or not record.opened_during_kait_action:
            return None
        return self._arm

    def consume_arm(self, record: BrowserUseDialogRecord) -> DialogArm | None:
        arm = self.pending_arm_for(record)
        if arm is None:
            return None
        self._arm = None
        self._arm_consumed_seqs.append(record.seq)
        for index, existing in enumerate(self._records):
            if existing.seq == record.seq:
                self._records[index] = replace(
                    existing, answered_by=ANSWERED_BY_KAIT_ARMED,
                    user_input=arm.prompt_text if arm.accept else None,
                )
                break
        return arm


def _text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


# --------------------------------------------------------------------- install

_CONTROLLERS: weakref.WeakKeyDictionary[Any, BrowserUseDialogController] = weakref.WeakKeyDictionary()
_HOOKED_REGISTRIES: weakref.WeakKeyDictionary[Any, BrowserUseDialogController] = weakref.WeakKeyDictionary()


def controller_for(browser_session: Any) -> BrowserUseDialogController | None:
    """The controller installed on this session's live CDP connection, if any.

    Looked up by the event registry the hook lives on, so the answer always matches the
    connection that can actually answer a dialog.
    """
    registry = getattr(getattr(browser_session, "_cdp_client_root", None), "_event_registry", None)
    if registry is None:
        return None
    try:
        return _HOOKED_REGISTRIES.get(registry)
    except TypeError:
        return None


def _remembered_controller(browser_session: Any) -> BrowserUseDialogController | None:
    """The controller from before a reconnect, when the session can be weak-referenced."""
    try:
        return _CONTROLLERS.get(browser_session)
    except TypeError:
        return None


def _armed_answer_dispatch(client: Any) -> Callable[[str | None, dict[str, object]], None] | None:
    """Send an armed answer as its own task: never await CDP inside the event hook."""
    sender = getattr(getattr(getattr(client, "send", None), "Page", None), "handleJavaScriptDialog", None)
    if not callable(sender):
        return None

    def dispatch(session_id: str | None, params: dict[str, object]) -> None:
        task = asyncio.get_running_loop().create_task(sender(params=params, session_id=session_id))
        task.add_done_callback(_log_armed_answer)

    return dispatch


def _log_armed_answer(task: asyncio.Task[object]) -> None:
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.debug("Armed JavaScript dialog answer failed with %s", type(error).__name__)


def install_dialog_controller(browser_session: Any) -> BrowserUseDialogController | None:
    """Install (per CDP connection) and return the dialog controller; None if unsupported.

    Called from the versioned Browser-Use patch in front of
    ``SessionManager.start_monitoring``, which runs on connect *and* on every
    websocket reconnect, before ``Page.enable`` and before ``setAutoAttach``.
    """
    client = getattr(browser_session, "_cdp_client_root", None)
    registry = getattr(client, "_event_registry", None)
    handle_event = getattr(registry, "handle_event", None)
    if registry is None or not callable(handle_event):
        return None
    try:
        existing = _HOOKED_REGISTRIES.get(registry)
    except TypeError:
        return None
    if existing is not None:
        return existing

    def target_of(session_id: str | None) -> str | None:
        lookup = getattr(getattr(browser_session, "session_manager", None), "get_target_id_from_session_id", None)
        try:
            return lookup(session_id) if session_id and callable(lookup) else None
        except Exception:
            logger.debug("Browser-Use session manager could not map a CDP session to a target", exc_info=True)
            return None

    controller = _remembered_controller(browser_session)
    if controller is None:
        controller = BrowserUseDialogController(target_of)
    else:
        # A fresh CDP client can neither see nor answer the previous one's dialogs.
        controller.mark_connection_restart()
    controller._target_of = target_of  # noqa: SLF001 - rebind to the live session manager
    controller.bind_answer_dispatch(_armed_answer_dispatch(client))
    holds_dialogs = bool(getattr(browser_session, BROWSER_USE_HOLDS_JS_DIALOGS_ATTRIBUTE, False))
    original = handle_event

    async def controlled_handle_event(method: str, params: Any, session_id: str | None = None) -> bool:
        held = False
        if controller.observes(method):
            try:
                held = controller.handle_cdp_event(method, params, session_id)
            except Exception:  # the controller must never break CDP event delivery
                logger.debug("Browser dialog controller could not record %s", method, exc_info=True)
        if held and holds_dialogs:
            # Second fence behind the source patch: never hand an opening dialog to a
            # handler that would answer it. Nothing here awaits a CDP round trip.
            return True
        return await original(method, params, session_id)

    try:
        registry.handle_event = controlled_handle_event
        _HOOKED_REGISTRIES[registry] = controller
    except (AttributeError, TypeError):
        return None
    try:
        # Only to carry records across a reconnect; a session that cannot be weak-referenced
        # simply starts a fresh controller on the new connection.
        _CONTROLLERS[browser_session] = controller
    except TypeError:
        logger.debug("Browser session cannot hold a dialog controller across reconnects")
    return controller


#: Kept so existing call sites and tests can keep the old name for the installer.
dialog_journal_for = install_dialog_controller


# ------------------------------------------------------------------- page gate

_PAGE_GATE_ACTIVE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "browser_use_page_gate_active", default=False,
)


def _held_message(record: BrowserUseDialogRecord | None) -> str:
    if record is None:
        return "A JavaScript dialog is holding this browser tab"
    label = record.type or "dialog"
    message = record.message.strip()
    return f"A JavaScript {label} is holding this browser tab" + (f": {message}" if message else "")


async def run_page_work_until_dialog(
    controller: BrowserUseDialogController | None,
    *,
    target_id: str | None,
    kind: str,
    user_chrome: bool,
    work: Callable[[], Awaitable[object]],
) -> PageWorkOutcome:
    """The one gate every page-thread entry runs through (visible's ``withGuestContents``).

    Refuses before sending anything when a dialog already holds the tab or one of
    its openers, and otherwise races the work against a dialog opening inside it.
    Raises :class:`DialogHeldError` in both cases; otherwise returns what the work
    returned, plus the dialogs an armed answer covered during it.
    """
    if controller is None or _PAGE_GATE_ACTIVE.get():
        # One gate per call path: an adapter entry that reaches a session primitive
        # must not clear the same arm twice or nest two races around one action.
        return PageWorkOutcome(result=await work(), annotations={})

    blocker = controller.blocking_dialog(target_id)
    if blocker is not None:
        payload = dialog_open_payload(blocker, target_id=target_id, user_chrome=user_chrome, controller=controller)
        payload["blocked_action"] = kind
        raise DialogHeldError(payload, message=_held_message(blocker))

    controller.mark_page_work_started()
    controller.begin_action(target_id)
    waiter = controller.wait_opened(target_id)
    gate_token = _PAGE_GATE_ACTIVE.set(True)
    task: asyncio.Task[object] = asyncio.ensure_future(work())
    try:
        done, _pending = await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
        if waiter in done and task not in done:
            opened_seq = waiter.result()
            record = next((item for item in controller.since(opened_seq - 1) if item.seq == opened_seq), None)
            task.cancel()
            task.add_done_callback(_log_cancelled_action)
            controller.remember_interrupted(target_id, kind, task)
            payload = (
                dialog_opened_payload(record, user_chrome=user_chrome, controller=controller)
                if record is not None
                else dialog_unreachable_payload(None, user_chrome=user_chrome)
            )
            payload["interrupted_action"] = {"kind": kind, "cancelled": True}
            raise DialogHeldError(payload, message=_held_message(record))
        result = task.result()
    except (TimeoutError, asyncio.TimeoutError) as exc:
        unreachable = controller.unreachable_dialogs(target_id)
        if unreachable:
            raise DialogHeldError(
                dialog_unreachable_payload(unreachable[0], user_chrome=user_chrome),
                message="A JavaScript dialog KAIT cannot answer is holding this tab",
            ) from exc
        if controller.page_work_predates_this_connection(target_id):
            raise DialogHeldError(
                page_unresponsive_payload(target_id=target_id, user_chrome=user_chrome),
                message="The page did not answer and may be held by a dialog KAIT cannot see",
            ) from exc
        raise
    finally:
        _PAGE_GATE_ACTIVE.reset(gate_token)
        controller.cancel_waiter(target_id, waiter)
        controller.end_action(target_id)

    controller.note_page_work_completed(target_id)
    annotations: dict[str, object] = {}
    answered = controller.take_arm_consumption()
    if answered:
        annotations["answered_dialogs"] = [record.to_payload() for record in answered]
    unused = controller.take_unused_arm()
    if unused is not None:
        annotations["unused_dialog_answer"] = {
            **unused.to_payload(),
            "armed": False,
            "cleared": True,
            "reason": "no_dialog_opened",
        }
    return PageWorkOutcome(result=result, annotations=annotations)


def _log_cancelled_action(task: asyncio.Task[object]) -> None:
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.debug("Browser action interrupted by a JavaScript dialog ended with %s", type(error).__name__)
