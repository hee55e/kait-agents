"""Seams and CDP reading shared by every upload route.

Split out of ``browser_use_file_chooser`` so no single upload module carries both
the chooser protocol and the drag protocol: each has its own failure vocabulary
and its own way of being wrong.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kait_os_main.contracts.browser import BrowserActionRequest, BrowserActionResult

if TYPE_CHECKING:  # the journal's owner imports this module, so only the name crosses
    from kait_os_main.services.browser.runtime_adapters.browser_use_file_chooser import FileChooserJournal

logger = logging.getLogger(__name__)

#: Chromium refuses DOM.setFileInputFiles with "Not allowed" when the connected client
#: has no permission to read local files - which is exactly the owner's Chrome or Edge with
#: the extension's "Allow access to file URLs" turned off (decision D3).
_FILE_ACCESS_DENIED_MARKERS = ("not allowed", "file access")

FILE_ACCESS_MESSAGE = (
    "The KAIT Browser Connector extension may not read local files. Turn on "
    "'Allow access to file URLs' for it on the browser's extensions page (chrome://extensions "
    "in Chrome, edge://extensions in Edge) and connect again "
    "(turning it on restarts the extension, so the current connection drops)."
)


def file_access_error(error: BaseException) -> str | None:
    text = str(error).strip().lower()
    return "browser_upload_file_access_required" if any(marker in text for marker in _FILE_ACCESS_DENIED_MARKERS) else None


@dataclass(frozen=True, slots=True)
class FileChooserRuntimePorts:
    """Adapter seams, bound lazily so tests may still monkeypatch adapter methods."""

    supports_direct_cdp: Callable[[], bool]
    resolve_target: Callable[[BrowserActionRequest], Awaitable[dict[str, object]]]
    focused_session: Callable[[], Awaitable[object]]
    frame_context: Callable[[], Awaitable[tuple[str | None, dict[str, object]] | dict[str, object]]]
    click_target: Callable[[BrowserActionRequest], Awaitable[dict[str, object]]]
    release_held_buttons: Callable[[], Awaitable[None]]
    journal: "FileChooserJournal | None" = None
    scoped: bool = True
    file_access: bool | None = None


async def send_cdp(cdp: object, domain: str, method: str, params: dict[str, object], session_id: str | None) -> object:
    client = getattr(cdp, "cdp_client", None)
    sender = getattr(getattr(getattr(client, "send", None), domain, None), method, None)
    if not callable(sender):
        raise RuntimeError(f"CDP transport has no {domain}.{method}")
    return await sender(params=params, session_id=session_id)


def read_mapping(value: object) -> Mapping[str, object]:
    """CDP replies are read as mappings or not at all; never as attributes."""
    return value if isinstance(value, Mapping) else {}


def upload_control_of(target: Mapping[str, object]) -> dict[str, object] | None:
    """The file input this upload fills directly, or None when a chooser is needed.

    Shared, because "does activating this open a file chooser?" and "can upload fill this
    without clicking?" are the same question: the chooser guard refuses exactly the clicks
    this answers, and a second copy of the rule is how the two start disagreeing.
    """
    control = target.get("upload_control")
    if isinstance(control, Mapping) and text_of(control.get("element_token")) is not None:
        return dict(control)
    # Payloads from an older snapshot script carry no upload_control; a file input
    # is still a file input.
    tag = text_of(target.get("tag") or target.get("tag_name"))
    token = text_of(target.get("element_token"))
    if tag == "input" and text_of(target.get("input_type")) == "file" and token is not None:
        return {"element_token": token, "hidden": False, "directory": False}
    return None


def resolved_target_payload(request: BrowserActionRequest, target: Mapping[str, object]) -> dict[str, object]:
    from kait_os_main.services.browser.interaction import build_resolved_target

    return build_resolved_target(dict(target), source="snapshot_ref" if request.ref_hint is not None else "semantic").to_dict()


def upload_failure(
    request: BrowserActionRequest,
    error_code: str,
    message: str,
    *,
    side_effect_started: bool,
    safe_retry: bool = True,
    extra: Mapping[str, object] | None = None,
) -> BrowserActionResult:
    payload: dict[str, object] = {
        "error_code": error_code,
        "side_effect_started": side_effect_started,
        **(dict(extra) if extra else {}),
    }
    payload.setdefault("recovery", {"safe_retry": safe_retry})
    return BrowserActionResult(kind=request.kind, success=False, payload=payload, error=message)


def text_of(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def int_of(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)
