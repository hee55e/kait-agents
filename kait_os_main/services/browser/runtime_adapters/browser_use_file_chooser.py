"""Owner for the isolated/attached upload family: direct fill, file chooser, file drop.

Three paths, one rule each:

* **direct fill** - the target is a file input, or a label whose control is one, or
  holds exactly one non-directory file input. Nothing is clicked.
* **file chooser** - anything else is clicked *only* after ``Page.fileChooserOpened``
  interception is armed. If it cannot be armed, nothing is clicked: opening a real
  OS dialog on the owner's desktop is a worse outcome than a clean refusal.
* **drop** - ``x,y`` with no target drags the files onto that point and judges the
  result by what the page did with the events, never by "we sent them". That route
  lives in ``browser_use_upload_drop``; the seams both share are in
  ``browser_use_upload_common``.

Invariants worth keeping in view:

* ``backendNodeId`` is only ever used on the CDP session the chooser event arrived
  on. Sending it anywhere else silently addresses a different document's node.
* ``Page.enable`` precedes ``Page.setInterceptFileChooserDialog`` on every session,
  because only an enabled Page agent is registered to receive the event at all.
* New sessions are armed from a task, never awaited inside the CDP event tap: the
  receive loop that would deliver the reply is the caller.
* The always-on guard runs only for browsers KAIT launched. An attached Chrome or
  the owner's own Chrome is guarded for the length of one action and released.
* When and how interception is armed, released, reported and refused is the next-door
  module's contract (``browser_use_chooser_guard``); this one holds the records, the
  three upload routes and the annotations they put on a result.
"""
from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from kait_os_main.contracts.browser import (
    BrowserActionKind,
    BrowserActionRequest,
    BrowserActionResult,
)
from kait_os_main.services.browser.form_controls import (
    FILE_CHOOSER_INPUT_CHECK_FUNCTION,
    FILE_CHOOSER_INPUT_VERIFY_FUNCTION,
    build_file_input_change_watch_script,
    build_file_input_object_script,
    build_file_input_rejection_reason_script,
    build_file_input_verification_script,
)
# The guard policy is next door; these names stay readable from here because the
# adapters, the freshness fingerprint and the contract tests have always read them here.
from kait_os_main.services.browser.runtime_adapters.browser_use_chooser_guard import (  # noqa: F401
    CHOOSER_TARGET_ACTION_KINDS,
    FILE_CHOOSER_GUARD_KEY,
    GUARD_REASON_ARM_FAILED,
    GUARD_REASON_CDP_UNAVAILABLE,
    GUARD_REASON_ON,
    GUARD_REASON_UNSUPPORTED,
    GUARD_REFUSAL_ERROR_CODE,
    GUARD_REFUSAL_MESSAGE,
    GUARD_SCOPE_ACTION_SCOPED,
    GUARD_SCOPE_ALWAYS_ON,
    GUARD_STATE_ARMED,
    GUARD_STATE_UNAVAILABLE,
    GUARDED_ACTION_KINDS,
    ArmingOutcome,
    arm_sessions,
    arm_with_retry,
    arming_outcome_of,
    chooser_click_control,
    disarm_sessions,
    guard_refusal,
    guard_state,
    release_arming,
)
from kait_os_main.services.browser.runtime_adapters.browser_use_upload_common import (
    FILE_ACCESS_MESSAGE,
    FileChooserRuntimePorts,
    file_access_error,
    int_of,
    read_mapping,
    resolved_target_payload,
    send_cdp,
    text_of,
    upload_control_of,
    upload_failure,
)
from kait_os_main.services.browser.runtime_adapters.browser_use_upload_drop import execute_drop

logger = logging.getLogger(__name__)

FILE_CHOOSER_OPENED = "Page.fileChooserOpened"
ATTACHED_TO_TARGET = "Target.attachedToTarget"

DEFAULT_CHOOSER_TIMEOUT_MS = 3000
_RECORD_LIMIT = 40
_SESSION_LIMIT = 64

_REJECTION_ERROR_CODES = {
    "stale": "browser_snapshot_ref_stale",
    "not_file_input": "browser_upload_target_invalid",
    "directory": "browser_upload_target_invalid",
    "disabled": "browser_upload_target_disabled",
    "multiple": "browser_upload_multiple_not_allowed",
}

