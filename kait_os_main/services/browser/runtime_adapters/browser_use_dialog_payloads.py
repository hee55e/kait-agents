"""The result shapes every runtime reports for a JavaScript dialog (contract C4).

Split out of ``browser_use_dialogs`` so that module owns the dialog record, the opener
chain and the page-work gate, and this one owns what the AI is told.  The record and
controller are duck-typed here on purpose: importing them would make the two modules
circular, and these builders only read ``dialog_payload()``, ``is_orphaned`` and
``target_generation_for``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kait_os_main.services.browser.runtime_adapters.browser_use_dialogs import (
        BrowserUseDialogController,
        BrowserUseDialogRecord,
    )

logger = logging.getLogger(__name__)

class DialogHeldError(RuntimeError):
    """Page work could not run (or was cut short) because a dialog is open.

    A ``RuntimeError`` so the browser tool's existing error funnels keep carrying it,
    with ``error_code`` and the shared ``dialog`` block already attached.
    """

    def __init__(self, payload: dict[str, object], *, message: str) -> None:
        super().__init__(message)
        self.payload = payload

    @property
    def error_code(self) -> str:
        return str(self.payload.get("error_code") or "browser_dialog_open")


@dataclass(frozen=True)
class PageWorkOutcome:
    """What the gate observed around one page-thread call."""

    result: object
    annotations: dict[str, object]


def _runtime_hint(*, user_chrome: bool, blocked: bool) -> str:
    if blocked:
        if user_chrome:
            return (
                "A JavaScript dialog is open in the owner's own browser and its tab is paused. "
                "Nothing was sent. Answer it with dialog_accept/dialog_dismiss when a KAIT action "
                "opened it; otherwise the owner answers it in their browser."
            )
        return (
            "A JavaScript dialog is open and its tab is paused. Nothing was sent. "
            "Answer it with dialog_accept or dialog_dismiss, then repeat this action."
        )
    return (
        "This action reached the page and opened a JavaScript dialog, so it was cut short. "
        "Do not repeat it: answer the dialog with dialog_accept or dialog_dismiss first."
    )


def dialog_open_payload(
    record: BrowserUseDialogRecord,
    *,
    target_id: str | None,
    user_chrome: bool,
    controller: BrowserUseDialogController | None = None,
) -> dict[str, object]:
    """``browser_dialog_open``: a dialog is already holding this tab; nothing was sent."""
    if record.is_orphaned:
        return dialog_unreachable_payload(record, user_chrome=user_chrome)
    dialog = record.dialog_payload()
    generation = controller.target_generation_for(record.target_id) if controller is not None else None
    if generation is not None:
        dialog["target_generation"] = generation
    payload: dict[str, object] = {
        "error_code": "browser_dialog_open",
        "dialog": dialog,
        "opened_during_kait_action": record.opened_during_kait_action,
        "side_effect_started": False,
        "safe_retry": True,
        "recovery": {"next_action": "dialog_accept_or_dialog_dismiss", "safe_retry": True},
        "hint": _runtime_hint(user_chrome=user_chrome, blocked=True),
    }
    if record.target_id and target_id and record.target_id != target_id:
        payload["blocked_by_other_tab"] = record.target_id
        payload["hint"] = (
            f"The dialog is open in tab {record.target_id}, which opened this one; one renderer serves both. "
            "Answer that tab's dialog first."
        )
    return payload


def dialog_opened_payload(
    record: BrowserUseDialogRecord,
    *,
    user_chrome: bool,
    controller: BrowserUseDialogController | None = None,
) -> dict[str, object]:
    """``browser_dialog_opened``: this action opened it, so the page already saw the action."""
    dialog = record.dialog_payload()
    generation = controller.target_generation_for(record.target_id) if controller is not None else None
    if generation is not None:
        dialog["target_generation"] = generation
    return {
        "error_code": "browser_dialog_opened",
        "dialog": dialog,
        "opened_during_kait_action": record.opened_during_kait_action,
        "side_effect_started": True,
        "safe_retry": False,
        "recovery": {"next_action": "dialog_accept_or_dialog_dismiss", "safe_retry": False},
        "hint": _runtime_hint(user_chrome=user_chrome, blocked=False),
    }


def dialog_unreachable_payload(
    record: BrowserUseDialogRecord | None,
    *,
    user_chrome: bool,
) -> dict[str, object]:
    """A dialog this CDP connection can neither see nor answer: close the tab."""
    return {
        "error_code": "browser_dialog_unreachable",
        **({"dialog": record.dialog_payload()} if record is not None else {}),
        "side_effect_started": False,
        "safe_retry": False,
        "recovery": {
            "next_action": "tab_close",
            "safe_retry": False,
            "requires_owner_action": user_chrome,
        },
        "hint": (
            "A JavaScript dialog opened before this browser connection (or before it was "
            "re-established), so KAIT cannot answer it and the tab stays paused. "
            + ("Ask the owner to answer it in their browser." if user_chrome else "Close the tab and open it again.")
        ),
    }


def page_unresponsive_payload(*, target_id: str | None, user_chrome: bool) -> dict[str, object]:
    """A page-thread call timed out with no dialog on record: say what is suspected."""
    return {
        "error_code": "browser_page_unresponsive",
        "target_id": target_id,
        "reason": "possible_unseen_dialog",
        "side_effect_started": None,
        "safe_retry": False,
        "recovery": {
            "next_action": "tab_close",
            "safe_retry": False,
            "requires_owner_action": user_chrome,
        },
        "hint": (
            "This tab answered no CDP command since the browser connection changed. A JavaScript "
            "dialog opened before the connection would look exactly like this and cannot be answered "
            + ("by KAIT; ask the owner to check Chrome." if user_chrome else "by KAIT; close the tab and open it again.")
        ),
    }


def payload_from_held(error: DialogHeldError) -> dict[str, object]:
    """The refusal in the dict shape the adapter's non-action entries return."""
    return {"success": False, "ok": False, "error": str(error), **error.payload}


def merged_payload(outcome: PageWorkOutcome) -> object:
    """The work's result plus the dialogs an armed answer covered during it."""
    if isinstance(outcome.result, Mapping) and outcome.annotations:
        return {**outcome.result, **outcome.annotations}
    return outcome.result
