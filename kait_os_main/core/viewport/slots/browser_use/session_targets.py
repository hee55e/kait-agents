from __future__ import annotations

"""Browser-process target identity reads for Browser-Use sessions.

Chrome answers ``Target.getTargetInfo``/``Target.getTargets`` from the browser
process, so a tab's url and title cost one round trip and never serialize the
DOM, run page script, or grant user activation. That is what Playwright,
Puppeteer and Chrome DevTools read for a tab list, and it is the only state read
this session owns. Focus is never changed here: the pooled CDP session is used
only to wait for Browser-Use's own focus recovery when no target is focused.
"""

import logging
# quality-gate: allow-any because=Browser-Use/CDP payloads are untyped dictionaries at this runtime boundary
from typing import Any

from kait_os_main.core.viewport.slots.browser_use.session_contracts import (
    normalize_optional_text as _normalize_optional_text,
)

logger = logging.getLogger(__name__)


class BrowserUseSessionTargetsMixin:
    """Light identity reads for the tabs of one Browser-Use session."""

    def root_cdp_client(self) -> Any | None:
        """The browser-level CDP client, or None when the runtime does not expose one."""
        if self._session_info is None:
            return None
        try:
            browser_session = self.browser_session
        except (RuntimeError, AttributeError):
            logger.debug("[BrowserUseSession] Root CDP client unavailable without live session info", exc_info=True)
            return None
        for attribute in ("cdp_client", "_cdp_client_root"):
            try:
                client = getattr(browser_session, attribute, None)
            except Exception:
                logger.debug("[BrowserUseSession] Root CDP client attribute %s raised", attribute, exc_info=True)
                continue
            if client is not None:
                return client
        return None

    async def send_root_cdp(self, domain: str, method: str, params: dict[str, Any] | None = None) -> Any:
        """Send one browser-level CDP command (no session id, no focus change)."""
        client = self.root_cdp_client()
        if client is None:
            raise RuntimeError("The browser-level CDP client is unavailable for this Browser-Use session")
        sender = getattr(getattr(client.send, domain), method)
        return await sender(params=dict(params or {}))

    async def resolve_focus_target_id(self) -> str | None:
        """The focused target id, waiting for Browser-Use's focus recovery when it is empty."""
        try:
            browser_session = self.browser_session
        except (RuntimeError, AttributeError):
            return None
        target_id = _normalize_optional_text(getattr(browser_session, "agent_focus_target_id", None))
        if target_id is not None:
            return target_id
        acquire = getattr(browser_session, "get_or_create_cdp_session", None)
        if not callable(acquire):
            return None
        try:
            cdp_session = await acquire()
        except Exception:
            logger.debug("[BrowserUseSession] Focus recovery for target identity failed", exc_info=True)
            return None
        return _normalize_optional_text(getattr(cdp_session, "target_id", None)) or _normalize_optional_text(
            getattr(browser_session, "agent_focus_target_id", None)
        )

    async def _cached_target_identity(self, target_id: str) -> dict[str, Any]:
        try:
            tabs = await self.browser_session.get_tabs()
        except Exception:
            logger.debug("[BrowserUseSession] Cached tab enumeration failed for %s", target_id, exc_info=True)
            return {"target_id": target_id, "source": "unavailable"}
        for tab in tabs or ():
            if _normalize_optional_text(getattr(tab, "target_id", None)) == target_id:
                return {
                    "target_id": target_id,
                    "url": _normalize_optional_text(getattr(tab, "url", None)),
                    "title": _normalize_optional_text(getattr(tab, "title", None)),
                    "source": "session_cache",
                }
        return {"target_id": target_id, "source": "unavailable"}

    async def read_target_identity(self, target_id: str | None = None) -> dict[str, Any]:
        """url/title of one tab from the browser process; cached tab row as fallback."""
        resolved = _normalize_optional_text(target_id) or await self.resolve_focus_target_id()
        if resolved is None:
            return {}
        try:
            payload = await self.send_root_cdp("Target", "getTargetInfo", {"targetId": resolved})
        except Exception:
            logger.debug("[BrowserUseSession] Target.getTargetInfo failed for %s", resolved, exc_info=True)
            return await self._cached_target_identity(resolved)
        info = payload.get("targetInfo") if isinstance(payload, dict) else None
        if not isinstance(info, dict):
            return await self._cached_target_identity(resolved)
        return {
            "target_id": _normalize_optional_text(info.get("targetId")) or resolved,
            "url": _normalize_optional_text(info.get("url")),
            "title": _normalize_optional_text(info.get("title")),
            "source": "target_info",
        }

    async def read_target_titles(self) -> dict[str, dict[str, Any]]:
        """url/title for every page target, keyed by target id; empty when unavailable."""
        try:
            payload = await self.send_root_cdp("Target", "getTargets", {"filter": [{"type": "page"}]})
        except Exception:
            logger.debug("[BrowserUseSession] Target.getTargets failed", exc_info=True)
            return {}
        infos = payload.get("targetInfos") if isinstance(payload, dict) else None
        rows: dict[str, dict[str, Any]] = {}
        for info in infos or ():
            if not isinstance(info, dict):
                continue
            target_id = _normalize_optional_text(info.get("targetId"))
            if target_id is None:
                continue
            rows[target_id] = {
                "target_id": target_id,
                "url": _normalize_optional_text(info.get("url")),
                "title": _normalize_optional_text(info.get("title")),
                "source": "target_info",
            }
        return rows


__all__ = ["BrowserUseSessionTargetsMixin"]