_REJECTION_MESSAGES = {
    "stale": "The upload target is no longer in this document; snapshot again",
    "not_file_input": "The upload target is not a file input and holds no single file input",
    "directory": "This file input accepts a directory (webkitdirectory); KAIT uploads files, not folders",
    "disabled": "The file input is disabled or inside an inert/aria-disabled subtree",
    "multiple": "This file input accepts one file; send one source",
}


@dataclass(frozen=True, slots=True)
class FileChooserRecord:
    """One intercepted ``Page.fileChooserOpened``, with where it came from."""

    seq: int
    session_id: str | None
    target_id: str | None
    frame_id: str | None
    backend_node_id: int | None
    mode: str

    @property
    def kind(self) -> str:
        # Blink sends no backendNodeId for showOpenFilePicker(): there is no input
        # element behind it, and the page already received an AbortError.
        return "file_input" if self.backend_node_id is not None else "file_system_access"

    def payload(self) -> dict[str, object]:
        return {
            "opened": True,
            "intercepted": True,
            "mode": self.mode,
            "kind": self.kind,
            **({"frame_id": self.frame_id} if self.frame_id else {}),
        }


@dataclass(slots=True)
class FileChooserJournal:
    """Records intercepted file choosers and owns which CDP sessions are armed."""

    target_of: Callable[[str | None], str | None]
    always_on: bool = False
    _seq: int = 0
    _records: list[FileChooserRecord] = field(default_factory=list)
    _armed: set[str] = field(default_factory=set)
    _known_sessions: list[str] = field(default_factory=list)
    _arm_requested: bool = False
    _waiters: list[asyncio.Future[int]] = field(default_factory=list)
    _arm_tasks: set[asyncio.Task[None]] = field(default_factory=set)
    _armer: Callable[[str], Awaitable[None]] | None = None

    # ------------------------------------------------------------- event intake

    def record(self, method: str, params: object, session_id: str | None) -> None:
        values = params if isinstance(params, Mapping) else {}
        if method == ATTACHED_TO_TARGET:
            self._note_attachment(values)
            return
        if method != FILE_CHOOSER_OPENED:
            return
        self._seq += 1
        backend = values.get("backendNodeId")
        record = FileChooserRecord(
            seq=self._seq,
            session_id=session_id,
            target_id=self._resolve_target(session_id),
            frame_id=text_of(values.get("frameId")),
            backend_node_id=int(backend) if isinstance(backend, int) and not isinstance(backend, bool) and backend > 0 else None,
            mode=str(values.get("mode") or "selectSingle"),
        )
        self._records.append(record)
        del self._records[:-_RECORD_LIMIT]
        for waiter in tuple(self._waiters):
            if not waiter.done():
                waiter.set_result(record.seq)

    def _note_attachment(self, values: Mapping[str, object]) -> None:
        info = values.get("targetInfo")
        session_id = text_of(values.get("sessionId"))
        if not isinstance(info, Mapping) or session_id is None:
            return
        if str(info.get("type") or "") not in {"page", "iframe", "webview"}:
            return
        if session_id not in self._known_sessions:
            self._known_sessions.append(session_id)
            del self._known_sessions[:-_SESSION_LIMIT]
        if not (self._arm_requested or self.always_on):
            return
        armer = self._armer
        if armer is None:
            return
        # Never await CDP inside the event tap: the loop that reads the reply is
        # the very loop delivering this event.
        task = asyncio.get_running_loop().create_task(armer(session_id))
        self._arm_tasks.add(task)
        task.add_done_callback(self._forget_arm_task)

    def _forget_arm_task(self, task: asyncio.Task[None]) -> None:
        self._arm_tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.debug("Arming a new session for file chooser interception failed with %s", type(error).__name__)

    def _resolve_target(self, session_id: str | None) -> str | None:
        try:
            return self.target_of(session_id)
        except Exception:
            logger.debug("File chooser journal could not map a CDP session to a target", exc_info=True)
            return None

    # ------------------------------------------------------------------ reading

    @property
    def last_seq(self) -> int:
        return self._seq

    def since(self, floor: int) -> list[FileChooserRecord]:
        return [record for record in self._records if record.seq > floor]

    async def wait_for(self, floor: int, timeout_ms: int) -> FileChooserRecord | None:
        existing = self.since(floor)
        if existing:
            return existing[0]
        waiter: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        self._waiters.append(waiter)
        try:
            await asyncio.wait_for(asyncio.shield(waiter), timeout=max(0.05, timeout_ms / 1000))
        except (asyncio.TimeoutError, TimeoutError):
            return None
        finally:
            if waiter in self._waiters:
                self._waiters.remove(waiter)
        records = self.since(floor)
        return records[0] if records else None

    # ------------------------------------------------------------------ arming

    def bind_armer(self, armer: Callable[[str], Awaitable[None]] | None) -> None:
        self._armer = armer

    def note_armed(self, session_id: str) -> None:
        self._armed.add(session_id)

    def armed_sessions(self) -> tuple[str, ...]:
        return tuple(self._armed)

    def candidate_sessions(self, page_session_id: str | None) -> tuple[str, ...]:
        ordered: list[str] = []
        for session_id in (page_session_id, *self._known_sessions, *sorted(self._armed)):
            if session_id and session_id not in ordered:
                ordered.append(session_id)
        return tuple(ordered)

    def mark_arm_requested(self, requested: bool) -> None:
        self._arm_requested = requested or self.always_on

    def forget(self, session_id: str) -> None:
        self._armed.discard(session_id)


