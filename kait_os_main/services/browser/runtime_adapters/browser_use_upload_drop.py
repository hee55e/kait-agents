"""The file-drop upload route: drag real files onto one point and judge by the page.

Separate from the chooser route because the protocol is different all the way down:
there is no element to resolve, the acceptance signal is ``defaultPrevented`` on a
repeated ``dragover``, and an unaccepted drag has to be cleaned up by hand -
``Input.dispatchDragEvent`` type ``dragCancel`` sends the page no ``dragleave``.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path

from kait_os_main.contracts.browser import BrowserActionRequest, BrowserActionResult
from kait_os_main.services.browser.form_controls import (
    build_drop_probe_install_script,
    build_drop_probe_read_script,
    build_drop_probe_release_script,
)
from kait_os_main.services.browser.runtime_adapters.browser_use_upload_common import (
    FileChooserRuntimePorts,
    int_of,
    read_mapping,
    send_cdp,
    text_of,
    upload_failure,
)

logger = logging.getLogger(__name__)

#: Copy of the OS file-drag operation mask (copy | link | move); a zone that only
#: accepts "copy" still sees the drag it would see from Explorer or Finder.
DRAG_OPERATIONS_MASK = 1 | 2 | 16
DROP_ACCEPT_POLL_MS = 50
DROP_ACCEPT_BUDGET_MS = 500
#: Outside every viewport: the dragleave that ``Input.dispatchDragEvent`` type
#: ``dragCancel`` never sends on its own.
DROP_CLEANUP_POINT = (-5, -5)


async def execute_drop(ports: FileChooserRuntimePorts, request: BrowserActionRequest, files: list[str]) -> BrowserActionResult:
    x, y = int_of(request.x), int_of(request.y)
    if x is None or y is None:
        return upload_failure(
            request,
            "browser_invalid_request",
            "Upload without a target requires both x and y to drop the files at",
            side_effect_started=False,
        )
    cdp = await ports.focused_session()
    session_id = text_of(getattr(cdp, "session_id", None))
    world = await _isolated_world(cdp, session_id)

    async def evaluate(expression: str) -> Mapping[str, object] | None:
        params: dict[str, object] = {"expression": expression, "returnByValue": True}
        if world is not None:
            params["contextId"] = world
        response = await send_cdp(cdp, "Runtime", "evaluate", params, session_id)
        value = read_mapping(read_mapping(response).get("result")).get("value")
        return value if isinstance(value, Mapping) else None

    installed = await evaluate(build_drop_probe_install_script(x, y))
    if installed is None or installed.get("ok") is not True:
        return upload_failure(
            request, "browser_upload_drop_not_accepted",
            "The drop watcher could not be installed, so nothing was dragged",
            side_effect_started=False,
        )
    if installed.get("cross_origin_frame") is True:
        return upload_failure(
            request,
            "browser_upload_drop_frame_unsupported",
            "A cross-origin iframe covers that point; KAIT cannot observe whether it took the drop, so nothing was dragged. "
            "Target the file input inside that frame instead.",
            side_effect_started=False,
        )
    # A held mouse button turns the drag into a different gesture for the page.
    await ports.release_held_buttons()
    data: dict[str, object] = {"items": [], "files": files, "dragOperationsMask": DRAG_OPERATIONS_MASK}
    try:
        await send_cdp(cdp, "Input", "dispatchDragEvent", {"type": "dragEnter", "x": x, "y": y, "data": data}, session_id)
        accepted, observed = await _wait_for_drag_acceptance(cdp, session_id, x, y, data, evaluate)
        if not accepted:
            return await _cancel_drag(cdp, session_id, data, evaluate, request, observed)
        await send_cdp(cdp, "Input", "dispatchDragEvent", {"type": "drop", "x": x, "y": y, "data": data}, session_id)
        final = await evaluate(build_drop_probe_read_script()) or {}
        return _drop_result(request, files, x, y, final)
    finally:
        try:
            await evaluate(build_drop_probe_release_script())
        except Exception:
            logger.debug("Releasing the drop probe global failed", exc_info=True)


async def _wait_for_drag_acceptance(
    cdp: object,
    session_id: str | None,
    x: int,
    y: int,
    data: Mapping[str, object],
    evaluate: Callable[[str], Awaitable[Mapping[str, object] | None]],
) -> tuple[bool, Mapping[str, object]]:
    """Repeat dragOver like a real OS drag until the page cancels one, or time runs out.

    A zone that paints its overlay on dragenter only starts cancelling dragover on
    the following frame; one dragOver would call it "not accepted".
    """
    observed: Mapping[str, object] = {}
    elapsed = 0
    while True:
        await send_cdp(cdp, "Input", "dispatchDragEvent", {"type": "dragOver", "x": x, "y": y, "data": dict(data)}, session_id)
        observed = await evaluate(build_drop_probe_read_script()) or {}
        if observed.get("last_dragover_prevented") is True or observed.get("last_dragenter_prevented") is True:
            return True, observed
        if elapsed >= DROP_ACCEPT_BUDGET_MS:
            return False, observed
        await asyncio.sleep(DROP_ACCEPT_POLL_MS / 1000)
        elapsed += DROP_ACCEPT_POLL_MS


async def _cancel_drag(
    cdp: object,
    session_id: str | None,
    data: Mapping[str, object],
    evaluate: Callable[[str], Awaitable[Mapping[str, object] | None]],
    request: BrowserActionRequest,
    observed: Mapping[str, object],
) -> BrowserActionResult:
    # dragCancel sends no dragleave of its own, so a zone that highlighted on
    # dragenter would stay highlighted; a dragOver off-viewport releases it first.
    cleanup_x, cleanup_y = DROP_CLEANUP_POINT
    await send_cdp(cdp, "Input", "dispatchDragEvent", {"type": "dragOver", "x": cleanup_x, "y": cleanup_y, "data": dict(data)}, session_id)
    await send_cdp(cdp, "Input", "dispatchDragEvent", {"type": "dragCancel", "x": cleanup_x, "y": cleanup_y, "data": dict(data)}, session_id)
    after = await evaluate(build_drop_probe_read_script()) or {}
    return upload_failure(
        request,
        "browser_upload_drop_not_accepted",
        "Nothing at that point accepted a file drag; the drag was cancelled",
        side_effect_started=True,
        safe_retry=True,
        extra={
            "upload_via": "drop",
            "cleanup_dragleave": after.get("dragleave_seen") is True,
            "drop_log": observed.get("drop_log"),
            "recovery": {
                "safe_retry": True,
                "hint": "The page saw a drag enter and leave. Target the page's file input, or its upload button, instead.",
            },
        },
    )


def _drop_result(
    request: BrowserActionRequest,
    files: list[str],
    x: int,
    y: int,
    observed: Mapping[str, object],
) -> BrowserActionResult:
    """Judge the drop by what the page received, never by what KAIT sent."""
    names = [Path(path).name for path in files]
    reported = observed.get("drop_names")
    dropped_names = [str(name) for name in reported] if isinstance(reported, list) else None
    verification: dict[str, object] = {
        "verified": False,
        "drop_received": observed.get("drop_received") is True,
        "drop_prevented": observed.get("drop_prevented"),
        "drop_names": dropped_names,
        "expected": names,
    }
    payload: dict[str, object] = {
        "files": files,
        "upload_via": "drop",
        "method": "cdp_drag_drop",
        "point": {"x": x, "y": y},
        "verification": verification,
    }
    if observed.get("drop_received") is not True:
        return _drop_failure(
            request, payload, "browser_upload_drop_not_accepted",
            message="No drop event arrived at that point",
            hint="No drop event arrived at that point.",
            safe_retry=True,
        )
    if observed.get("drop_prevented") is not True:
        # The page received the files but did not claim the drop: Chrome's default
        # action for a file drop is to navigate to it, and we cannot say what happened.
        return _drop_failure(
            request, payload, "browser_upload_drop_not_claimed",
            message="The drop was delivered but nothing on the page claimed it",
            hint="That point received the drop but did not handle it; check the page before trying anything else.",
            safe_retry=False,
        )
    if dropped_names is not None and dropped_names != names:
        # The page's own DataTransfer is the only proof the files arrived. A handled drop
        # carrying no names - or other names - is what a browser that may not read these
        # paths leaves behind; Desktop calls this drop_names_mismatch and so do we.
        payload["reason"] = "drop_names_mismatch"
        return _drop_failure(
            request, payload, "browser_action_verification_failed",
            message=f"The page received a drop with other file names than requested: {dropped_names}",
            hint="Take a snapshot to see what the page received before trying again.",
            safe_retry=False,
        )
    if dropped_names is None:
        # Reading the DataTransfer threw (a sandboxed or foreign document): the drop was
        # received and claimed, and that is all this result is allowed to claim.
        payload["reason"] = "drop_names_unreadable"
        payload["hint"] = "The page took the drop but its file names could not be read; check that the page shows them."
        return BrowserActionResult(kind=request.kind, success=True, payload=payload)
    verification["verified"] = True
    return BrowserActionResult(kind=request.kind, success=True, payload=payload)


def _drop_failure(
    request: BrowserActionRequest,
    payload: dict[str, object],
    error_code: str,
    *,
    message: str,
    hint: str,
    safe_retry: bool,
) -> BrowserActionResult:
    """Every failure past dragEnter has started a side effect; only retry safety differs."""
    return BrowserActionResult(
        kind=request.kind,
        success=False,
        payload={**payload, "error_code": error_code, "side_effect_started": True,
                 "recovery": {"safe_retry": safe_retry, "hint": hint}},
        error=message,
    )


async def _isolated_world(cdp: object, session_id: str | None) -> int | None:
    """An isolated world for the drop probe, so the page cannot read or forge it."""
    try:
        tree = await send_cdp(cdp, "Page", "getFrameTree", {}, session_id)
        frame_id = text_of(read_mapping(read_mapping(read_mapping(tree).get("frameTree")).get("frame")).get("id"))
        if frame_id is None:
            return None
        world = await send_cdp(cdp, "Page", "createIsolatedWorld", {"frameId": frame_id, "worldName": "kait_upload_drop_probe"}, session_id)
        context_id = read_mapping(world).get("executionContextId")
        return int(context_id) if isinstance(context_id, int) and not isinstance(context_id, bool) else None
    except Exception:
        logger.debug("Could not create an isolated world for the drop probe", exc_info=True)
        return None
