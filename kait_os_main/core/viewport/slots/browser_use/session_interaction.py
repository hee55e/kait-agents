from __future__ import annotations

"""Live-state, target, event, and navigation behavior for Browser-Use sessions."""

from collections.abc import Mapping

from kait_os_main.core.viewport.slots.browser_use.runtime_support import import_browser_use_module
from kait_os_main.core.viewport.slots.browser_use.session_contracts import (
    navigation_state_matches_requested_url,
    normalize_optional_text,
    resolved_title_for_browser_tab,
)


class BrowserUseSessionInteractionMixin:
    async def get_live_state_result(self) -> dict[str, object]:
        state = await self.refresh_runtime_state()
        if not state.get("connected"):
            return {
                "success": False,
                "error": str(state.get("error") or "Browser-Use session is not connected"),
            }
        content_lines = [
            f"Title: {state.get('current_title') or ''}",
            f"URL: {state.get('current_url') or ''}",
            f"Tabs: {state.get('tab_count') or 0}",
            f"Interactive elements: {state.get('interactive_elements') or 0}",
        ]
        return {
            "success": True,
            "target_id": state.get("current_target_id"),
            "url": state.get("current_url"),
            "title": state.get("current_title"),
            "tab_count": state.get("tab_count"),
            "interactive_elements": state.get("interactive_elements"),
            "content": "\n".join(content_lines),
        }

    async def list_targets_result(self) -> dict[str, object]:
        if self._session_info is None or not self.browser_session.is_cdp_connected:
            return {"success": False, "error": "Browser-Use session is not connected"}
        state = await self.refresh_runtime_state()
        tabs = await self.browser_session.get_tabs()
        focused_target = getattr(self.browser_session, "agent_focus_target_id", None)
        current_url = state.get("current_url")
        current_title = state.get("current_title")
        # Chrome never emits targetInfoChanged for a title change, so a cached tab row can
        # hold a stale title; one Target.getTargets answers for every tab at once.
        identities = await self.read_target_titles()
        # runtime='user_chrome': how each tab joined the KAIT group (agent/user/opener).
        origin_reader = getattr(self, "user_chrome_tab_origins", None)
        origins = origin_reader() if callable(origin_reader) else {}
        return {
            "success": True,
            "targets": [
                {
                    "targetId": str(tab.target_id),
                    **(
                        {"origin": origins[str(tab.target_id)], "ownerShared": origins[str(tab.target_id)] != "agent"}
                        if str(tab.target_id) in origins
                        else {}
                    ),
                    "active": str(tab.target_id) == str(focused_target),
                    "url": identities.get(str(tab.target_id), {}).get("url") or tab.url,
                    "title": resolved_title_for_browser_tab(
                        tab_title=identities.get(str(tab.target_id), {}).get("title") or tab.title,
                        tab_url=identities.get(str(tab.target_id), {}).get("url") or tab.url,
                        current_title=current_title,
                        current_url=current_url,
                        active=str(tab.target_id) == str(focused_target),
                    ),
                }
                for tab in tabs
            ],
        }

    async def dispatch_browser_use_event(
        self,
        event_name: str,
        **payload: object,
    ) -> object:
        events_module = import_browser_use_module("browser_use.browser.events")
        event_type = getattr(events_module, event_name)
        dispatched = self.browser_session.event_bus.dispatch(event_type(**payload))
        await dispatched
        return await dispatched.event_result(raise_if_any=True, raise_if_none=False)

    async def navigate_to_url(
        self,
        url: str,
        *,
        new_tab: bool = False,
    ) -> dict[str, object]:
        normalized_url = normalize_optional_text(url)
        if normalized_url is None:
            raise ValueError("URL is required")
        navigation_error: Exception | None = None
        try:
            await self.browser_session.navigate_to(normalized_url, new_tab=new_tab)
        except (RuntimeError, OSError) as exc:
            navigation_error = exc
        state = await self.refresh_runtime_state()
        if navigation_error is not None and not navigation_state_matches_requested_url(
            state,
            normalized_url,
        ):
            raise navigation_error
        result: dict[str, object] = {"url": normalized_url}
        if navigation_error is not None:
            result.update(
                {
                    "status": "success_after_runtime_abort",
                    "warning": (
                        "Browser-Use reported an aborted navigation, but the live browser state "
                        "reached the requested URL."
                    ),
                    "runtime_navigation_error": str(navigation_error),
                }
            )
        if self._resolved_use_cloud() and self.browser_session.cdp_url:
            from urllib.parse import quote

            result["live_url"] = (
                "https://live.browser-use.com/?wss="
                f"{quote(self.browser_session.cdp_url, safe='')}"
            )
        current_url = normalize_optional_text(state.get("current_url"))
        current_title = normalize_optional_text(state.get("current_title"))
        if current_url:
            result["current_url"] = current_url
        if current_title:
            result["current_title"] = current_title
        return result


__all__ = ["BrowserUseSessionInteractionMixin"]