# --------------------------------------------------------------------- install

_JOURNALS: weakref.WeakKeyDictionary[object, FileChooserJournal] = weakref.WeakKeyDictionary()


def journal_for(browser_session: object, *, always_on: bool) -> FileChooserJournal | None:
    """Return this connection's journal, subscribing to the shared CDP event tap once.

    One tap, shared with the dialog controller: wrapping ``handle_event`` twice
    doubles the chance that a library upgrade silently drops one of them.
    """
    from kait_os_main.services.browser.runtime_adapters import browser_use_dialogs

    controller = browser_use_dialogs.controller_for(browser_session)
    if controller is None:
        return None
    try:
        existing = _JOURNALS.get(controller)
    except TypeError:
        return None
    if existing is not None:
        existing.always_on = existing.always_on or always_on
        return existing
    journal = FileChooserJournal(target_of=controller.resolve_page_target, always_on=always_on)
    if not controller.subscribe((FILE_CHOOSER_OPENED, ATTACHED_TO_TARGET), journal.record):
        return None
    try:
        _JOURNALS[controller] = journal
    except TypeError:
        return None
    return journal


# ----------------------------------------------------------------------- CDP io


async def _register_chooser_input(
    cdp: object,
    record: FileChooserRecord,
    *,
    file_count: int,
) -> tuple[str | None, dict[str, object]]:
    """Resolve the chooser's input on its own session and describe it.

    Returns ``(objectId, description)``; the description carries the element token
    the caller may target next, so nothing has to be clicked a second time.
    """
    if record.backend_node_id is None:
        return None, {"reason": "file_system_access"}
    resolved = await send_cdp(cdp, "DOM", "resolveNode", {"backendNodeId": record.backend_node_id}, record.session_id)
    object_id = text_of(read_mapping(read_mapping(resolved).get("object")).get("objectId"))
    if object_id is None:
        return None, {"reason": "unresolvable"}
    checked = await send_cdp(
        cdp,
        "Runtime",
        "callFunctionOn",
        {
            "objectId": object_id,
            "functionDeclaration": FILE_CHOOSER_INPUT_CHECK_FUNCTION,
            "arguments": [{"value": record.mode == "selectMultiple"}, {"value": int(file_count)}],
            "returnByValue": True,
        },
        record.session_id,
    )
    value = read_mapping(read_mapping(checked).get("result")).get("value")
    return object_id, dict(value) if isinstance(value, Mapping) else {"reason": "unreadable"}


def chooser_target_payload(description: Mapping[str, object], record: FileChooserRecord) -> dict[str, object]:
    token = text_of(description.get("element_token"))
    payload: dict[str, object] = {}
    if token is not None:
        payload["element_token"] = token
    if record.frame_id:
        payload["frame_id"] = record.frame_id
    frame_url = text_of(description.get("frame_url"))
    if description.get("is_top") is False and frame_url is not None:
        payload["frame_url"] = frame_url
    return payload


# ------------------------------------------------------------------ guard_action


