from __future__ import annotations

"""Atomic new-tab opening for the Browser-Use runtime.

A tab that was created but never navigated, or that landed on an error page and
still answered ok, is a lie the AI cannot see through. One rule holds here:
either the caller gets a tab that is at the URL it asked for, or it gets a
structured failure and the tab is gone. Budgets are split from one deadline so
the cleanup result still fits inside the caller's own cap.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)

# Closing a half-open tab and verifying it is really gone.
TAB_CLEANUP_BUDGET_SECONDS = 2.0
# Building and returning the reply inside the caller's own cap.
TAB_REPLY_RESERVE_SECONDS = 0.5
# Never spend the whole budget waiting for the pool to publish the new target.
TAB_ATTACH_MAX_SECONDS = 5.0
TAB_ATTACH_RETRY_SECONDS = 0.05
TAB_CLOSE_VERIFY_INTERVAL_SECONDS = 0.1
# Chrome reports a navigation that turned into a download as an abort.
DOWNLOAD_ABORT_TEXT = "net::ERR_ABORTED"


class TabOpenFailure(Exception):
    """A typed new-tab failure; the created tab is closed before it is reported."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        extra: dict[str, object] | None = None,
        safe_retry: bool = True,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.extra = dict(extra or {})
        self.safe_retry = safe_retry


def tab_open_deadline(now: float, timeout_ms: int) -> float:
    """One deadline for attach + navigate + load, with cleanup and reply held back."""
    budget = timeout_ms / 1000 - TAB_CLEANUP_BUDGET_SECONDS - TAB_REPLY_RESERVE_SECONDS
    return now + max(budget, 0.5)


def navigation_failure(error_text: str, *, is_download: bool) -> TabOpenFailure:
    """Chrome's navigate error, kept verbatim, with the download case named."""
    if is_download:
        return TabOpenFailure(
            "browser_navigation_download_started",
            "Chrome aborted the navigation, which is what it reports when a URL starts a download "
            f"instead of opening a page (errorText={error_text}). Look in the downloads directory.",
            extra={"error_text": error_text},
            safe_retry=False,
        )
    return TabOpenFailure(
        "browser_navigation_failed",
        f"The new tab could not reach the requested URL (errorText={error_text})",
        extra={"error_text": error_text},
    )


async def await_pooled_target_session(
    *,
    acquire: Callable[[str], Awaitable[object]],
    target_exists: Callable[[str], Awaitable[bool]],
    target_id: str,
    deadline: float,
    loop: asyncio.AbstractEventLoop,
) -> object:
    """Wait for Browser-Use's pool to publish the new tab, inside our own budget.

    get_or_create_cdp_session sleeps a fixed two seconds before giving up, so each
    attempt is bounded; otherwise the pool's own wait would overrun the deadline
    and the caller would be cancelled before it could clean up.
    """
    attach_deadline = min(deadline, loop.time() + TAB_ATTACH_MAX_SECONDS)
    while True:
        remaining = attach_deadline - loop.time()
        if remaining <= 0:
            raise TabOpenFailure(
                "browser_tab_attach_timeout",
                f"The new tab {target_id} did not attach to the browser session in time",
            )
        try:
            return await asyncio.wait_for(acquire(target_id), remaining)
        except TimeoutError:
            logger.debug("New tab %s has not attached yet; retrying within budget", target_id)
            continue
        except ValueError as exc:
            if not await target_exists(target_id):
                raise TabOpenFailure(
                    "browser_tab_closed_during_open",
                    f"The new tab closed before it could be used: {exc}",
                ) from exc
            await asyncio.sleep(TAB_ATTACH_RETRY_SECONDS)


async def close_created_target(
    *,
    close: Callable[[str], Awaitable[object]],
    live_target_ids: Callable[[], Awaitable[set[str]]],
    target_id: str,
    loop: asyncio.AbstractEventLoop,
) -> dict[str, object]:
    """Close a half-open tab and verify it is gone.

    Target.closeTarget only starts the close and answers immediately, and the
    user-Chrome relay removes the tab only once the extension reports it, so one
    look is not proof. Keep checking until the cleanup budget runs out.
    """
    deadline = loop.time() + TAB_CLEANUP_BUDGET_SECONDS
    cleanup: dict[str, object] = {"target_id": target_id, "closed": False, "verified": False}
    try:
        await asyncio.wait_for(asyncio.shield(close(target_id)), max(deadline - loop.time(), 0.1))
        cleanup["closed"] = True
    except Exception as exc:
        cleanup["error"] = str(exc)
        logger.warning("New-tab cleanup could not close target %s", target_id, exc_info=True)
    while True:
        try:
            if target_id not in await asyncio.wait_for(live_target_ids(), max(deadline - loop.time(), 0.1)):
                cleanup["verified"] = True
                return cleanup
        except Exception:
            logger.debug("New-tab cleanup could not verify target %s yet", target_id, exc_info=True)
        if loop.time() >= deadline:
            return cleanup
        await asyncio.sleep(TAB_CLOSE_VERIFY_INTERVAL_SECONDS)


def build_tab_open_payload(
    *,
    target_id: str,
    target_generation: int | None,
    requested_url: str,
    resolved_url: str | None,
    resolved_title: str | None,
    settled: bool,
    load_state: str | None,
    active_target_id: str | None,
    active_url: str | None,
    active_title: str | None,
    active_generation: int | None,
) -> dict[str, object]:
    """The new tab's own identity, kept separate from whichever tab is active."""
    target_is_active = bool(active_target_id and active_target_id == target_id)
    payload: dict[str, object] = {
        "target_id": target_id,
        "target_generation": target_generation,
        "url": resolved_url or requested_url,
        "requested_url": requested_url,
        "title": resolved_title,
        "title_source": "target_page" if resolved_title else "unavailable",
        "settled": settled,
        "target_is_active": target_is_active,
        "current_url": active_url or (resolved_url if target_is_active else None),
        "current_title": active_title or (resolved_title if target_is_active else None),
        "active_target_id": active_target_id or (target_id if target_is_active else None),
        "active_tab": {
            "target_id": active_target_id,
            "target_generation": active_generation,
            "url": active_url,
            "title": active_title,
        },
    }
    if not settled:
        payload["load_state"] = load_state or "unknown"
    return payload


__all__ = [
    "DOWNLOAD_ABORT_TEXT",
    "TAB_ATTACH_MAX_SECONDS",
    "TAB_CLEANUP_BUDGET_SECONDS",
    "TAB_REPLY_RESERVE_SECONDS",
    "TabOpenFailure",
    "await_pooled_target_session",
    "build_tab_open_payload",
    "close_created_target",
    "navigation_failure",
    "tab_open_deadline",
]