async def guard_action(
    ports: FileChooserRuntimePorts,
    *,
    kind: BrowserActionKind,
    run: Callable[[], Awaitable[object]],
    request: BrowserActionRequest | None = None,
) -> tuple[object, dict[str, object]]:
    """Run one page action with chooser interception on; report a chooser it opened.

    The annotations are contract C2: the intercepted chooser's input comes back as
    an ``element_token`` the caller can hand straight to ``upload``. Re-clicking the
    button would press it twice and, for a menu item, press something else.

    Contract C3: the guard state rides on every guarded result, and an arming that
    failed refuses the click outright when the target is one that opens a chooser.

    Arming brackets everything below in one ``try``/``finally``, refusals included: on an
    action-scoped connection a session this call armed and did not release keeps
    intercepting the owner's own file choosers, which is the dialog the guard exists for.
    """
    journal = ports.journal
    if kind not in GUARDED_ACTION_KINDS:
        return await run(), {}
    floor = journal.last_seq if journal is not None else 0
    # A connection that can intercept at all: only there is a failed arming a thing that
    # went wrong. A lane without direct CDP has no interception to lose - and refuses
    # ``upload`` outright - so it must not pay a target resolution on every click.
    armable = journal is not None and ports.supports_direct_cdp()
    if journal is None:
        outcome = ArmingOutcome(reason=GUARD_REASON_UNSUPPORTED)
    elif not armable:
        outcome = ArmingOutcome(reason=GUARD_REASON_CDP_UNAVAILABLE)
    else:
        outcome = await arm_with_retry(ports, journal)
    try:
        # The state answers for the session the input goes to; the rest is per-session detail.
        guard = outcome.report(scoped=ports.scoped)
        if not outcome.input_armed and armable and request is not None:
            # Fail closed before the input: an unguarded click on a file input opens the
            # OS "Open" dialog on the owner's screen, and nothing in the result says so.
            detail = await chooser_click_control(ports, kind, request)
            if detail is not None:
                return guard_refusal(request, guard, detail), {}
        result = await run()
        annotations: dict[str, object] = {FILE_CHOOSER_GUARD_KEY: guard}
        records = journal.since(floor) if journal is not None else []
        if not records or outcome.cdp is None:
            return result, annotations
        return result, {**annotations, **await _chooser_annotations(outcome.cdp, records[-1])}
    finally:
        await release_arming(ports, outcome)


async def _chooser_annotations(cdp: object, record: FileChooserRecord) -> dict[str, object]:
    """Contract C2 for one intercepted chooser: its input, named on its own CDP session."""
    description: Mapping[str, object] = {}
    if record.backend_node_id is not None:
        object_id: str | None = None
        try:
            object_id, description = await _register_chooser_input(cdp, record, file_count=1)
        except Exception:
            logger.debug("Could not describe an intercepted file chooser", exc_info=True)
            description = {}
        if object_id is not None:
            try:
                await send_cdp(cdp, "Runtime", "releaseObject", {"objectId": object_id}, record.session_id)
            except Exception:
                logger.debug("Releasing the described chooser input failed", exc_info=True)
    target = chooser_target_payload(description, record)
    return {
        "file_chooser": {**record.payload(), **({"target": target} if target else {})},
        "file_chooser_hint": _chooser_hint(record, target),
    }


def merge_annotations(payload: dict[str, object], annotations: Mapping[str, object]) -> dict[str, object]:
    """Fold guard_action's annotations into a result payload, keeping any existing hint."""
    if not annotations:
        return payload
    extra = dict(annotations)
    hint = extra.pop("file_chooser_hint", None)
    merged = {**payload, **extra}
    if isinstance(hint, str):
        existing = merged.get("hint")
        merged["hint"] = f"{existing} {hint}" if isinstance(existing, str) else hint
    return merged


def _chooser_hint(record: FileChooserRecord, target: Mapping[str, object]) -> str:
    if record.kind == "file_system_access":
        return (
            "This page opened a File System Access picker, which carries no input element; "
            "the page received an AbortError. Drop the files instead: upload with x,y."
        )
    token = text_of(target.get("element_token"))
    if token is None:
        return "A file chooser opened but its input could not be identified; snapshot again and upload to the file input."
    return f"A file chooser opened. Send it files with upload target={{'element_token': '{token}'}} and sources - do not click again."


# ------------------------------------------------------------------ upload entry


async def execute_upload(ports: FileChooserRuntimePorts, request: BrowserActionRequest) -> BrowserActionResult:
    """Fill a file input, catch the chooser a click opens, or drop the files at x,y."""
    files = [str(source) for source in request.sources]
    if not files:
        return upload_failure(request, "browser_invalid_request", "Upload requires at least one source", side_effect_started=False)
    if not ports.supports_direct_cdp():
        return upload_failure(
            request,
            "browser_upload_target_unverified",
            "Upload requires an exact live file input token and direct CDP support",
            side_effect_started=False,
        )
    refusal = _file_access_refusal(ports)
    if request.target is None and request.ref_hint is None:
        # A drag carries the same local paths DOM.setFileInputFiles would, so a Chrome that
        # may not read them drops an empty FileList: refuse before anything moves.
        if refusal is not None:
            return upload_failure(request, *refusal, side_effect_started=False)
        return await execute_drop(ports, request, files)
    target = await ports.resolve_target(request)
    resolved_target = resolved_target_payload(request, target)
    control = upload_control_of(target)
    if control is not None:
        if refusal is not None:
            return upload_failure(request, *refusal, side_effect_started=False, extra={"resolved_target": resolved_target})
        return await _fill_file_input(ports, request, files, control=control, resolved_target=resolved_target)
    click_refusal = text_of(target.get("upload_click_refusal"))
    if click_refusal is not None:
        return upload_failure(
            request,
            "browser_upload_target_invalid",
            "This element submits the form or navigates; clicking it to open a file chooser would do that instead. "
            "Target the file input, its label, or the button that opens the chooser.",
            side_effect_started=False,
            extra={"resolved_target": resolved_target, "reason": click_refusal},
        )
    if refusal is not None:
        return upload_failure(request, *refusal, side_effect_started=False, extra={"resolved_target": resolved_target})
    return await _upload_through_chooser(ports, request, files, resolved_target=resolved_target, target=target)


def _file_access_refusal(ports: FileChooserRuntimePorts) -> tuple[str, str] | None:
    """Refuse before the click: a chooser we cannot fill is a chooser we should not open."""
    if ports.file_access is not False:
        return None
    return ("browser_upload_file_access_required", FILE_ACCESS_MESSAGE)


# ------------------------------------------------------------------ direct fill


async def _fill_file_input(
    ports: FileChooserRuntimePorts,
    request: BrowserActionRequest,
    files: list[str],
    *,
    control: Mapping[str, object],
    resolved_target: dict[str, object],
) -> BrowserActionResult:
    token = str(control["element_token"])
    if control.get("directory") is True:
        return upload_failure(
            request,
            "browser_upload_target_invalid",
            _REJECTION_MESSAGES["directory"],
            side_effect_started=False,
            extra={"resolved_target": resolved_target, "reason": "directory"},
        )
    cdp = await ports.focused_session()
    session_id = text_of(getattr(cdp, "session_id", None))
    context: dict[str, object] = {}
    frame = await ports.frame_context()
    if isinstance(frame, dict):
        return upload_failure(
            request,
            str(frame.get("error_code") or "browser_frame_invalid"),
            str(frame.get("error") or "Frame resolution failed"),
            side_effect_started=False,
            extra={"resolved_target": resolved_target, **frame},
        )
    if frame is not None:
        session_id, context = frame

    async def send(domain: str, method: str, params: dict[str, object]) -> object:
        return await send_cdp(cdp, domain, method, params, session_id)

    remote = await send("Runtime", "evaluate", {"expression": build_file_input_object_script(token, len(files)), "returnByValue": False, **context})
    object_id = text_of(read_mapping(read_mapping(remote).get("result")).get("objectId"))
    if object_id is None or read_mapping(remote).get("exceptionDetails"):
        reason = await _rejection_reason(send, token, len(files), context)
        return upload_failure(
            request,
            _REJECTION_ERROR_CODES.get(reason, "browser_upload_target_unverified"),
            _REJECTION_MESSAGES.get(reason, "The upload target could not be verified as a usable file input"),
            side_effect_started=False,
            extra={"resolved_target": resolved_target, "reason": reason},
        )
    try:
        # Watch what the page itself sees: a component that clears input.value in its
        # own change handler is not a failed upload.
        await send("Runtime", "evaluate", {"expression": build_file_input_change_watch_script(token), "returnByValue": True, **context})
        try:
            await send("DOM", "setFileInputFiles", {"objectId": object_id, "files": files})
        except Exception as error:
            code = file_access_error(error)
            if code is None:
                raise
            return upload_failure(
                request, code, FILE_ACCESS_MESSAGE,
                side_effect_started=False, safe_retry=False,
                extra={"resolved_target": resolved_target, "cdp_error": str(error)[:200]},
            )
        names = [Path(path).name for path in files]
        check = await send("Runtime", "evaluate", {"expression": build_file_input_verification_script(token, names), "returnByValue": True, **context})
        verification = read_mapping(read_mapping(check).get("result")).get("value")
        success = isinstance(verification, Mapping) and verification.get("ok") is True
        payload: dict[str, object] = {
            "resolved_target": resolved_target,
            "files": files,
            "upload_via": "input",
            "method": "cdp_dom_set_file_input_files",
            "verification": verification,
        }
        if success:
            return BrowserActionResult(kind=request.kind, success=True, payload=payload)
        return BrowserActionResult(
            kind=request.kind,
            success=False,
            payload={
                **payload,
                "error_code": "browser_action_verification_failed",
                "side_effect_started": True,
                "recovery": {"safe_retry": False, "hint": "The page did not take these files; check the form instead of uploading again."},
            },
            error="FileList postcondition failed",
        )
    finally:
        try:
            await send("Runtime", "releaseObject", {"objectId": object_id})
        except Exception:
            logger.debug("Releasing the file input remote object failed", exc_info=True)


async def _rejection_reason(
    send: Callable[[str, str, dict[str, object]], Awaitable[object]],
    token: str,
    count: int,
    context: Mapping[str, object],
) -> str:
    try:
        probe = await send(
            "Runtime",
            "evaluate",
            {"expression": build_file_input_rejection_reason_script(token, count), "returnByValue": True, **context},
        )
    except Exception:
        logger.debug("Reading the file input rejection reason failed", exc_info=True)
        return "unknown"
    value = read_mapping(read_mapping(probe).get("result")).get("value")
    reason = text_of(value.get("reason")) if isinstance(value, Mapping) else None
    return reason or "unknown"


# ----------------------------------------------------------------- chooser path


async def _upload_through_chooser(
    ports: FileChooserRuntimePorts,
    request: BrowserActionRequest,
    files: list[str],
    *,
    resolved_target: dict[str, object],
    target: Mapping[str, object],
) -> BrowserActionResult:
    journal = ports.journal
    cdp = await ports.focused_session()
    if journal is None:
        return upload_failure(
            request,
            "browser_upload_chooser_unavailable",
            "File chooser interception is unavailable on this connection, so nothing was clicked",
            side_effect_started=False,
            extra={"resolved_target": resolved_target},
        )
    floor = journal.last_seq
    page_session_id = text_of(getattr(cdp, "session_id", None))
    outcome = arming_outcome_of(
        await arm_sessions(ports, cdp, journal.candidate_sessions(page_session_id)),
        cdp=cdp,
        input_session=page_session_id,
    )
    try:
        # The click is dispatched on the focused page session: a stale session that armed
        # instead covers nothing, and clicking anyway opens the OS dialog on the owner's screen.
        if not outcome.input_armed:
            return upload_failure(
                request,
                "browser_upload_chooser_unavailable",
                "File chooser interception could not be armed on the session this click goes to, "
                "so nothing was clicked; an OS dialog would have opened",
                side_effect_started=False,
                extra={
                    "resolved_target": resolved_target,
                    FILE_CHOOSER_GUARD_KEY: outcome.report(scoped=ports.scoped),
                },
            )
        # sources/values are dropped: the contract rejects them on a click, and the
        # click must be resolved with click actionability, not upload's exemptions.
        click_request = replace(request, kind=BrowserActionKind.CLICK, sources=(), values=(), text=None)
        click_payload = await ports.click_target(click_request)
        timeout_ms = int(request.timeout_ms or DEFAULT_CHOOSER_TIMEOUT_MS)
        record = await journal.wait_for(floor, timeout_ms)
        if record is None:
            return _no_chooserupload_failure(request, resolved_target, target, click_payload)
        if record.backend_node_id is None:
            return upload_failure(
                request,
                "browser_upload_chooser_unsupported",
                "This page opened a File System Access picker, which has no file input to fill; "
                "the page received an AbortError. Drop the files instead: upload with x,y.",
                side_effect_started=True,
                safe_retry=False,
                extra={"resolved_target": resolved_target, "file_chooser": record.payload()},
            )
        if record.mode != "selectMultiple" and len(files) > 1:
            return upload_failure(
                request,
                "browser_upload_multiple_not_allowed",
                "This chooser accepts one file; send one source",
                side_effect_started=True,
                extra={"resolved_target": resolved_target, "file_chooser": record.payload()},
            )
        return await _fill_chooser_input(ports, request, files, cdp=cdp, record=record, resolved_target=resolved_target)
    finally:
        # The same release the guarded lane takes: a refusal that keeps a session armed
        # leaves the owner's own Chrome intercepting the owner's own file dialogs.
        await release_arming(ports, outcome)


def _no_chooserupload_failure(
    request: BrowserActionRequest,
    resolved_target: dict[str, object],
    target: Mapping[str, object],
    click_payload: Mapping[str, object],
) -> BrowserActionResult:
    x, y = int_of(target.get("x")), int_of(target.get("y"))
    recovery: dict[str, object] = {
        "safe_retry": False,
        "hint": "Nothing opened a file chooser. If this is a drop zone, upload with x,y to drop the files there.",
    }
    if x is not None and y is not None:
        recovery.update(x=x, y=y)
    return upload_failure(
        request,
        "browser_upload_no_file_chooser",
        "The target was clicked but no file chooser opened",
        side_effect_started=True,
        safe_retry=False,
        extra={"resolved_target": resolved_target, "recovery": recovery, "click": dict(click_payload)},
    )


async def _fill_chooser_input(
    ports: FileChooserRuntimePorts,
    request: BrowserActionRequest,
    files: list[str],
    *,
    cdp: object,
    record: FileChooserRecord,
    resolved_target: dict[str, object],
) -> BrowserActionResult:
    del ports
    object_id, description = await _register_chooser_input(cdp, record, file_count=len(files))
    if object_id is None:
        return upload_failure(
            request,
            "browser_upload_target_unverified",
            "The intercepted chooser's input could not be resolved on its own CDP session",
            side_effect_started=True,
            safe_retry=False,
            extra={"resolved_target": resolved_target, "file_chooser": record.payload(), **dict(description)},
        )
    reason = text_of(description.get("reason")) if description.get("ok") is not True else None
    if reason is not None:
        return upload_failure(
            request,
            _REJECTION_ERROR_CODES.get(reason, "browser_upload_target_invalid"),
            _REJECTION_MESSAGES.get(reason, "The chooser's input cannot take these files"),
            side_effect_started=True,
            extra={"resolved_target": resolved_target, "file_chooser": record.payload(), "reason": reason},
        )
    names = [Path(path).name for path in files]
    try:
        # backendNodeId and objectId are only meaningful on the session that reported them.
        try:
            await send_cdp(cdp, "DOM", "setFileInputFiles", {"objectId": object_id, "files": files}, record.session_id)
        except Exception as error:
            code = file_access_error(error)
            if code is None:
                raise
            return upload_failure(
                request, code, FILE_ACCESS_MESSAGE,
                side_effect_started=True, safe_retry=False,
                extra={"resolved_target": resolved_target, "file_chooser": record.payload(), "cdp_error": str(error)[:200]},
            )
        verified = await send_cdp(
            cdp,
            "Runtime",
            "callFunctionOn",
            {
                "objectId": object_id,
                "functionDeclaration": FILE_CHOOSER_INPUT_VERIFY_FUNCTION,
                "arguments": [{"value": names}],
                "returnByValue": True,
            },
            record.session_id,
        )
    finally:
        try:
            await send_cdp(cdp, "Runtime", "releaseObject", {"objectId": object_id}, record.session_id)
        except Exception:
            logger.debug("Releasing the chooser input remote object failed", exc_info=True)
    verification = read_mapping(read_mapping(verified).get("result")).get("value")
    success = isinstance(verification, Mapping) and verification.get("ok") is True
    payload: dict[str, object] = {
        "resolved_target": resolved_target,
        "files": files,
        "upload_via": "file_chooser",
        "method": "cdp_file_chooser",
        "file_chooser": {**record.payload(), **({"target": chooser_target_payload(description, record)} if description else {})},
        "verification": verification,
    }
    if success:
        return BrowserActionResult(kind=request.kind, success=True, payload=payload)
    return BrowserActionResult(
        kind=request.kind,
        success=False,
        payload={
            **payload,
            "error_code": "browser_action_verification_failed",
            "side_effect_started": True,
            "recovery": {"safe_retry": False, "hint": "The chooser's input did not take these files; check the page instead of uploading again."},
        },
        error="FileList postcondition failed after the intercepted file chooser",
    )


