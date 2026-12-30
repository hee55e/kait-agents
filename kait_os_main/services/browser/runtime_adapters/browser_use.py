from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from kait_os_main.contracts.browser import (
    resolve_browser_action_timeout_ms,
    BrowserActionKind,
    BrowserActionRequest,
    BrowserActionResult,
    BrowserActionTarget,
    BrowserExtractKind,
    BrowserPolicyContract,
    BrowserRuntimeMode,
    BrowserSessionCapabilities,
    BrowserSessionContract,
    BrowserSnapshotContract,
    BrowserSnapshotOptions,
    BrowserSnapshotRef,
    BrowserTabContract,
    SurfaceAttachmentMode,
    SurfaceKind,
    SurfaceSessionContract,
    SurfaceSessionStatus,
    resolve_browser_download_timeout_ms,
    resolve_browser_result_limit,
    resolve_browser_screenshot_capture_timeout_ms,
)
from kait_os_main.core.viewport.base import BaseViewportSession, ViewportSessionStatus
from kait_os_main.core.viewport.slots.browser_use.runtime_support import import_browser_use_module
from kait_os_main.core.viewport.slots.browser_use.session import (
    BrowserPageOverviewCaptureError,
    BrowserUseViewportSession,
)
from kait_os_main.core.viewport.slots.browser_use.session_capture import (
    BROWSER_SCREENSHOT_CAPTURE_ATTEMPTS,
    BrowserScreenshotFrameTimeoutError,
    run_bounded_screenshot_capture,
    screenshot_capture_starved_of_frames,
)
from kait_os_main.core.viewport.slots.browser_use import session_focus
from kait_os_main.services.browser.snapshot import (
    build_ai_snapshot_from_dom_nodes,
    build_browser_dom_extract_script,
    build_browser_viewport_metrics_script,
    build_electron_dom_snapshot_script,
    build_resolve_browser_target_script,
    snapshot_ref_formatter_kwargs,
)
from kait_os_main.services.browser.evaluate_script import (
    BrowserRuntimeEvaluateError,
    cdp_evaluate_reply,
    cdp_evaluate_reply_is_compile_failure,
    execute_browser_evaluate_plan,
    plan_browser_evaluate_request,
)
from kait_os_main.services.browser.runtime_scripts import (
    build_browser_page_scroll_script,
    build_fetch_route_script,
    build_fetch_unroute_script,
    coerce_cdp_remote_object,
    resolve_network_match_mode,
)
from kait_os_main.services.browser.runtime_state import (
    build_browser_runtime_scope_key,
    get_browser_runtime_state_store,
)
from kait_os_main.services.browser.asset_capture import build_asset_point_probe_script, build_select_copy_to_asset_script
from kait_os_main.services.browser.interaction import (
    BrowserTargetUnavailableError,
    assert_browser_target_unambiguous,
    assert_snapshot_ref_identity_current,
    BrowserBackgroundTargetUnsupportedError,
    BrowserSnapshotRefStaleError,
    BrowserTargetGenerationRequiredError,
    BrowserTargetNotActionableError,
    BrowserTargetResolutionError,
    build_display_snapshot,
    build_resolved_target,
    clamp_coordinate_transform,
    element_rect_from_payload,
    resolved_target_geometry_error,
)
from kait_os_main.services.browser.navigation_guard import (
    BrowserNavigationGuardViolation,
    assert_browser_navigation_allowed,
    assert_browser_navigation_final_url_allowed,
    browser_destination_scope_for_explicit_request,
    resolve_browser_navigation_addresses,
)

from . import (
    browser_use_downloads,
    browser_use_file_chooser,
    browser_use_navigation_guard,
    browser_use_action_settle,
    browser_use_observation,
    browser_use_tab_open,
)
from kait_os_main.services.browser.frames import (
    BrowserFramePath,
    assert_browser_frame_point_actionable,
    assess_browser_frame_response,
    browser_frame_path_for_field,
    browser_frame_path_for_request,
    browser_frame_path_from_tokens,
    browser_frame_path_payload,
    browser_frame_request_payload,
    expand_browser_snapshot_frames,
    with_find_frame_selector,
)
from kait_os_main.services.browser.interaction import BrowserFrameUnsupportedError
from kait_os_main.services.browser.form_controls import (
    build_editable_observation_script,
    editable_observation_receipt,
    fill_observation_receipt,
    upload_target_waives_geometry,
)
from kait_os_main.services.browser.runtime_adapters.browser_use_frames import BrowserUseFrameRouter
from kait_os_main.services.browser.runtime_adapters import browser_use_dialogs
from kait_os_main.services.browser.runtime_adapters.browser_use_dialogs import (
    BrowserUseDialogController,
    BrowserUseDialogRecord,
    DialogHeldError,
)
from kait_os_main.contracts.browser.control_presence import is_browser_modal_response_action, is_browser_mutation_action
from kait_os_main.services.browser.pointer_aim import aim_pointer_at_target
from kait_os_main.services.browser.snapshot.dom import (
    BROWSER_SNAPSHOT_NODE_LIMIT,
    build_browser_active_element_probe_script,
    build_browser_point_hit_script,
)
from kait_os_main.services.browser.typing_route import (
    TYPING_FOCUS_SCRIPT,
    TYPING_ROUTE_INSERT_TEXT,
    cdp_key_events_for_text,
    typing_focus_summary,
    typing_route_for_focus,
)

logger = logging.getLogger(__name__)


def _normalize_cookie_command_url(url: str | None) -> str | None:
    normalized = _normalize_text(url)
    if not normalized or not normalized.lower().startswith(("http://", "https://")):
        return None
    parsed = urlsplit(normalized)
    if not parsed.scheme or not parsed.hostname:
        return None
    return f"{parsed.scheme}://{parsed.hostname}"


def _browser_cookie_url_from_state(state: Any) -> str | None:
    if not isinstance(state, dict):
        return None
    return _normalize_cookie_command_url(state.get("current_url") or state.get("url"))


async def _default_cookie_url(session: BrowserUseViewportSession, params: dict[str, Any]) -> str | None:
    explicit_url = _normalize_cookie_command_url(params.get("url"))
    if explicit_url:
        return explicit_url
    current = _browser_cookie_url_from_state(getattr(session, "state", None))
    if current:
        return current
    try:
        state = await session.refresh_runtime_state()
    except Exception:
        return None
    return _browser_cookie_url_from_state(state)


def _normalize_browser_use_cookie_set_params(params: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(params)
    structured_value = normalized.get("value")
    if isinstance(structured_value, dict):
        cookie_payload = dict(structured_value)
        for source_key, target_key in (
            ("name", "name"),
            ("key", "key"),
            ("url", "url"),
            ("domain", "domain"),
            ("path", "path"),
            ("secure", "secure"),
            ("httpOnly", "http_only"),
            ("http_only", "http_only"),
            ("sameSite", "same_site"),
            ("same_site", "same_site"),
            ("expires", "expires"),
        ):
            if source_key in cookie_payload and target_key not in normalized:
                normalized[target_key] = cookie_payload[source_key]
        if "value" in cookie_payload:
            normalized["value"] = cookie_payload["value"]
    storage_key = _normalize_text(normalized.get("storage_key"))
    if storage_key is not None and "key" not in normalized:
        normalized["key"] = storage_key
    name = _normalize_text(normalized.get("name")) or _normalize_text(normalized.get("key"))
    if name is not None:
        normalized.setdefault("name", name)
        normalized.setdefault("key", name)
    if "httpOnly" in normalized and "http_only" not in normalized:
        normalized["http_only"] = normalized["httpOnly"]
    if "sameSite" in normalized and "same_site" not in normalized:
        normalized["same_site"] = normalized["sameSite"]
    return normalized


class _BrowserPointerPreflightError(RuntimeError):
    """A specific pointer command was rejected before its CDP dispatch."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        super().__init__(
            "Pointer input requires an observable visible target in a headed isolated browser; "
            "no input was sent for this command and no window/focus state was changed"
        )


@dataclass(slots=True)
class _ResolvedBrowserUseTarget:
    payload: dict[str, Any]
    source: str
    selector: str | None = None
    backend_node_id: int | None = None
    actor_page: Any | None = None
    actor_element: Any | None = None

    def resolved_target_payload(self, *, display_snapshot: Any | None = None) -> dict[str, Any]:
        payload = build_resolved_target(
            self.payload,
            source=self.source,
            display_snapshot=display_snapshot,
        ).to_dict()
        if self.selector:
            payload.setdefault('selector', self.selector)
        if self.backend_node_id is not None:
            payload.setdefault('backend_node_id', self.backend_node_id)
        return payload

from .base import BrowserRuntimeAdapter


def _surface_session_id_for(session_id: str) -> str:
    return f"surface:browser:{session_id}"


def _browser_session_id_for(session_id: str) -> str:
    return f"browser:{session_id}"


def _browser_use_runtime_scope(session: BrowserUseViewportSession) -> tuple[str, str]:
    browser_session_id = _browser_session_id_for(session.session_id)
    return browser_session_id, build_browser_runtime_scope_key(session, browser_session_id)


def _reconcile_browser_use_targets(
    session: BrowserUseViewportSession,
    target_ids: list[str],
    *,
    complete: bool,
) -> dict[str, int]:
    browser_session_id, scope_key = _browser_use_runtime_scope(session)
    return get_browser_runtime_state_store().reconcile_target_presence(
        browser_session_id,
        scope_key,
        target_ids,
        complete=complete,
    )


async def _enumerate_browser_use_targets(session: BrowserUseViewportSession) -> tuple[list[Any], dict[str, int]]:
    """Complete tab enumeration from SessionManager's cache, with reconciled generations."""
    tabs = await session.browser_session.get_tabs()
    target_ids = [
        target_id
        for target_id in (_normalize_text(getattr(tab, "target_id", None)) for tab in tabs)
        if target_id is not None
    ]
    return tabs, _reconcile_browser_use_targets(session, target_ids, complete=True)


# Pointer actions whose events report held keyboard modifiers (Control+click, Shift+drag).
_POINTER_MODIFIER_ACTION_KINDS = frozenset({
    BrowserActionKind.CLICK, BrowserActionKind.DOUBLE_CLICK, BrowserActionKind.HOVER,
    BrowserActionKind.MOUSE_MOVE, BrowserActionKind.MOUSE_DOWN, BrowserActionKind.MOUSE_UP,
})
# Non-click pointer input aimed at a target element; it must scroll that element into
# view and land on it, without moving keyboard focus (clicks have their own checks).
_POINTER_TARGET_ACTION_KINDS = frozenset({
    BrowserActionKind.HOVER, BrowserActionKind.MOUSE_MOVE, BrowserActionKind.MOUSE_DOWN,
    BrowserActionKind.MOUSE_UP, BrowserActionKind.MOUSE_WHEEL,
})
# Actions that end every held key/button: the page or tab under the input changes.
_HELD_INPUT_BOUNDARY_KINDS = frozenset({
    BrowserActionKind.NAVIGATE, BrowserActionKind.TAB_NEW, BrowserActionKind.TAB_SELECT,
    BrowserActionKind.TAB_CLOSE, BrowserActionKind.RELOAD, BrowserActionKind.GO_BACK, BrowserActionKind.GO_FORWARD,
})
# CDP Input.dispatchMouseEvent `buttons` bits.
_MOUSE_BUTTON_BITS = {"left": 1, "right": 2, "middle": 4, "back": 8, "forward": 16}
# Task-local explicit tab: every adapter-owned CDP call inside the scope is pinned to
# this exact target, which may be a background tab (it is never activated/focused).
_EXPLICIT_BROWSER_USE_TARGET: ContextVar[str | None] = ContextVar("explicit_browser_use_target", default=None)
# The frame document an action's DOM target scripts run in; empty means the top document.
_BROWSER_USE_FRAME_PATH: ContextVar[BrowserFramePath] = ContextVar("browser_use_frame_path", default=())
_BACKGROUND_NAVIGATION_TIMEOUT_SECONDS = 15.0


def _observe_browser_use_target(session: BrowserUseViewportSession, target_id: str | None) -> int | None:
    normalized_target_id = _normalize_text(target_id)
    if normalized_target_id is None:
        return None
    browser_session_id, scope_key = _browser_use_runtime_scope(session)
    return get_browser_runtime_state_store().observe_target_present(
        browser_session_id,
        scope_key,
        normalized_target_id,
    )


def _map_status(status: ViewportSessionStatus) -> SurfaceSessionStatus:
    mapping = {
        ViewportSessionStatus.PENDING: SurfaceSessionStatus.PENDING,
        ViewportSessionStatus.RUNNING: SurfaceSessionStatus.RUNNING,
        ViewportSessionStatus.PAUSED: SurfaceSessionStatus.PAUSED,
        ViewportSessionStatus.STOPPED: SurfaceSessionStatus.STOPPED,
        ViewportSessionStatus.ERROR: SurfaceSessionStatus.ERROR,
    }
    return mapping.get(status, SurfaceSessionStatus.ERROR)


def _normalize_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _positive_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        resolved = int(value)
    except (TypeError, ValueError):
        return None
    return resolved if resolved > 0 else None


def _bounded_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    return min(max(_positive_int(value) or int(default), int(minimum)), int(maximum))


def _string_or_none(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _is_opaque_like_browser_url(url: str | None) -> bool:
    normalized = _normalize_text(url)
    if normalized is None:
        return False
    lowered = normalized.lower()
    return lowered.startswith(("data:", "about:", "blob:"))


def _browser_error_page_reason(*, url: Any = None, title: Any = None, text: Any = None) -> str | None:
    normalized_url = _normalize_text(url) or ""
    normalized_title = _normalize_text(title) or ""
    normalized_text = _normalize_text(text) or ""
    lowered_url = normalized_url.lower()
    if lowered_url.startswith(("chrome-error://", "edge-error://")):
        return f"Browser navigation ended on an error page: {normalized_url}"
    error_markers = (
        "err_blocked_by_client",
        "err_aborted",
        "err_connection_refused",
        "err_connection_reset",
        "err_name_not_resolved",
        "err_timed_out",
    )
    haystack = f"{normalized_title}\n{normalized_text}".lower()
    for marker in error_markers:
        if marker in haystack:
            return f"Browser navigation ended on an error page: {marker.upper()}"
    return None


def _browser_error_from_action_payload(payload: dict[str, Any]) -> str | None:
    return _browser_error_page_reason(
        url=payload.get("post_action_url") or payload.get("current_url") or payload.get("final_url") or payload.get("url"),
        title=payload.get("post_action_title") or payload.get("current_title") or payload.get("title"),
        text=payload.get("post_action_text_excerpt") or payload.get("text_excerpt") or payload.get("content") or payload.get("text"),
    )


def _resolved_title_for_browser_tab(*, tab_title: Any, tab_url: Any, current_title: Any, current_url: Any, active: bool) -> str | None:
    title = _normalize_text(tab_title)
    url = _normalize_text(tab_url)
    resolved_current_title = _normalize_text(current_title)
    resolved_current_url = _normalize_text(current_url)
    is_current_url = bool(resolved_current_url and resolved_current_url == url)
    if (active or is_current_url) and resolved_current_title:
        return resolved_current_title
    if title and title != "Empty Tab" and title != url:
        return title
    if title and title != "Empty Tab":
        return title
    # Do not project the active page title onto inactive tabs whose own title is unavailable.
    return url


def _to_browser_use_key(request: BrowserActionRequest) -> str:
    key = request.key or ""
    if request.modifiers:
        return "+".join([*request.modifiers, key])
    return key


def _command_succeeded(payload: Any) -> bool:
    return not (isinstance(payload, dict) and _normalize_text(payload.get("error")))


def _command_result(kind: BrowserActionKind, payload: dict[str, Any]) -> BrowserActionResult:
    return BrowserActionResult(
        kind=kind,
        success=_command_succeeded(payload),
        payload={key: value for key, value in payload.items() if key != "error"},
        error=_normalize_text(payload.get("error")),
    )


def _strip_internal_dom_noise(text: str | None) -> str:
    if not text:
        return ""
    blocked_fragments = (
        "window.__oai_loghtml",
        "window.__",
        "self.__next",
        "__next_data__",
        "hydrate(",
    )
    kept_lines: list[str] = []
    for line in str(text).splitlines():
        normalized_line = " ".join(line.split()).strip()
        if not normalized_line:
            continue
        lowered = normalized_line.lower()
        if any(fragment in lowered for fragment in blocked_fragments):
            continue
        if lowered.startswith(("window.__", "self.__", "document.__")):
            continue
        kept_lines.append(normalized_line)
    return "\n".join(kept_lines).strip()


def _current_import_browser_use_module():
    """Resolve import helper through current sys.modules for hot-reload/test isolation."""
    current_module = sys.modules.get(__name__)
    candidate = getattr(current_module, "import_browser_use_module", None) if current_module is not None else None
    return candidate if callable(candidate) else import_browser_use_module


def _session_downloads_dir(session: BaseViewportSession) -> Path:
    from kait_os_main.core.viewport.slots.browser_use.runtime_support import _safe_session_id, _screenshot_root

    root = _screenshot_root().parent / "downloads" / _safe_session_id(session.session_id)
    root.mkdir(parents=True, exist_ok=True)
    return root


class BrowserUseRuntimeAdapter(BrowserRuntimeAdapter):
    """Adapter that treats Browser-Use as the managed browser runtime owner."""

    _ACTION_SETTLE_TIMEOUT_SECONDS = 0.45
    _ACTION_SETTLE_INTERVAL_SECONDS = 0.05
    # An automatic observation start must never be charged to the action's budget.
    _AUTOMATIC_OBSERVATION_WAIT_SECONDS = 0.3

    _capabilities = BrowserSessionCapabilities(
        supports_navigation=True,
        supports_screenshot=True,
        supports_coordinate_actions=True,
        supports_text_input=True,
        supports_key_input=True,
        supports_scroll=True,
        supports_history_navigation=True,
        supports_script_execution=True,
        supports_state_query=True,
        supports_snapshot=True,
        supports_ref_actions=True,
        supports_raw_mouse=True,
        supports_raw_keyboard=True,
        supports_drag_and_drop=True,
        supports_network_interception=True,
        supports_storage_management=True,
        supports_recording=True,
    )

    def supported_slot_types(self) -> tuple[str, ...]:
        return ("browser_use",)

    def supports(self, session: BaseViewportSession) -> bool:
        return isinstance(session, BrowserUseViewportSession) or getattr(session, "slot_type", None) == "browser_use"

    def build_surface_session_contract(self, session: BaseViewportSession) -> SurfaceSessionContract:
        assert isinstance(session, BrowserUseViewportSession)
        return SurfaceSessionContract(
            surface_session_id=_surface_session_id_for(session.session_id),
            surface_kind=SurfaceKind.BROWSER,
            runtime_mode=session.resolved_runtime_mode(),
            transport=session.resolved_transport(),
            attachment=SurfaceAttachmentMode.DETACHED,
            status=_map_status(session.status),
            browser_session_id=_browser_session_id_for(session.session_id),
            viewport_id=session.session_id,
            user_id=str(session.user_id) if session.user_id else None,
            owner_profile_id=session.owner_profile_id,
            bound_ai_id=session.bound_ai_id,
            browser_workspace_id=getattr(session, "browser_workspace_id", None),
            spatial_mode=getattr(session, "spatial_mode", None),
            authority_profile=getattr(session, "authority_profile", None),
            authority_owner_kind=getattr(session, "authority_owner_kind", None),
            semantic_owner_id=getattr(session, "semantic_owner_id", None),
            operator_ai_id=getattr(session, "operator_ai_id", None),
            handoff_policy=getattr(session, "handoff_policy", None),
            interrupt_policy=getattr(session, "interrupt_policy", None),
            created_at=session.created_at,
            updated_at=session.updated_at,
        )

    def build_browser_session_contract(self, session: BaseViewportSession) -> BrowserSessionContract:
        assert isinstance(session, BrowserUseViewportSession)
        state = dict(getattr(session, "state", {}) or {})
        return BrowserSessionContract(
            browser_session_id=_browser_session_id_for(session.session_id),
            surface_session_id=_surface_session_id_for(session.session_id),
            runtime_mode=session.resolved_runtime_mode(),
            transport=session.resolved_transport(),
            attachment=SurfaceAttachmentMode.DETACHED,
            status=_map_status(session.status),
            viewport_id=session.session_id,
            profile_strategy=session.resolved_profile_strategy(),
            target_control={"contract_version": 1, "model": "multi_target", "supports_enumeration": True, "supports_activation": True, "supports_create": True, "supports_close": True, "supports_explicit_target": True, "supports_background_control": True},
            current_target_id=_normalize_text(state.get("current_target_id")),
            current_url=_normalize_text(state.get("current_url")),
            current_title=_normalize_text(state.get("current_title")),
            is_connected=bool(state.get("connected")),
            browser_workspace_id=getattr(session, "browser_workspace_id", None),
            spatial_mode=getattr(session, "spatial_mode", None),
            authority_profile=getattr(session, "authority_profile", None),
            authority_owner_kind=getattr(session, "authority_owner_kind", None),
            semantic_owner_id=getattr(session, "semantic_owner_id", None),
            operator_ai_id=getattr(session, "operator_ai_id", None),
            handoff_policy=getattr(session, "handoff_policy", None),
            interrupt_policy=getattr(session, "interrupt_policy", None),
            capabilities=self._capabilities,
            created_at=session.created_at,
            updated_at=session.updated_at,
        )

    @staticmethod
    def _format_runtime_evaluate_exception(exception_details: Any) -> str:
        if not isinstance(exception_details, dict):
            return "Browser Runtime.evaluate failed"
        exception = exception_details.get("exception") if isinstance(exception_details.get("exception"), dict) else {}
        for key in ("description", "value"):
            value = _normalize_text(exception.get(key))
            if value:
                return value
        text = _normalize_text(exception_details.get("text"))
        if text:
            return text
        return "Browser Runtime.evaluate failed"

    async def _execute_runtime_expression(
        self,
        session: BrowserUseViewportSession,
        script: str,
        *,
        user_gesture: bool = True,
    ) -> Any:
        """Evaluate in the page. Action scripts keep Playwright's user activation;
        state reads pass user_gesture=False so observing a page cannot unlock
        gesture-gated APIs on it."""
        browser_session = getattr(session, "browser_session", None)
        if browser_session is not None and callable(getattr(browser_session, "get_or_create_cdp_session", None)):
            payload = await self._send_cdp(
                session,
                "Runtime",
                "evaluate",
                {
                    "expression": script,
                    "returnByValue": True,
                    "awaitPromise": True,
                    "userGesture": user_gesture,
                },
            )
            if isinstance(payload, dict) and payload.get("exceptionDetails"):
                details = payload.get("exceptionDetails")
                raise BrowserRuntimeEvaluateError(
                    self._format_runtime_evaluate_exception(details),
                    exception_details=details if isinstance(details, dict) else None,
                )
            result = payload.get("result") if isinstance(payload, dict) else None
            return coerce_cdp_remote_object(result)

        # Unit-test/backward-compatibility seam for lightweight BrowserUseViewportSession doubles
        # that do not expose CDP directly. Production Browser-Use sessions take the CDP path above.
        payload = await session.execute_browser_use_command("eval", {"js": script})
        if isinstance(payload, dict) and _normalize_text(payload.get("error")):
            raise RuntimeError(str(payload.get("error")))
        if isinstance(payload, dict) and "result" in payload:
            return payload.get("result")
        return payload

    async def _execute_dom_eval(
        self,
        session: BrowserUseViewportSession,
        script: str,
        *,
        user_gesture: bool = True,
    ) -> Any:
        path = _BROWSER_USE_FRAME_PATH.get()
        if not path:
            return await self._execute_runtime_expression(session, script, user_gesture=user_gesture)
        response = await self._frame_execute(session, path, script)
        if response.get("error_code") == "browser_frame_script_failed":
            raise RuntimeError(str(response.get("error") or "Frame script failed"))
        if response.get("script_completed") is True:
            # The script's effect already happened; only the owner measurement failed afterwards.
            return response.get("result")
        return assess_browser_frame_response(response, path).result

    async def _execute_top_dom_eval(self, session: BrowserUseViewportSession, script: str) -> Any:
        """Page-level probes describe the top document even while an action targets a frame."""
        return await self._execute_runtime_expression(session, script, user_gesture=False)

    async def _frame_router(self, session: BrowserUseViewportSession) -> BrowserUseFrameRouter:
        cdp = await self._focused_cdp_session(session)
        client = cdp.cdp_client

        async def send(domain: str, method: str, params: dict[str, Any], session_id: str | None) -> Any:
            return await getattr(getattr(client.send, domain), method)(params=params, session_id=session_id)

        async def frame_session_for(frame_id: str) -> str | None:
            frame_session = await session.browser_session.get_or_create_cdp_session(frame_id, focus=False)
            return getattr(frame_session, "session_id", None)

        return BrowserUseFrameRouter(send=send, page_session_id=cdp.session_id, frame_session_for=frame_session_for)

    async def _frame_execute(
        self,
        session: BrowserUseViewportSession,
        path: BrowserFramePath,
        script: str,
        *,
        hit_test_point: bool = False,
    ) -> dict[str, Any]:
        if not self._supports_direct_cdp(session):
            raise BrowserFrameUnsupportedError(
                "Frame control needs the connected Chromium CDP transport",
                payload={"error_code": BrowserFrameUnsupportedError.error_code, "reason": "frame_cdp_unavailable", "side_effect_started": False},
            )
        router = await self._frame_router(session)
        return await router.execute(browser_frame_request_payload(path, include_geometry=True), script, hit_test_point=hit_test_point)

    @asynccontextmanager
    async def _frame_scope(self, path: BrowserFramePath) -> AsyncIterator[None]:
        token = _BROWSER_USE_FRAME_PATH.set(path)
        try:
            yield
        finally:
            _BROWSER_USE_FRAME_PATH.reset(token)

    async def _execute_browser_evaluate(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
    ) -> BrowserActionResult:
        """Public evaluate over CDP: one owner for plan, compile retry and result mapping."""
        execution = await execute_browser_evaluate_plan(
            plan_browser_evaluate_request(request),
            lambda script: cdp_evaluate_reply(lambda expression: self._execute_runtime_expression(session, expression), script),
            is_compile_failure=cdp_evaluate_reply_is_compile_failure,
        )
        return BrowserActionResult(kind=request.kind, success=execution.success, payload=execution.payload, error=execution.error)

    async def _stabilize_page_overview(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
    ) -> dict[str, Any]:
        """Bounded lazy-content sweep that restores the original scroll position."""

        settle_ms = _bounded_int(
            request.params.get("settle_ms", request.params.get("settleMs")),
            default=100,
            minimum=50,
            maximum=2000,
        )
        max_sweeps = _bounded_int(
            request.params.get("max_sweeps", request.params.get("maxSweeps")),
            default=2,
            minimum=1,
            maximum=4,
        )
        max_steps = _bounded_int(
            request.params.get("max_scroll_steps", request.params.get("maxScrollSteps")),
            default=80,
            minimum=1,
            maximum=80,
        )
        initial = await self._execute_runtime_expression(
            session,
            "(() => { const root = document.scrollingElement || document.documentElement || document.body; return { x: Math.round(window.scrollX || root?.scrollLeft || 0), y: Math.round(window.scrollY || root?.scrollTop || 0), viewportWidth: Math.round(window.innerWidth || document.documentElement?.clientWidth || 0), viewportHeight: Math.round(window.innerHeight || document.documentElement?.clientHeight || 0), pageWidth: Math.round(Math.max(root?.scrollWidth || 0, document.documentElement?.scrollWidth || 0, document.body?.scrollWidth || 0)), pageHeight: Math.round(Math.max(root?.scrollHeight || 0, document.documentElement?.scrollHeight || 0, document.body?.scrollHeight || 0)) }; })()",
        )
        initial_payload = dict(initial or {}) if isinstance(initial, dict) else {}
        original_x = int(initial_payload.get("x") or 0)
        original_y = int(initial_payload.get("y") or 0)
        viewport_height = max(_positive_int(initial_payload.get("viewportHeight")) or 720, 1)
        samples: list[dict[str, Any]] = []
        steps = 0
        stable_height_observations = 0
        last_height = _positive_int(initial_payload.get("pageHeight")) or viewport_height
        restored = False
        restore_error: str | None = None
        overview_probe_suffix = (
            ", nestedScrollers: Array.from(document.querySelectorAll('body *')).filter((node) => { const s = getComputedStyle(node); const r = node.getBoundingClientRect(); return r.width > 0 && r.height > 0 && /^(auto|scroll)$/.test(s.overflowY) && node.scrollHeight > node.clientHeight + 2; }).length"
            ", elementCount: document.querySelectorAll('body *').length"
            ", imageCount: document.images?.length || 0"
            ", visibleElements: Array.from(document.querySelectorAll('body *')).filter((node) => { const rect = node.getBoundingClientRect(); const style = getComputedStyle(node); return rect.width > 1 && rect.height > 1 && rect.bottom > 0 && rect.top < (window.innerHeight || document.documentElement?.clientHeight || 0) && style.visibility !== 'hidden' && style.display !== 'none'; }).length"
            ", visibleImages: Array.from(document.querySelectorAll('img,picture,canvas,video')).filter((node) => { const rect = node.getBoundingClientRect(); return rect.width > 1 && rect.height > 1 && rect.bottom > 0 && rect.top < (window.innerHeight || document.documentElement?.clientHeight || 0); }).length"
            ", visibleTextChars: Array.from(document.querySelectorAll('body *')).reduce((total, node) => { const rect = node.getBoundingClientRect(); if (rect.width <= 1 || rect.height <= 1 || rect.bottom <= 0 || rect.top >= (window.innerHeight || document.documentElement?.clientHeight || 0)) return total; return total + ((node.children.length === 0 ? node.textContent : '') || '').trim().length; }, 0)"
            # A fixed/sticky element is painted at its scroll-time position, so a
            # static full-page capture can show it over unrelated content. Count
            # them so the capture can report that overlap scope separately from
            # the geometry completeness flag.
            ", fixedStickyOverlays: Array.from(document.querySelectorAll('body *')).filter((node) => { const s = getComputedStyle(node); const r = node.getBoundingClientRect(); return (s.position === 'fixed' || s.position === 'sticky') && r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none'; }).length"
        )
        # IntersectionObserver/lazy images need compositor frames during the
        # sweep too, not only during the final PNG capture. Reuse the existing
        # ownership-scoped renderer policy; never activate/restore a window.
        from kait_os_main.core.viewport.slots.browser_use.session_focus import ensure_focus_emulation, ScreencastFramePump
        pump = None
        browser_session = getattr(session, "browser_session", None)
        get_cdp = getattr(browser_session, "get_or_create_cdp_session", None)
        if callable(get_cdp):
            cdp = await get_cdp(getattr(browser_session, "agent_focus_target_id", None), focus=False)
            emulation = await ensure_focus_emulation(session, cdp)
            if emulation.enabled and emulation.scope in {"kait_owned_browser", "kait_group_tab"}:
                pump = ScreencastFramePump(session, cdp)
                await pump.start()
        sweep_deadline = asyncio.get_running_loop().time() + 8.0
        try:
            for sweep_index in range(max_sweeps):
                y = 0
                while steps < max_steps and asyncio.get_running_loop().time() < sweep_deadline:
                    if pump is not None and steps:
                        await pump.stop()
                        pump = ScreencastFramePump(session, cdp)
                        await pump.start()
                    await self._execute_runtime_expression(
                        session,
                        f"(() => {{ window.scrollTo({{ left: 0, top: {int(y)}, behavior: 'instant' }}); const root = document.scrollingElement || document.documentElement || document.body; return {{ x: Math.round(window.scrollX || root?.scrollLeft || 0), y: Math.round(window.scrollY || root?.scrollTop || 0), viewportWidth: Math.round(window.innerWidth || document.documentElement?.clientWidth || 0), viewportHeight: Math.round(window.innerHeight || document.documentElement?.clientHeight || 0), pageWidth: Math.round(Math.max(root?.scrollWidth || 0, document.documentElement?.scrollWidth || 0, document.body?.scrollWidth || 0)), pageHeight: Math.round(Math.max(root?.scrollHeight || 0, document.documentElement?.scrollHeight || 0, document.body?.scrollHeight || 0)), pendingImages: Array.from(document.images || []).filter((image) => !image.complete).length" + overview_probe_suffix + " }; })()",
                    )
                    await asyncio.sleep(settle_ms / 1000.0)
                    settled = await self._execute_runtime_expression(
                        session,
                        "(() => { const root = document.scrollingElement || document.documentElement || document.body; return { x: Math.round(window.scrollX || root?.scrollLeft || 0), y: Math.round(window.scrollY || root?.scrollTop || 0), viewportWidth: Math.round(window.innerWidth || document.documentElement?.clientWidth || 0), viewportHeight: Math.round(window.innerHeight || document.documentElement?.clientHeight || 0), pageWidth: Math.round(Math.max(root?.scrollWidth || 0, document.documentElement?.scrollWidth || 0, document.body?.scrollWidth || 0)), pageHeight: Math.round(Math.max(root?.scrollHeight || 0, document.documentElement?.scrollHeight || 0, document.body?.scrollHeight || 0)), pendingImages: Array.from(document.images || []).filter((image) => !image.complete).length" + overview_probe_suffix + " }; })()",
                    )
                    settled_payload = dict(settled or {}) if isinstance(settled, dict) else {}
                    steps += 1
                    settled_payload["sweep"] = sweep_index + 1
                    settled_payload["step"] = steps
                    samples.append(settled_payload)
                    current_height = _positive_int(settled_payload.get("pageHeight")) or last_height
                    viewport_height = max(_positive_int(settled_payload.get("viewportHeight")) or viewport_height, 1)
                    at_bottom = int(settled_payload.get("y") or 0) + viewport_height >= current_height - 2
                    if at_bottom:
                        if current_height == last_height:
                            stable_height_observations += 1
                        else:
                            stable_height_observations = 0
                        last_height = current_height
                        break
                    last_height = current_height
                    y = min(current_height, int(settled_payload.get("y") or y) + max(1, int(viewport_height * 0.85)))
                if stable_height_observations >= 1 or steps >= max_steps or asyncio.get_running_loop().time() >= sweep_deadline:
                    break
        finally:
            try:
                await self._execute_runtime_expression(
                    session,
                    f"(() => {{ window.scrollTo({{ left: {original_x}, top: {original_y}, behavior: 'instant' }}); return {{ x: Math.round(window.scrollX || 0), y: Math.round(window.scrollY || 0) }}; }})()",
                )
                restored = True
            except Exception as exc:
                restore_error = str(exc)

            if pump is not None:
                await pump.stop()

        final = samples[-1] if samples else initial_payload
        element_counts = [int(sample.get("elementCount") or 0) for sample in samples]
        image_counts = [int(sample.get("imageCount") or 0) for sample in samples]
        y_positions = sorted({int(sample.get("y") or 0) for sample in samples})
        element_churn = max(element_counts, default=0) - min(element_counts, default=0)
        image_churn = max(image_counts, default=0) - min(image_counts, default=0)
        max_element_count = max(element_counts, default=0)
        traversal_complete = bool(
            samples
            and int(final.get("y") or 0) + max(_positive_int(final.get("viewportHeight")) or viewport_height, 1)
            >= (_positive_int(final.get("pageHeight")) or last_height) - 2
        )
        virtualization_suspected = bool(
            len(y_positions) >= 3
            and (
                element_churn >= max(40, int(max_element_count * 0.25))
                or image_churn >= 8
            )
        )
        expected_content_ranges = [
            {
                "y": int(sample.get("y") or 0),
                "viewport_height": _positive_int(sample.get("viewportHeight")) or viewport_height,
                "visible_elements": int(sample.get("visibleElements") or 0),
                "visible_images": int(sample.get("visibleImages") or 0),
                "visible_text_chars": int(sample.get("visibleTextChars") or 0),
            }
            for sample in samples
        ]
        return {
            "performed": True,
            "settle_ms": settle_ms,
            "max_sweeps": max_sweeps,
            "max_scroll_steps": max_steps,
            "sweeps": max((int(sample.get("sweep") or 0) for sample in samples), default=0),
            "steps": steps,
            "height_stable": stable_height_observations >= 1,
            "traversal_complete": traversal_complete,
            "virtualization_suspected": virtualization_suspected,
            "dom_churn": {
                "element_count_min": min(element_counts, default=0),
                "element_count_max": max_element_count,
                "element_count_delta": element_churn,
                "image_count_min": min(image_counts, default=0),
                "image_count_max": max(image_counts, default=0),
                "image_count_delta": image_churn,
            },
            "expected_content_ranges": expected_content_ranges,
            "original_scroll": {"x": original_x, "y": original_y},
            "scroll_restored": restored,
            **({"scroll_restore_error": restore_error} if restore_error else {}),
            "page_width": _positive_int(final.get("pageWidth")) or _positive_int(initial_payload.get("pageWidth")),
            "page_height": _positive_int(final.get("pageHeight")) or _positive_int(initial_payload.get("pageHeight")),
            "viewport_width": _positive_int(final.get("viewportWidth")) or _positive_int(initial_payload.get("viewportWidth")),
            "viewport_height": _positive_int(final.get("viewportHeight")) or _positive_int(initial_payload.get("viewportHeight")),
            "pending_images": int(final.get("pendingImages") or 0),
            "nested_scroll_container_count": max((int(sample.get("nestedScrollers") or 0) for sample in samples), default=0),
            "fixed_sticky_overlay_count": max((int(sample.get("fixedStickyOverlays") or 0) for sample in samples), default=0),
        }

    async def _execute_page_overview_action(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
    ) -> dict[str, Any]:
        stabilization = await self._stabilize_page_overview(session, request)
        coordinate_space = {
            "coordinate_system": "document_css_px",
            "unit": "css_px",
            "origin": "top_left",
            "viewport_width": stabilization.get("viewport_width") or stabilization.get("page_width") or 0,
            "viewport_height": stabilization.get("viewport_height") or 0,
            "page_width": stabilization.get("page_width") or 0,
            "page_height": stabilization.get("page_height") or 0,
        }
        return await session.capture_page_overview_artifact(
            page_width=_positive_int(stabilization.get("page_width")),
            page_height=_positive_int(stabilization.get("page_height")),
            coordinate_space=coordinate_space,
            columns=request.params.get("columns"),
            tile_height=_bounded_int(request.params.get("tile_height", request.params.get("tileHeight")), default=1200, minimum=256, maximum=4000),
            max_tiles=_bounded_int(request.params.get("max_tiles", request.params.get("maxTiles")), default=24, minimum=1, maximum=50),
            max_height=_bounded_int(request.params.get("max_height", request.params.get("maxHeight")), default=30000, minimum=256, maximum=100000),
            max_capture_steps=_bounded_int(
                request.params.get("max_scroll_steps", request.params.get("maxScrollSteps")),
                default=80,
                minimum=1,
                maximum=80,
            ),
            prefer_viewport_stitch=bool(stabilization.get("virtualization_suspected")),
            extra={"stabilization": stabilization, "view": request.params.get("view", "contact_sheet")},
        )

    async def _resolve_dom_target(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        *,
        focus: bool = True,
        pointer_input: bool | None = None,
    ) -> dict[str, Any]:
        target_payload = self._semantic_target_payload(request)
        require_click = request.kind in {BrowserActionKind.CLICK, BrowserActionKind.DOUBLE_CLICK}
        # Hover and raw pointer input land at the target's viewport point: scroll it into
        # view and require it to be the element hit there (drag endpoints opt out).
        require_pointer = not require_click and (
            request.kind in _POINTER_TARGET_ACTION_KINDS if pointer_input is None else pointer_input
        )
        if require_click:
            target_payload = {**target_payload, "require_click_actionability": True}
        elif require_pointer:
            target_payload = {**target_payload, "require_pointer_actionability": True}
        elif request.kind is BrowserActionKind.SCROLL_INTO_VIEW:
            target_payload = {**target_payload, "scroll_into_view": True}
        elif request.kind is BrowserActionKind.UPLOAD:
            # A file input is routinely display:none behind a label; upload is the one
            # action allowed to reach it, and only it.
            target_payload = {**target_payload, "upload_target": True}
        hit_test = require_click or require_pointer
        script = build_resolve_browser_target_script(target=target_payload, focus=focus)
        frame_path = _BROWSER_USE_FRAME_PATH.get()
        frame_evaluation = None
        if frame_path:
            frame_evaluation = assess_browser_frame_response(
                await self._frame_execute(session, frame_path, script, hit_test_point=hit_test), frame_path,
            )
            payload = frame_evaluation.result
        else:
            payload = await self._execute_dom_eval(session, script)
        if not isinstance(payload, dict) or not payload.get("ok"):
            error_type = (
                BrowserSnapshotRefStaleError
                if isinstance(payload, dict) and payload.get("error_code") == BrowserSnapshotRefStaleError.error_code
                else BrowserTargetNotActionableError
                if isinstance(payload, dict) and payload.get("error_code") == BrowserTargetNotActionableError.error_code
                else BrowserTargetResolutionError
            )
            error_payload = dict(payload) if isinstance(payload, dict) else None
            if error_type is BrowserSnapshotRefStaleError and error_payload is not None:
                error_payload.setdefault(
                    "recovery",
                    {"next_action": "snapshot_then_retry_with_fresh_ref", "safe_retry": True},
                )
            raise error_type(
                str((payload or {}).get("error") or "Browser target not found"),
                payload=error_payload,
            )
        assert_browser_target_unambiguous(payload, target_payload)
        if request.ref_hint is not None:
            assert_snapshot_ref_identity_current(payload, request.ref_hint)
        if frame_evaluation is not None:
            if hit_test:
                assert_browser_frame_point_actionable(frame_evaluation, payload, action="click" if require_click else "pointer")
            local = frame_evaluation.local_result if isinstance(frame_evaluation.local_result, dict) else {}
            payload = {**payload, "frame": {
                "path": browser_frame_path_payload(frame_path), **frame_evaluation.frame_payload(),
                "point": {"x": local.get("x"), "y": local.get("y")},
            }}
        geometry_error = None if upload_target_waives_geometry(payload) else resolved_target_geometry_error(payload)
        if geometry_error is not None:
            raise BrowserTargetResolutionError(geometry_error, payload=payload)
        return payload

    @staticmethod
    def _normalize_backend_node_id(value: Any) -> int | None:
        if value in (None, ""):
            return None
        try:
            resolved = int(value)
        except (TypeError, ValueError):
            return None
        return resolved if resolved > 0 else None

    @staticmethod
    def _resolved_payload_selector(payload: dict[str, Any]) -> str | None:
        selector = _normalize_text(payload.get("selector") or payload.get("selector_hint"))
        return selector or None

    @staticmethod
    def _resolved_payload_target_label(payload: dict[str, Any]) -> str | None:
        return _normalize_text(payload.get("name") or payload.get("text") or payload.get("selector") or payload.get("tag"))

    @staticmethod
    def _selector_identity_candidates(selector: str | None) -> list[str]:
        selector_text = _normalize_text(selector)
        if selector_text is None:
            return []
        candidates: list[str] = [selector_text]
        if selector_text.startswith("#") and len(selector_text) > 1:
            candidates.append(selector_text[1:])
        for pattern in (r"\[id=[\"']?([^\"'\]]+)", r"\[name=[\"']?([^\"'\]]+)"):
            for match in re.finditer(pattern, selector_text, flags=re.IGNORECASE):
                candidates.append(match.group(1))
        return candidates

    @staticmethod
    def _resolved_payload_identity_candidates(payload: dict[str, Any]) -> list[str]:
        candidates: list[str] = []
        for key in ("id", "element_id", "name", "text", "value", "description"):
            value = _normalize_text(payload.get(key))
            if value is not None:
                candidates.append(value)
        candidates.extend(BrowserUseRuntimeAdapter._selector_identity_candidates(_normalize_text(payload.get("selector"))))
        candidates.extend(BrowserUseRuntimeAdapter._selector_identity_candidates(_normalize_text(payload.get("selector_hint"))))
        tag = _normalize_text(payload.get("tag") or payload.get("tag_name"))
        if not candidates and tag is not None:
            candidates.append(tag)
        deduped: list[str] = []
        seen: set[str] = set()
        for candidate in candidates:
            lowered = candidate.lower()
            if lowered in seen:
                continue
            seen.add(lowered)
            deduped.append(candidate)
        return deduped

    @staticmethod
    def _resolved_payload_matches_probe(payload: dict[str, Any], probe: dict[str, Any]) -> bool:
        expected_role = _normalize_text(payload.get("role"))
        actual_role = _normalize_text(probe.get("active_element_role"))
        actual_label = _normalize_text(probe.get("active_element"))
        if expected_role and actual_role and expected_role != actual_role:
            return False
        if actual_label:
            identity_candidates = BrowserUseRuntimeAdapter._resolved_payload_identity_candidates(payload)
            if identity_candidates:
                lowered_actual = actual_label.lower()
                for expected_label in identity_candidates:
                    lowered_expected = expected_label.lower()
                    if lowered_expected == lowered_actual or lowered_expected in lowered_actual or lowered_actual in lowered_expected:
                        return True
                return False
        return expected_role is not None and actual_role == expected_role

    @staticmethod
    def _supports_text_entry_target(payload: dict[str, Any]) -> bool:
        role = _normalize_text(payload.get("role"))
        tag = _normalize_text(payload.get("tag") or payload.get("tag_name"))
        input_type = _normalize_text(payload.get("input_type"))
        if bool(payload.get("is_text_editable")):
            return True
        if tag == "textarea":
            return True
        if tag == "input":
            return input_type not in {"button", "submit", "reset", "checkbox", "radio", "file", "image", "range", "color", "hidden"}
        return role in {"textbox", "searchbox", "combobox", "spinbutton"}

    @staticmethod
    def _supports_fast_discrete_key(request: BrowserActionRequest) -> bool:
        key = _normalize_text(request.key or request.text)
        if key is None:
            return False
        if len(key) == 1:
            return False
        return key in {
            "ArrowUp",
            "ArrowDown",
            "ArrowLeft",
            "ArrowRight",
            "Enter",
            "Escape",
            "Tab",
            "Backspace",
            "Delete",
            "Home",
            "End",
            "PageUp",
            "PageDown",
            "Space",
        }

    @staticmethod
    def _supports_printable_key(request: BrowserActionRequest) -> bool:
        key = request.key or request.text or ""
        # Control/Alt/Meta chords are shortcuts, not text insertion. Keep Shift
        # in the printable path; route other chords to the native keys command.
        shortcut_mask = BrowserUseRuntimeAdapter._modifier_value(request.modifiers) & 7
        return len(key) == 1 and key.isprintable() and not shortcut_mask

    @staticmethod
    def _modifier_value(modifiers: tuple[str, ...] | list[str]) -> int:
        modifier_map = {"alt": 1, "control": 2, "ctrl": 2, "meta": 4, "shift": 8}
        value = 0
        for modifier in modifiers:
            value |= modifier_map.get(str(modifier).strip().lower(), 0)
        return value

    @staticmethod
    def _modifier_names(mask: int) -> list[str]:
        return [name for name, bit in (("Alt", 1), ("Control", 2), ("Meta", 4), ("Shift", 8)) if mask & bit]

    def _mouse_modifier_params(self, request: BrowserActionRequest) -> dict[str, int]:
        mask = self._modifier_value(request.modifiers)
        return {"modifiers": mask} if mask else {}

    @staticmethod
    def _printable_key_text(request: BrowserActionRequest) -> str:
        key = request.key or request.text or ""
        if not any(str(modifier).strip().lower() == "shift" for modifier in request.modifiers):
            return key
        if key.isalpha():
            return key.upper()
        return {
            "1": "!",
            "2": "@",
            "3": "#",
            "4": "$",
            "5": "%",
            "6": "^",
            "7": "&",
            "8": "*",
            "9": "(",
            "0": ")",
            "-": "_",
            "=": "+",
            "[": "{",
            "]": "}",
            "\\": "|",
            ";": ":",
            "'": '"',
            ",": "<",
            ".": ">",
            "/": "?",
            "`": "~",
        }.get(key, key)

    @staticmethod
    def _printable_key_code(key: str) -> str:
        unshifted = {
            "!": "1",
            "@": "2",
            "#": "3",
            "$": "4",
            "%": "5",
            "^": "6",
            "&": "7",
            "*": "8",
            "(": "9",
            ")": "0",
            "_": "-",
            "+": "=",
            "{": "[",
            "}": "]",
            "|": "\\",
            ":": ";",
            '"': "'",
            "<": ",",
            ">": ".",
            "?": "/",
            "~": "`",
        }.get(key, key)
        if unshifted.isalpha():
            return f"Key{unshifted.upper()}"
        if unshifted.isdigit():
            return f"Digit{unshifted}"
        return {
            " ": "Space",
            "-": "Minus",
            "=": "Equal",
            "[": "BracketLeft",
            "]": "BracketRight",
            "\\": "Backslash",
            ";": "Semicolon",
            "'": "Quote",
            ",": "Comma",
            ".": "Period",
            "/": "Slash",
            "`": "Backquote",
        }.get(unshifted, unshifted)

    @staticmethod
    def _supports_direct_cdp(session: BrowserUseViewportSession) -> bool:
        browser_session = getattr(session, "browser_session", None)
        return callable(getattr(browser_session, "get_or_create_cdp_session", None))

    async def _resolve_live_target(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        *,
        focus: bool,
        source: str,
    ) -> _ResolvedBrowserUseTarget:
        payload = await self._resolve_dom_target(session, request, focus=focus)
        return _ResolvedBrowserUseTarget(
            payload=payload,
            source=source,
            selector=self._resolved_payload_selector(payload),
            backend_node_id=self._normalize_backend_node_id(payload.get("backendNodeId")),
        )

    async def _ensure_focus_for_resolved_target(
        self,
        session: BrowserUseViewportSession,
        resolved_target: _ResolvedBrowserUseTarget,
    ) -> dict[str, Any]:
        initial_probe = await self._read_action_probe(session)
        if self._resolved_payload_matches_probe(resolved_target.payload, initial_probe):
            return {
                "focus_acquired": True,
                "focus_strategy_used": "already_active",
                "target_matched_active_element": True,
                "focus_actual": initial_probe.get("active_element"),
                "focus_actual_role": initial_probe.get("active_element_role"),
            }

        focus_errors: list[str] = []
        strategies: list[str] = []

        if resolved_target.backend_node_id is not None and self._supports_direct_cdp(session):
            try:
                strategies.append("cdp_dom_focus")
                await self._send_cdp(session, "DOM", "focus", {"backendNodeId": resolved_target.backend_node_id})
            except Exception as exc:
                focus_errors.append(f"cdp_dom_focus:{exc}")

        if resolved_target.selector is not None:
            try:
                strategies.append("selector_focus")
                payload = await self._execute_dom_eval(
                    session,
                    (
                        "(() => {"
                        f"const selector = {json.dumps(resolved_target.selector)};"
                        "const el = selector ? document.querySelector(selector) : null;"
                        "if (!(el instanceof Element)) return { ok: false, error: 'Selector focus target not found' };"
                        "el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });"
                        "el.focus?.();"
                        "return { ok: true, active_matched: document.activeElement === el || el.contains(document.activeElement) };"
                        "})();"
                    ),
                )
                if isinstance(payload, dict) and not payload.get("ok"):
                    focus_errors.append(f"selector_focus:{payload.get('error')}")
            except Exception as exc:
                focus_errors.append(f"selector_focus:{exc}")

        probe = await self._read_action_probe(session)
        matched = self._resolved_payload_matches_probe(resolved_target.payload, probe)
        result: dict[str, Any] = {
            "focus_acquired": matched,
            "focus_strategy_used": strategies[-1] if strategies else None,
            "target_matched_active_element": matched,
            "focus_actual": probe.get("active_element"),
            "focus_actual_role": probe.get("active_element_role"),
        }
        if focus_errors:
            result["focus_errors"] = focus_errors
        return result

    async def _focus_page_for_key_action(self, session: BrowserUseViewportSession) -> dict[str, Any]:
        """Report where an untargeted key goes; never move focus or click anything.

        Keys go to the page's current focus, as with Playwright's keyboard and a real
        user. Refocusing an earlier input or clicking a game surface/canvas to "help"
        was a hidden side effect: page shortcuts landed in an old field and a stray
        synthetic click hit the page. A caller that needs a specific element passes
        target/ref (or clicks it first).
        """
        payload = await self._execute_dom_eval(
            session,
            """
(() => {
  const active = document.activeElement;
  const describe = (el) => ({
    tag: el && el.tagName ? String(el.tagName).toLowerCase() : undefined,
    role: el && el.getAttribute ? String(el.getAttribute('role') || '').toLowerCase() || undefined : undefined,
    id: el && el.id ? String(el.id) : undefined,
    name: el && el.getAttribute ? String(el.getAttribute('name') || '').trim() || undefined : undefined,
    class_name: el && typeof el.className === 'string' ? String(el.className).trim() || undefined : undefined,
  });
  const editable = Boolean(
    active instanceof HTMLTextAreaElement ||
    active?.isContentEditable ||
    (active instanceof HTMLInputElement && !['button', 'submit', 'reset', 'checkbox', 'radio', 'file', 'image', 'range', 'color', 'hidden'].includes(String(active.type || '').toLowerCase()))
  );
  const onDocument = !active || active === document.body || active === document.documentElement;
  const info = describe(active);
  return {
    ok: true,
    focused: !onDocument,
    focus_target: onDocument ? undefined : info,
    active_tag: info.tag,
    active_role: info.role,
    active_id: info.id,
    active_editable: editable,
    focus_reason: onDocument ? 'document_focus' : 'current_focus',
  };
})();
""",
        )
        return payload if isinstance(payload, dict) else {"ok": False, "error": "Failed to read browser focus"}

    async def _dispatch_mouse_click(
        self,
        session: BrowserUseViewportSession,
        *,
        x: int,
        y: int,
        button: str = "left",
        double: bool = False,
        click_count: int | None = None,
        modifiers: int = 0,
    ) -> dict[str, Any]:
        click_count = (2 if double else 1) if click_count is None else click_count
        if type(click_count) is not int or not 1 <= click_count <= 3:
            raise ValueError("Browser click_count must be an integer between 1 and 3")
        held = {"modifiers": modifiers} if modifiers else {}
        await self._send_cdp(session, "Input", "dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, **self._held_mouse_move_params(session), **held})
        for count in range(1, click_count + 1):
            await self._send_cdp(session, "Input", "dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": button, "clickCount": count, **held})
            await self._send_cdp(session, "Input", "dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": button, "clickCount": count, **held})
        self._store_mouse_position(session, x, y)
        return {"clicked": True, "x": x, "y": y, "button": button, "click_count": click_count, "execution_mode": "cdp_click",
                **({"modifiers": self._modifier_names(modifiers)} if modifiers else {})}

    async def _aim_click_at_target(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        live_target: _ResolvedBrowserUseTarget,
        *,
        focus: bool,
    ) -> tuple[_ResolvedBrowserUseTarget, dict[str, Any] | None, dict[str, Any] | None]:
        """Bring the pointer to the click point and confirm it still lands on the target.

        services/browser/pointer_aim.py owns the check (a hover menu collapsing under the
        arriving pointer moved the button below, 2026-09-22). Frame targets keep their
        resolve-time hit test. Returns (target, note, failure).
        """
        mask = self._modifier_value(request.modifiers)
        source = live_target.source

        def aim_of(target: _ResolvedBrowserUseTarget) -> tuple[str, int, int] | None:
            token = _normalize_text(target.payload.get("element_token"))
            if not token or _BROWSER_USE_FRAME_PATH.get():
                return None
            return token, int(target.payload.get("x") or 0), int(target.payload.get("y") or 0)

        async def move(x: int, y: int) -> bool:
            await self._send_cdp(session, "Input", "dispatchMouseEvent", {
                "type": "mouseMoved", "x": x, "y": y, **self._held_mouse_move_params(session),
                **({"modifiers": mask} if mask else {}),
            })
            self._store_mouse_position(session, x, y)
            return True

        async def hit(token: str, x: int, y: int) -> Any:
            return await self._execute_dom_eval(session, build_browser_point_hit_script(element_token=token, x=x, y=y))

        return await aim_pointer_at_target(
            live_target,
            aim_of=aim_of,
            move=move,
            hit=hit,
            resolve=lambda: self._resolve_live_target(session, request, focus=focus, source=source),
        )

    async def _insert_text_via_cdp(self, session: BrowserUseViewportSession, text: str) -> dict[str, Any]:
        await self._send_cdp(session, "Input", "insertText", {"text": text})
        return {"inserted_text": text, "execution_mode": "cdp_insert_text"}

    async def _replace_active_text_exact(self, session: BrowserUseViewportSession, text: str) -> dict[str, Any]:
        try:
            payload = await self._execute_dom_eval(
                session,
                f"""
    (() => {{
      const __kait_fill_replace_exact__ = true;
      const expectedValue = {json.dumps(text, ensure_ascii=False)};
      const el = document.activeElement;
      const isInput = el instanceof HTMLInputElement;
      const isTextArea = el instanceof HTMLTextAreaElement;
      const isContentEditable = Boolean(el?.isContentEditable);
      if (!(isInput || isTextArea || isContentEditable)) {{
        return {{ ok: false, verified: false, error: 'active_element_not_text_editable' }};
      }}
      if (el.matches(':disabled') || el.readOnly || el.getAttribute('aria-readonly') === 'true' || el.closest('[aria-disabled="true"], [inert]')) {{
        return {{ ok: false, verified: false, error: 'active_element_not_editable', error_code: 'browser_target_not_editable', side_effect_started: false }};
      }}
      const readValue = () => String(isContentEditable ? (el.textContent ?? '') : (el.value ?? ''));
      const beforeValue = readValue();
      let dispatchMethod = 'dom_exact_value_replace';
      if (isContentEditable) {{
        if (!el.isConnected || document.activeElement !== el) return {{ok:false, side_effect_started:false}};
        const selection = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(el);
        selection.removeAllRanges();
        selection.addRange(range);
        const token = Array.from(window.__KAIT_BROWSER_ELEMENT_TOKENS__?.byToken || []).find(([,node])=>node===el)?.[0];
        return {{ok:true, native_edit_required:true, element_token:token, side_effect_started:false}};
      }} else {{
        const prototype = isTextArea ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const descriptor = Object.getOwnPropertyDescriptor(prototype, 'value');
        if (descriptor && typeof descriptor.set === 'function') descriptor.set.call(el, expectedValue);
        else el.value = expectedValue;
        try {{ el.setSelectionRange(expectedValue.length, expectedValue.length); }} catch (_error) {{}}
      }}
      const inputEvent = typeof InputEvent === 'function'
        ? new InputEvent('input', {{ bubbles: true, composed: true, inputType: 'insertReplacementText', data: expectedValue }})
        : new Event('input', {{ bubbles: true, composed: true }});
      el.dispatchEvent(inputEvent);
      el.dispatchEvent(new Event('change', {{ bubbles: true, composed: true }}));
      const actualValue = readValue();
      return {{
        ok: actualValue === expectedValue,
        expected_value: expectedValue,
        actual_value: actualValue,
        before_value: beforeValue,
        verified: actualValue === expectedValue,
        side_effect_started: true,
        dispatch_completed: true,
        dispatch_method: dispatchMethod,
      }};
    }})()
    """,
            )
        except Exception as exc:
            return {"error": str(exc), "error_code": "browser_fill_unverified",
                    **fill_observation_receipt(text, None, observed=False, dispatched=None)}
        result = payload if isinstance(payload, dict) else {}
        if result.get("native_edit_required"):
            if not self._supports_direct_cdp(session) or not result.get("element_token"):
                return {"error": "Native editing transport or exact editing host unavailable", "error_code": "browser_fill_unverified",
                        **fill_observation_receipt(text, None, observed=False, dispatched=False)}
            try:
                if text:
                    await self._insert_text_via_cdp(session, text)
                else:
                    for event_type in ("keyDown", "keyUp"):
                        await self._send_cdp(session, "Input", "dispatchKeyEvent", {
                            "type": event_type, "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8})
                views = await self._execute_dom_eval(
                    session, build_editable_observation_script(result["element_token"]),
                )
                return {"dispatch_method": "native_contenteditable_fill",
                        **editable_observation_receipt(text, views)}
            except Exception as exc:
                return {"error": str(exc), "error_code": "browser_fill_unverified",
                        **fill_observation_receipt(text, None, observed=False, dispatched=None)}
        expected = _string_or_none(result.get("expected_value"))
        actual = _string_or_none(result.get("actual_value"))
        receipt = fill_observation_receipt(
            text, actual,
            observed="actual_value" in result and expected == text,
            dispatched=result.get("side_effect_started") if isinstance(result.get("side_effect_started"), bool) else (True if "actual_value" in result else None),
        )
        verified = receipt["verification"]["verified"]
        response = {**result, **receipt}
        if not verified:
            response["error"] = _normalize_text(result.get("error")) or "Fill value did not match the requested exact replacement"
        return response

    async def _execute_target_type(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        resolved_target: _ResolvedBrowserUseTarget,
    ) -> dict[str, Any]:
        focus_details = await self._ensure_focus_for_resolved_target(session, resolved_target)
        payload: dict[str, Any] = {**focus_details, "resolved_target": resolved_target.resolved_target_payload(display_snapshot=None)}
        text_value = request.text or ""
        if self._supports_direct_cdp(session):
            if not focus_details.get("focus_acquired"):
                payload["error"] = "Focused target could not be verified before typing"
                return payload
            # Native insertText owns beforeinput/input and cancellation semantics.
            # Do not duplicate them or synthesize an early change event.
            payload.update(await self._insert_text_via_cdp(session, text_value))
        else:
            command_payload = await session.execute_browser_use_command("type", {"text": text_value})
            if isinstance(command_payload, dict):
                payload.update(command_payload)
        return payload

    async def _execute_focus_routed_type(self, session: BrowserUseViewportSession, request: BrowserActionRequest) -> dict[str, Any]:
        """Type into whatever holds keyboard focus; services/browser/typing_route.py owns the route."""
        text = request.text or ""
        if not self._supports_direct_cdp(session):
            command_payload = await session.execute_browser_use_command("type", {"text": text})
            return dict(command_payload) if isinstance(command_payload, dict) else {"typed": text}
        if not text:
            return {"typed": text, "execution_mode": "noop"}
        focus = await self._execute_dom_eval(session, TYPING_FOCUS_SCRIPT)
        route = typing_route_for_focus(focus)
        if route == TYPING_ROUTE_INSERT_TEXT:
            payload = await self._insert_text_via_cdp(session, text)
        else:
            for params in cdp_key_events_for_text(text):
                await self._send_cdp(session, "Input", "dispatchKeyEvent", params)
            payload = {"typed": text, "execution_mode": "cdp_key_events"}
        return {**payload, "typing_route": route, "typing_focus": typing_focus_summary(focus)}

    async def _execute_non_text_target_type(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        resolved_target: _ResolvedBrowserUseTarget,
    ) -> dict[str, Any]:
        """Type into a focusable non-text target (canvas, widget) as key presses.

        A target that cannot take focus leaves focus where it was; when that is a text
        field, typing would fill that field instead, so the action fails before input.
        """
        focus_details = await self._ensure_focus_for_resolved_target(session, resolved_target)
        if not focus_details.get("focus_acquired") and self._supports_direct_cdp(session):
            focus = await self._execute_dom_eval(session, TYPING_FOCUS_SCRIPT)
            if typing_route_for_focus(focus) == TYPING_ROUTE_INSERT_TEXT:
                return {
                    **focus_details,
                    "error": "Target cannot take keyboard focus; the text would go to another text field. Click the target first or type without a target.",
                    "error_code": "browser_target_not_actionable",
                    "reason": "target_not_focusable",
                    "side_effect_started": False,
                    "typing_focus": typing_focus_summary(focus),
                }
        return {**focus_details, **await self._execute_focus_routed_type(session, request)}

    async def _execute_target_fill(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        resolved_target: _ResolvedBrowserUseTarget,
    ) -> dict[str, Any]:
        focus_details = await self._ensure_focus_for_resolved_target(session, resolved_target)
        payload: dict[str, Any] = {**focus_details, "resolved_target": resolved_target.resolved_target_payload(display_snapshot=None)}
        if not focus_details.get("focus_acquired"):
            payload["error"] = "Focused target could not be verified before filling"
            return payload
        payload.update(await self._replace_active_text_exact(session, request.text or ""))
        return payload

    async def _execute_printable_press_key(self, session: BrowserUseViewportSession, request: BrowserActionRequest) -> dict[str, Any]:
        text = self._printable_key_text(request)
        repeat_count = self._repeat_count(request)
        inserted_text = text * repeat_count
        before = await self._read_action_probe(session)
        before_value = _string_or_none(before.get("active_element_value"))
        selection_start = before.get("selection_start")
        selection_end = before.get("selection_end")
        expected_value = None
        if before_value is not None:
            start = int(selection_start) if isinstance(selection_start, int) else len(before_value)
            end = int(selection_end) if isinstance(selection_end, int) else start
            start = max(0, min(start, len(before_value)))
            end = max(start, min(end, len(before_value)))
            expected_value = before_value[:start] + inserted_text + before_value[end:]

        modifier_value = self._modifier_value(request.modifiers)
        code = self._printable_key_code(text)
        base_params: dict[str, Any] = {"key": text, "code": code}
        if modifier_value:
            base_params["modifiers"] = modifier_value
        for _ in range(repeat_count):
            await self._send_cdp(session, "Input", "dispatchKeyEvent", {"type": "keyDown", **base_params})
            await self._send_cdp(
                session,
                "Input",
                "dispatchKeyEvent",
                {"type": "char", **base_params, "text": text, "unmodifiedText": request.key or request.text or text},
            )
            await self._send_cdp(session, "Input", "dispatchKeyEvent", {"type": "keyUp", **base_params})

        after = await self._read_action_probe(session)
        actual_value = _string_or_none(after.get("active_element_value"))
        verification_applicable = expected_value is not None
        verified = actual_value == expected_value if verification_applicable else None
        text_verification: dict[str, Any] = {
            "verified": verified,
            "expected": expected_value,
            "actual": actual_value,
            "inserted_text": inserted_text,
        }
        if not verification_applicable:
            text_verification["applicable"] = False
        payload: dict[str, Any] = {
            "sent": request.key or request.text or "",
            "repeat": repeat_count,
            "inserted_text": inserted_text,
            "execution_mode": "cdp_printable_key",
            "code": code,
            "text_verification": text_verification,
        }
        if verification_applicable and not verified:
            payload["error"] = "Printable key input did not produce the expected editable value"
        return payload

    async def _execute_fast_press_key(self, session: BrowserUseViewportSession, request: BrowserActionRequest) -> dict[str, Any]:
        browser_use_utils = _current_import_browser_use_module()("browser_use.actor.utils")
        get_key_info = getattr(browser_use_utils, "get_key_info")
        key = request.key or request.text or ""
        repeat_count = self._repeat_count(request)
        code, vk_code = get_key_info(key)
        # The DOM key of the Space key is " " (KeyboardEvent.key), not its code name.
        dom_key = " " if key == "Space" else key
        params: dict[str, Any] = {"type": "keyDown", "key": dom_key, "code": code}
        if vk_code is not None:
            params["windowsVirtualKeyCode"] = vk_code
        modifier_value = self._modifier_value(request.modifiers)
        if modifier_value:
            params["modifiers"] = modifier_value
        key_up_params = {**params, "type": "keyUp"}
        if key in {"Enter", "Space"} and not (modifier_value & (1 | 2 | 4)):
            # Let Chromium generate keypress/default editing from keyDown, so page
            # preventDefault still works. A separate char/insertText bypasses it.
            text = "\r" if key == "Enter" else " "
            params.update(text=text, unmodifiedText=text)
        for _ in range(repeat_count):
            await self._send_cdp(session, "Input", "dispatchKeyEvent", params)
            await self._send_cdp(session, "Input", "dispatchKeyEvent", key_up_params)
        return {"sent": key, "repeat": repeat_count, "execution_mode": "cdp_fast_path", "code": code}

    def _action_settle_runtime(self, session: BrowserUseViewportSession) -> browser_use_action_settle.ActionSettleRuntime:
        return browser_use_action_settle.ActionSettleRuntime(
            read_probe=lambda: self._read_action_probe(session),
            apply_probe=lambda probe: self._apply_action_probe(session, probe),
            read_timeout=lambda: self._ACTION_SETTLE_TIMEOUT_SECONDS,
            read_interval=lambda: self._ACTION_SETTLE_INTERVAL_SECONDS,
        )

    async def _execute_target_select(self, session: BrowserUseViewportSession, request: BrowserActionRequest) -> dict[str, Any]:
        from kait_os_main.services.browser.form_controls import build_select_script

        target = await self._resolve_dom_target(session, request, focus=False)
        payload = await self._execute_dom_eval(session, build_select_script(target.get("element_token"), request.values))
        payload = payload if isinstance(payload, dict) else {"ok": False, "error": "Invalid select verification"}
        return {**payload, "success": payload.get("ok") is True,
                "resolved_target": build_resolved_target(target, source="snapshot_ref" if request.ref_hint is not None else "semantic").to_dict()}


    @staticmethod
    def _target_unavailable(exc: ValueError, target_id: str | None) -> BrowserTargetUnavailableError:
        """Browser-Use signals a detached target/failed focus recovery with ValueError."""
        return BrowserTargetUnavailableError(
            f"The browser tab is not attachable right now: {exc}",
            payload={
                "error_code": BrowserTargetUnavailableError.error_code,
                "target_id": target_id,
                "side_effect_started": False,
                "recovery": {"safe_retry": True, "hint": "Re-read tabs and retry; the tab may have closed."},
            },
        )

    async def _focused_cdp_session(self, session: BrowserUseViewportSession) -> Any:
        browser_session = session.browser_session
        target_id = _EXPLICIT_BROWSER_USE_TARGET.get() or getattr(browser_session, "agent_focus_target_id", None)
        try:
            if target_id:
                return await browser_session.get_or_create_cdp_session(target_id, focus=False)
            return await browser_session.get_or_create_cdp_session()
        except ValueError as exc:
            raise self._target_unavailable(exc, _normalize_text(target_id)) from exc

    async def _target_cdp_session(
        self,
        session: BrowserUseViewportSession,
        target_id: str | None,
    ) -> Any:
        if target_id:
            try:
                return await session.browser_session.get_or_create_cdp_session(target_id, focus=False)
            except ValueError as exc:
                raise self._target_unavailable(exc, target_id) from exc
        return await self._focused_cdp_session(session)

    @staticmethod
    def _background_target_id(session: BrowserUseViewportSession) -> str | None:
        """The explicit tab when it is not the focused one; None for normal commands."""
        explicit = _EXPLICIT_BROWSER_USE_TARGET.get()
        if explicit is None:
            return None
        try:
            focused = _normalize_text(getattr(session.browser_session, "agent_focus_target_id", None))
        except RuntimeError:
            focused = None
        return explicit if explicit != focused else None

    @asynccontextmanager
    async def explicit_target_scope(
        self,
        session: BaseViewportSession,
        target_id: str | None,
        target_generation: int | None,
        policy: BrowserPolicyContract,
    ) -> AsyncIterator[None]:
        del policy
        if target_id is None:
            yield
            return
        assert isinstance(session, BrowserUseViewportSession)
        if target_generation is None:
            raise BrowserTargetGenerationRequiredError(
                "Explicit target_id requires target_generation from tabs",
                payload={"target_id": target_id, "side_effect_started": False},
            )
        _tabs, generations = await _enumerate_browser_use_targets(session)
        current_generation = generations.get(target_id)
        if current_generation is None:
            raise BrowserTargetResolutionError(
                f"Browser target is not present in the latest complete enumeration: {target_id}",
                payload={"error_code": "browser_target_not_found", "target_id": target_id, "side_effect_started": False},
            )
        if current_generation != target_generation:
            raise BrowserTargetResolutionError(
                f"Browser target generation is stale for {target_id}: requested {target_generation}, current {current_generation}.",
                payload={"error_code": "browser_target_stale", "target_id": target_id, "side_effect_started": False},
            )
        token = _EXPLICIT_BROWSER_USE_TARGET.set(target_id)
        try:
            yield
        finally:
            _EXPLICIT_BROWSER_USE_TARGET.reset(token)

    async def _background_page_state(self, session: BrowserUseViewportSession) -> dict[str, Any]:
        payload = await self._execute_runtime_expression(
            session,
            "({url: location.href, title: document.title, ready_state: document.readyState})",
            user_gesture=False,
        )
        payload = payload if isinstance(payload, dict) else {}
        return {
            "url": _normalize_text(payload.get("url")),
            "title": _normalize_text(payload.get("title")),
            "ready_state": _normalize_text(payload.get("ready_state")),
        }

    async def _wait_for_target_load(
        self,
        session: BrowserUseViewportSession,
        *,
        previous_url: str | None,
        timeout_seconds: float,
        ready_states: tuple[str, ...] = ("complete",),
    ) -> dict[str, Any]:
        """Poll the exact tab until its document reaches one of ready_states.

        Each probe is bounded by the time that is left: Runtime.evaluate blocks
        while a navigation is committing, and an unbounded probe would sail past
        the deadline the caller budgeted for.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds
        state: dict[str, Any] = {}
        # Give the navigation a chance to replace the previous document first.
        await asyncio.sleep(0.05)
        while True:
            remaining = max(deadline - loop.time(), 0.1)
            try:
                state = await asyncio.wait_for(self._background_page_state(session), remaining)
            except TimeoutError:
                logger.debug("Exact-tab load probe exceeded its remaining budget", exc_info=True)
                state = {}
            except Exception:
                logger.debug("Exact-tab load probe failed", exc_info=True)
                state = {}
            if state.get("ready_state") in ready_states and (previous_url is None or state.get("url")):
                return state
            if loop.time() >= deadline:
                return {**state, "load_timed_out": True}
            await asyncio.sleep(0.1)

    async def _navigate_background_target(self, session: BrowserUseViewportSession, url: str, timeout_ms: int | None) -> dict[str, Any]:
        cdp = await self._focused_cdp_session(session)
        result = await cdp.cdp_client.send.Page.navigate(params={"url": url}, session_id=cdp.session_id)
        error_text = _normalize_text(result.get("errorText")) if isinstance(result, dict) else None
        if error_text:
            raise RuntimeError(f"Background tab navigation failed: {error_text}")
        timeout_seconds = (timeout_ms / 1000) if timeout_ms else _BACKGROUND_NAVIGATION_TIMEOUT_SECONDS
        state = await self._wait_for_target_load(session, previous_url=None, timeout_seconds=timeout_seconds)
        return {
            "url": state.get("url") or url,
            "current_url": state.get("url"),
            "title": state.get("title"),
            "target_id": _EXPLICIT_BROWSER_USE_TARGET.get(),
            "background_target": True,
            "method": "cdp.Page.navigate",
            **({"load_timed_out": True} if state.get("load_timed_out") else {}),
        }

    async def _cdp_history_action(
        self, session: BrowserUseViewportSession, request: BrowserActionRequest, policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        """reload/back/forward on the exact tab through its pooled CDP session.

        This is what Playwright, Puppeteer and Chrome DevTools do: Page.reload, and
        Page.getNavigationHistory + Page.navigateToHistoryEntry. Browser-Use's actor
        Page attaches a fresh CDP session per call instead, which silently resets
        every console/network observation bound to the previous one.
        """
        cdp = await self._focused_cdp_session(session)
        send = cdp.cdp_client.send.Page
        scope = {"background_target": True} if self._background_target_id(session) is not None else {}
        before = await self._background_page_state(session)
        runtime = self._navigation_guard_runtime(session)
        guard = await browser_use_navigation_guard.install_navigation_route_guard(
            runtime, policy, target_id=getattr(cdp, 'target_id', None),
        )
        if not guard.get('installed') or guard.get('session_id') != cdp.session_id:
            return {'success': False, 'error_code': 'browser_navigation_guard_unavailable',
                    'error': 'No active request guard on this tab', 'side_effect_started': False}

        def check_destination(url: str | None, *, history_landing: bool = False) -> None:
            current = browser_use_navigation_guard.connection_scope(runtime, cdp.session_id)
            if history_landing and not current.allows_local_url(url):
                # A history entry is a destination the caller asked for earlier, so
                # entering it again is not a new grant: only reach this session
                # already established explicitly may be re-armed.
                remembered = browser_use_navigation_guard.history_scope_for(runtime, cdp.session_id, url)
                if remembered is not None:
                    browser_use_navigation_guard.rearm_history_scope(runtime, cdp.session_id, remembered)
                    current = remembered
            assert_browser_navigation_allowed(url, policy, allow_local_targets=current.allows_local_url(url))
            browser_use_navigation_guard.narrow_for_document(runtime, cdp.session_id, url)

        if request.kind is BrowserActionKind.RELOAD:
            check_destination(_normalize_text(before.get('url')))
            await send.reload(params={}, session_id=cdp.session_id)
            method = "cdp.Page.reload"
        else:
            history = await send.getNavigationHistory(params={}, session_id=cdp.session_id)
            entries = list(history.get("entries") or []) if isinstance(history, dict) else []
            index = int(history.get("currentIndex") or 0) if isinstance(history, dict) else 0
            next_index = index - 1 if request.kind is BrowserActionKind.GO_BACK else index + 1
            if not 0 <= next_index < len(entries):
                return {"success": False, "error": "No history entry in that direction", "error_code": "browser_history_unavailable",
                        "side_effect_started": False, "recovery": {"safe_retry": False},
                        "requested_from_url": before.get("url"), **scope}
            entry_url = entries[next_index].get("url") if isinstance(entries[next_index], dict) else None
            check_destination(_normalize_text(entry_url), history_landing=True)
            await send.navigateToHistoryEntry(params={"entryId": entries[next_index]["id"]}, session_id=cdp.session_id)
            method = "cdp.Page.navigateToHistoryEntry"
        state = await self._wait_for_target_load(
            session, previous_url=before.get("url"), timeout_seconds=_BACKGROUND_NAVIGATION_TIMEOUT_SECONDS,
        )
        browser_use_navigation_guard.narrow_for_document(runtime, cdp.session_id, _normalize_text(state.get('url')))
        return {"success": True, "method": method, "requested_from_url": before.get("url"), "url": state.get("url"),
                "current_url": state.get("url"), "title": state.get("title"), **scope,
                '_local_history_target': browser_use_navigation_guard.connection_scope(
                    runtime, cdp.session_id).allows_local_url(_normalize_text(state.get('url'))),
                **({"load_timed_out": True} if state.get("load_timed_out") else {})}

    async def _background_screenshot_artifact(
        self,
        session: BrowserUseViewportSession,
        *,
        resize_to_coordinate_space: bool,
        capture_timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        import base64

        from kait_os_main.services.browser.runtime_artifacts import materialize_browser_screenshot_bytes
        from kait_os_main.core.viewport.slots.browser_use.session_contracts import browser_screenshot_coordinate_space

        cdp = await self._focused_cdp_session(session)
        attempts = BROWSER_SCREENSHOT_CAPTURE_ATTEMPTS
        emulation = None
        if self._is_owner_chrome(session):
            # Decision D10: a background tab of the KAIT group renders once its page session has
            # focus emulation. Any other tab of the owner's browser is never emulated.
            emulation = await session_focus.ensure_focus_emulation(session, cdp)
            attempts = emulation.capture_attempts(attempts)
        pump = session_focus.frame_pump_for(session, cdp, emulation)
        probe = await self._read_action_probe(session)

        async def _capture_background_png() -> bytes | None:
            result = await cdp.cdp_client.send.Page.captureScreenshot(
                params={"format": "png", "captureBeyondViewport": False},
                session_id=cdp.session_id,
            )
            data = result.get("data") if isinstance(result, dict) else None
            if not isinstance(data, str) or not data:
                return None
            return base64.b64decode(data, validate=True)

        # A background tab is exactly the tab the browser may not be drawing, so this
        # capture needs its own budget: without one it eats the whole action timeout
        # and the caller only ever learns "browser_screenshot_timeout".
        capture_budget_ms = resolve_browser_screenshot_capture_timeout_ms(capture_timeout_ms)
        if pump is not None:
            await pump.start()  # before the first attempt, as in the session capture (session_focus)
        try:
            image_bytes, capture_attempts = await run_bounded_screenshot_capture(
                _capture_background_png, capture_timeout_ms=capture_budget_ms, attempts=attempts,
            )
        finally:
            if pump is not None:
                await pump.stop()
        if image_bytes is None:
            if screenshot_capture_starved_of_frames(capture_attempts):
                raise BrowserScreenshotFrameTimeoutError(
                    "The browser delivered no frame for this background tab inside the capture budget",
                    capture_timeout_ms=capture_budget_ms,
                    attempts=capture_attempts,
                    **session_focus.frame_timeout_details(emulation, pump),
                )
            raise RuntimeError("Background tab screenshot returned no image data")
        coordinate_state = {
            "current_url": probe.get("url"),
            "current_title": probe.get("title"),
            "current_target_id": probe.get("target_id"),
            **{key: probe.get(key) for key in ("viewport_width", "viewport_height", "page_width", "page_height", "scroll_x", "scroll_y", "device_scale_factor")},
        }
        payload = dict(materialize_browser_screenshot_bytes(
            session_id=session.session_id,
            image_bytes=image_bytes,
            source="browser_use",
            url=probe.get("url"),
            title=probe.get("title"),
            coordinate_space=browser_screenshot_coordinate_space(coordinate_state),
            resize_to_coordinate_space=resize_to_coordinate_space,
        ))
        payload["background_target"] = True
        payload["target_id"] = _EXPLICIT_BROWSER_USE_TARGET.get()
        if pump is not None and pump.state != "stopped":
            payload["frame_pump"] = pump.report()  # the pump did not run as planned: say so
        return payload

    @staticmethod
    async def _observe_document_visibility(cdp_session: Any) -> tuple[str | None, str | None]:
        try:
            observation = await asyncio.wait_for(
                cdp_session.cdp_client.send.Runtime.evaluate(
                    params={
                        "expression": "document.visibilityState",
                        "returnByValue": True,
                        "userGesture": False,
                        "throwOnSideEffect": True,
                        "timeout": 750,
                    },
                    session_id=cdp_session.session_id,
                ),
                # CDP's 750ms is the browser execution window, not the
                # round-trip deadline. Preserve a bounded 250ms response margin
                # rather than cancelling a valid response at the same instant.
                timeout=1.0,
            )
        except Exception as exc:
            return None, type(exc).__name__
        if isinstance(observation, dict) and not observation.get("exceptionDetails"):
            remote = observation.get("result")
            return (remote.get("value") if isinstance(remote, dict) else None), None
        return None, None

    def _owns_ephemeral_runtime(self, session: BrowserUseViewportSession) -> bool:
        """A disposable browser KAIT launched: every page of it may get focus emulation."""
        del self
        return session_focus.owns_ephemeral_browser(session)

    async def _enable_focus_emulation_once(self, session: BrowserUseViewportSession, cdp_session: Any) -> str | None:
        """Playwright's crPage default, once per page session; the caller decided it is allowed.

        Returns why the browser did not accept it, or None. Owner: ``session_focus``.
        """
        del self
        return (await session_focus.enable_focus_emulation_once(session, cdp_session)).reason

    async def _observe_render_state(
        self, session: BrowserUseViewportSession, cdp_session: Any,
    ) -> tuple[str | None, str | None, int, session_focus.FocusEmulationOutcome]:
        """Visibility of the exact page session, how long observing took, and focus emulation.

        Focus emulation comes first and once per page session wherever its scope allows it:
        every page of a disposable browser KAIT owns, and in the owner's browser only tabs of
        the KAIT tab group (decision D10). A page that only needed it is then already
        ``visible`` when it is observed.
        """
        loop = asyncio.get_running_loop()
        started = loop.time()
        emulation = await session_focus.ensure_focus_emulation(session, cdp_session)
        visibility, observe_reason = await self._observe_document_visibility(cdp_session)
        latency_ms = int((loop.time() - started) * 1000)
        failed = emulation.reason if emulation.attempted_and_failed else None
        if visibility == "hidden":
            # Outside the emulated scopes nothing was tried: the owner's own tab stays as it is.
            return visibility, (failed or ("hidden_after_focus_emulation" if emulation.enabled else "hidden_document")), latency_ms, emulation
        return visibility, (observe_reason or failed), latency_ms, emulation

    def _hidden_target_recovery(self, session: BrowserUseViewportSession, *, outside_kait_window: bool = False) -> dict[str, object]:
        user_chrome = self._is_owner_chrome(session)
        owner_browser = self._owner_browser_name(session)
        if user_chrome and outside_kait_window:
            # A pop-up window a KAIT tab opened: never emulated (decision D10).
            return session_focus.outside_kait_window_recovery(owner_browser)
        return {
            "next_action": "tab_select",
            "safe_retry": True,
            "requires_owner_attention": user_chrome,
            "hint": (
                "This tab is not being drawn, so the browser delivers pointer input slowly or not at all. "
                "Select it with tab_select first"
                + (
                    # user_chrome: activating a tab only changes the KAIT window's tab strip; KAIT
                    # never raises, restores or focuses a window of the owner's browser.
                    f" (it becomes the front tab of the KAIT window in the owner's {owner_browser}; if it already "
                    "is, that window is covered or minimized and only the owner can show it)"
                    if user_chrome
                    else ""
                )
                + ". Keyboard, evaluate, navigate and snapshot still work on a hidden tab."
                # Edge puts background tabs to sleep by default; selecting the tab wakes it.
                + (" Edge may have put this tab to sleep; selecting it wakes it." if owner_browser == "Edge" else "")
            ),
        }

    async def _ensure_pointer_target_renders(self, session: BrowserUseViewportSession, cdp_session: Any) -> None:
        """Observe whether the page is being drawn before pointer input is sent.

        A minimized or covered window renders no frames: mouse commands stall without an
        ACK or are dropped, while keys still arrive (measured 2026-09-18).  For a browser
        KAIT owns, focus emulation - Playwright's Chromium default - keeps the page
        rendering without restoring or activating the window.  In the owner's own browser
        only tabs of the KAIT tab group get the same (decision D10); every other tab of the
        owner's keeps decision D5: the real (slow) input is still sent, and the result says
        the tab was hidden and how long observing it took.
        """
        if not session._resolved_headed() or session.resolved_runtime_mode() is not BrowserRuntimeMode.EPHEMERAL:
            if self._is_owner_chrome(session):
                await self._report_owner_chrome_visibility(session, cdp_session)
            return
        if self._background_target_id(session) is not None:
            # An explicit background tab of a shown window keeps rendering; input reaches it.
            await self._enable_focus_emulation_once(session, cdp_session)
            return
        visibility, reason, _latency_ms, _emulation = await self._observe_render_state(session, cdp_session)
        if visibility == "visible":
            return
        hidden = visibility == "hidden"
        raise _BrowserPointerPreflightError({
            "error_code": "browser_pointer_target_hidden" if hidden else "browser_pointer_visibility_unavailable",
            "visibility_state": "hidden" if hidden else "unknown",
            "input_dispatch": "not_sent",
            "input_dispatch_scope": "current_cdp_command",
            "target_id": getattr(cdp_session, "target_id", None),
            "cdp_session_id": cdp_session.session_id,
            "reason": reason or ("hidden_document" if hidden else "invalid_visibility_observation"),
            "retry_hint": (
                "This page is hidden; observe fresh state before deciding whether its window needs attention."
                if hidden else
                "Visibility was not observed; this does not prove disconnection or a hidden window. Use snapshot/evaluate to inspect state before retrying."
            ),
            # This is one command's preflight, not proof that an earlier command
            # in a compound click had no effect. Never recommend a blind repeat.
            "recovery": {"next_action": "observe_state_then_retry", "safe_retry": False,
                         "requires_owner_attention": False},
        })

    async def _report_owner_chrome_visibility(self, session: BrowserUseViewportSession, cdp_session: Any) -> None:
        """The owner's browser: a KAIT-group tab gets focus emulation first (decision D10).

        A tab that is still hidden after that - one outside the KAIT group, or a group tab
        whose focus emulation the browser refused - keeps decision D5: it still gets real
        input, and the result says it was hidden and why.
        """
        visibility, reason, latency_ms, emulation = await self._observe_render_state(session, cdp_session)
        if visibility == "visible" and emulation.first_frame_missing:
            # Emulated, but the page did not draw in time: the input may not land (session_focus).
            visibility, reason = None, f"first_frame_{emulation.first_frame}"
        if visibility == "visible":
            return
        target_id = getattr(cdp_session, "target_id", None)
        if visibility != "hidden" and session_focus.is_emulated_kait_group_tab(emulation):
            # Kept rendering, drawing unconfirmed: selecting the tab is not the fix, a blind repeat is not safe.
            recovery = session_focus.unconfirmed_draw_recovery()
        else:
            recovery = self._hidden_target_recovery(
                session, outside_kait_window=session_focus.is_outside_kait_window(session, target_id),
            )
        session._pointer_visibility_report = {
            "visibility_state": "hidden" if visibility == "hidden" else "unknown",
            "input_latency_ms": latency_ms,
            "reason": reason or ("hidden_document" if visibility == "hidden" else "invalid_visibility_observation"),
            "focus_emulation": emulation.report(),
            "recovery": recovery,
        }

    async def _screenshot_frame_timeout_result(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        starved: BrowserScreenshotFrameTimeoutError,
        *,
        background_target_id: str | None,
    ) -> BrowserActionResult:
        """Answer a capture the browser never drew, inside the action budget.

        The alternative is what the 2026-09-23 live defect did: burn the whole
        screenshot timeout in the authority and report ``browser_screenshot_timeout``
        with ``discover_then_retry_once`` - a bare deadline plus the wrong advice.
        """
        visibility: str | None = None
        observation_reason: str | None = None
        try:
            cdp_session = await self._focused_cdp_session(session)
        except Exception as exc:
            # Naming the visibility only sharpens an answer we already have. A runtime
            # that cannot be observed must still receive that answer, so the reason is
            # reported rather than raised over the capture failure it describes.
            observation_reason = f"visibility_unobservable:{type(exc).__name__}"
        else:
            visibility, observation_reason = await self._observe_document_visibility(cdp_session)
        payload: dict[str, Any] = {
            "error_code": starved.error_code,
            "side_effect_started": starved.side_effect_started,
            "visibility_state": visibility or "unknown",
            "reason": observation_reason or "no_frame_within_capture_budget",
            "capture": {
                "timeout_ms": starved.capture_timeout_ms,
                "attempts": starved.attempts,
            },
            "recovery": starved.recovery,
        }
        for key in ("focus_emulation", "frame_pump"):  # decision D10 (session_focus.frame_timeout_details)
            if getattr(starved, key, None):
                payload[key] = getattr(starved, key)
        if background_target_id is not None:
            payload["target_id"] = background_target_id
            payload["background_target"] = True
        return BrowserActionResult(kind=request.kind, success=False, payload=payload, error=str(starved))

    async def _ensure_capture_target_renders(self, session: BrowserUseViewportSession, cdp_session: Any) -> None:
        """A capture of a tab the browser is not drawing never completes: fail fast.

        Measured 2026-09-23 against the owner's Chrome: ``Page.captureScreenshot`` of a
        hidden shared tab had still not returned after 25 seconds. A tab of the KAIT group
        gets focus emulation first (decision D10) and is then drawn.
        """
        if self._owns_ephemeral_runtime(session):
            await self._enable_focus_emulation_once(session, cdp_session)
            return
        if not self._is_owner_chrome(session):
            return
        visibility, reason, latency_ms, emulation = await self._observe_render_state(session, cdp_session)
        if visibility != "hidden":
            return
        target_id = getattr(cdp_session, "target_id", None)
        raise _BrowserPointerPreflightError({
            "error_code": "browser_screenshot_target_hidden",
            "visibility_state": "hidden",
            "input_latency_ms": latency_ms,
            "target_id": target_id,
            "cdp_session_id": cdp_session.session_id,
            "reason": reason or "tab_not_visible_in_unowned_browser",
            "side_effect_started": False,
            "focus_emulation": emulation.report(),
            "recovery": self._hidden_target_recovery(
                session, outside_kait_window=session_focus.is_outside_kait_window(session, target_id),
            ),
            "retry_hint": (
                f"The owner's {self._owner_browser_name(session)} is not drawing this tab, so it cannot be "
                "captured. Select it first."
            ),
        })

    async def _send_cdp(
        self,
        session: BrowserUseViewportSession,
        domain: str,
        method: str,
        params: dict[str, Any] | None = None,
    ) -> Any:
        cdp_session = await self._focused_cdp_session(session)
        payload = dict(params or {})
        if domain == "Input" and method == "dispatchMouseEvent" and payload.get("type") in {"mouseMoved", "mousePressed", "mouseWheel"}:
            await self._ensure_pointer_target_renders(session, cdp_session)
        # Release must remain possible even if the window became hidden mid-click.
        sender = getattr(getattr(cdp_session.cdp_client.send, domain), method)
        return await sender(params=payload, session_id=cdp_session.session_id)

    def _observation_errors(self, session: BrowserUseViewportSession) -> dict[str, str]:
        errors = getattr(session, "_browser_observation_errors", None)
        if not isinstance(errors, dict):
            errors = {}
            session._browser_observation_errors = errors
        return errors

    @staticmethod
    def _emulation_baseline(browser_session: object) -> dict[str, object] | None:
        """What ``emulate(reset=true)`` has to put back.

        Browser-Use only forces a viewport of its own in viewport mode (headless);
        a headed browser has no library-imposed size, so there is nothing to
        restore and inventing one would resize the owner's window on reset.
        """
        profile = getattr(browser_session, "browser_profile", None)
        if profile is None or bool(getattr(profile, "no_viewport", False)):
            return None
        viewport = getattr(profile, "viewport", None)
        baseline: dict[str, object] = {}
        if isinstance(viewport, dict) and viewport.get("width") and viewport.get("height"):
            baseline["viewport"] = {
                "width": int(viewport["width"]),
                "height": int(viewport["height"]),
                "device_scale_factor": float(getattr(profile, "device_scale_factor", None) or 1),
                "mobile": False,
            }
        user_agent = getattr(profile, "user_agent", None)
        if isinstance(user_agent, str) and user_agent.strip():
            baseline["user_agent"] = user_agent
        return baseline or None

    async def _resolve_observation(
        self,
        session: BrowserUseViewportSession,
        cdp: Any,
        target_id: str,
        *,
        consume_restart: bool = True,
    ) -> tuple[Any, browser_use_observation.ObservationRestart | None]:
        from kait_os_main.services.browser.runtime_adapters.browser_use_features import BrowserUseFeatures

        browser = session.browser_session
        baseline = self._emulation_baseline(browser)
        # Decision D7: the whole device bundle is for KAIT's own disposable
        # browser; a user_chrome or attached session keeps the owner's identity.
        mobile_bundle = self._owns_ephemeral_runtime(session)
        return browser_use_observation.resolve_observation(
            session=session,
            browser_session=browser,
            target_id=target_id,
            cdp_client=cdp.cdp_client,
            consume_restart=consume_restart,
            build=lambda: BrowserUseFeatures(
                cdp.cdp_client, session_id=cdp.session_id, target_id=target_id,
                is_current=lambda: getattr(session, "_session_info", None) is not None and session.browser_session is browser,
                baseline=baseline, mobile_bundle=mobile_bundle,
            ),
        )

    async def _automation_feature(self, session: BrowserUseViewportSession, command: str, params: dict[str, Any]) -> dict[str, Any]:
        from kait_os_main.services.browser.runtime_adapters.browser_use_features import dispatch_browser_use_feature
        cdp = await self._focused_cdp_session(session)
        target_id = _normalize_text(getattr(cdp, "target_id", None)) or _normalize_text(getattr(session.browser_session, "agent_focus_target_id", None))
        if not target_id:
            return {"success": False, "error_code": "browser_target_unavailable", "error": "An exact current target is required for browser diagnostics"}
        features, restart = await self._resolve_observation(session, cdp, target_id)
        feature_params = {key: value for key, value in params.items() if key not in {"target_id", "targetId", "target_generation", "targetGeneration"}}
        result = await dispatch_browser_use_feature(features, command, feature_params)
        errors = self._observation_errors(session)
        if features.observing:
            errors.pop(target_id, None)
        elif errors.get(target_id):
            result = {**result, "automatic_observation_error": errors[target_id]}
        return {**result, **restart.to_payload()} if restart is not None else result

    def _observation_tasks(self, session: BrowserUseViewportSession) -> dict[str, Any]:
        tasks = getattr(session, "_browser_observation_tasks", None)
        if not isinstance(tasks, dict):
            tasks = {}
            session._browser_observation_tasks = tasks
        return tasks

    async def _start_target_observation(self, session: BrowserUseViewportSession, features: Any, target_id: str) -> None:
        errors = self._observation_errors(session)
        try:
            ready = await features.start()
        except Exception as exc:
            errors[target_id] = str(exc)
            logger.debug("Automatic console/network observation failed to start for %s", target_id, exc_info=True)
            return
        if ready.get("success"):
            errors.pop(target_id, None)
            return
        errors[target_id] = str(ready.get("error_code") or ready.get("error") or "browser_feature_unavailable")

    async def _ensure_target_observation(self, session: BrowserUseViewportSession, target_id: str | None = None) -> None:
        """Attach console/network observation to this tab without holding the action.

        Owner decision D2: only KAIT's own disposable browser does this. The start
        runs as a background task, so a slow Runtime.enable/Network.enable cannot be
        charged to the action's budget and a cancelled start cannot poison the
        observation. A failure is reported on the next console/network answer.
        """
        try:
            if not browser_use_observation.automatic_observation_enabled(session) or not self._supports_direct_cdp(session):
                return
            exact_target = _normalize_text(target_id) or _normalize_text(
                _EXPLICIT_BROWSER_USE_TARGET.get() or getattr(session.browser_session, "agent_focus_target_id", None)
            )
        except RuntimeError:
            # A session double or a stopped session has no runtime to observe.
            return
        if exact_target is None:
            return
        cached = browser_use_observation.observation_cache(session).get(exact_target)
        if cached is not None and cached.observing:
            return
        tasks = self._observation_tasks(session)
        pending = tasks.get(exact_target)
        if pending is not None and not pending.done():
            return
        try:
            cdp = await self._target_cdp_session(session, exact_target)
            features, _restart = await self._resolve_observation(session, cdp, exact_target, consume_restart=False)
        except Exception:
            logger.debug("Automatic observation could not bind target %s", exact_target, exc_info=True)
            return
        if features.observing:
            return
        task = asyncio.get_running_loop().create_task(self._start_target_observation(session, features, exact_target))
        tasks[exact_target] = task
        await asyncio.wait({task}, timeout=self._AUTOMATIC_OBSERVATION_WAIT_SECONDS)

    async def _send_root_browser_cdp(
        self,
        session: BrowserUseViewportSession,
        method: str,
        params: dict[str, Any] | None = None,
    ) -> Any:
        browser_session = session.browser_session
        cdp_client = None
        try:
            cdp_client = getattr(browser_session, "cdp_client", None)
        except Exception:
            cdp_client = None
        if cdp_client is None:
            cdp_client = getattr(browser_session, "_cdp_client_root", None)
        if cdp_client is not None:
            sender = getattr(getattr(cdp_client.send, "Browser"), method)
            return await sender(params=dict(params or {}))
        return await self._send_cdp(session, "Browser", method, params)

    @staticmethod
    def _store_mouse_position(session: BrowserUseViewportSession, x: int, y: int) -> None:
        state = dict(getattr(session, "state", {}) or {})
        state["mouse_position"] = {"x": x, "y": y}
        session.state = state

    @staticmethod
    def _current_mouse_position(session: BrowserUseViewportSession) -> tuple[int, int]:
        state = dict(getattr(session, "state", {}) or {})
        pos = state.get("mouse_position") if isinstance(state.get("mouse_position"), dict) else {}
        return int(pos.get("x") or 0), int(pos.get("y") or 0)

    async def _resolve_action_xy(
        self, session: BrowserUseViewportSession, request: BrowserActionRequest, *, pointer_input: bool = True,
    ) -> tuple[int, int, dict[str, Any] | None]:
        if request.ref_hint is not None or request.target is not None:
            # Pointer input neither moves keyboard focus nor uses edge-clamped coordinates.
            target = await self._resolve_dom_target(session, request, focus=not pointer_input, pointer_input=pointer_input)
            return int(target.get("x") or 0), int(target.get("y") or 0), target
        if request.x is not None and request.y is not None:
            return int(request.x), int(request.y), None
        current_x, current_y = self._current_mouse_position(session)
        return current_x, current_y, None

    @staticmethod
    def _snapshot_ref_hint_payload(hint: Any) -> dict[str, Any]:
        if not hasattr(hint, "role"):
            return {}
        payload = {
            "role": getattr(hint, "role", None),
            "name": getattr(hint, "name", None),
            "nth": getattr(hint, "nth", None),
            "x": getattr(hint, "x", None),
            "y": getattr(hint, "y", None),
            "width": getattr(hint, "width", None),
            "height": getattr(hint, "height", None),
            "selector": getattr(hint, "selector_hint", None),
        }
        return {key: value for key, value in payload.items() if value is not None}

    @staticmethod
    def _target_payload_from_drag_params(value: Any, ref_value: Any = None, hint_value: Any = None) -> dict[str, Any]:
        if isinstance(value, dict):
            return dict(value)
        if ref_value:
            payload = {"ref": str(ref_value), "_hint": hint_value}
            payload.update(BrowserUseRuntimeAdapter._snapshot_ref_hint_payload(hint_value))
            return payload
        raise ValueError("drag_and_drop target requires source/target or source_ref/target_ref")

    async def _resolve_drag_endpoint(self, session: BrowserUseViewportSession, payload: dict[str, Any]) -> tuple[int, int, dict[str, Any]]:
        endpoint_payload = dict(payload)
        hint = endpoint_payload.pop("_hint", None)
        request = BrowserActionRequest(
            kind=BrowserActionKind.MOUSE_MOVE,
            target=BrowserActionTarget.from_payload(endpoint_payload),
            ref_hint=hint if hasattr(hint, "role") else None,
            x=endpoint_payload.get("x"),
            y=endpoint_payload.get("y"),
        )
        # drag_and_drop dispatches HTML5 drag events to the elements, not pointer input.
        x, y, target = await self._resolve_action_xy(session, request, pointer_input=False)
        return x, y, target or endpoint_payload

    @staticmethod
    def _repeat_count(request: BrowserActionRequest) -> int:
        return max(1, int(request.repeat or request.params.get("repeat") or 1))

    @staticmethod
    def _hold_duration_ms(request: BrowserActionRequest) -> int:
        raw = request.hold_ms if request.hold_ms is not None else request.params.get("hold_ms") or request.params.get("holdMs")
        if raw in (None, ""):
            return 0
        return max(0, int(raw))

    @staticmethod
    def _drag_descriptor_is_broad(payload: dict[str, Any]) -> bool:
        if not isinstance(payload, dict):
            return False
        if payload.get("selector") or payload.get("ref") or payload.get("x") is not None or payload.get("y") is not None:
            return False
        role = _normalize_text(payload.get("role"))
        name = _normalize_text(payload.get("name"))
        text = _normalize_text(payload.get("text"))
        near_text = _normalize_text(payload.get("near_text") or payload.get("nearText"))
        if role in {"main", "region", "generic", "document", "article", "section"} and not (name or near_text):
            return True
        if text and len(text) <= 2:
            return True
        if text and not role and not name and not near_text:
            return True
        return False

    @staticmethod
    def _unsupported_action(kind: BrowserActionKind, runtime_name: str, *, supported_on: str | None = None) -> BrowserActionResult:
        hint = f"{kind.value} is not supported by the {runtime_name} runtime"
        if supported_on:
            hint += f". Use {supported_on} for this action."
        return BrowserActionResult(kind=kind, success=False, payload={"runtime": runtime_name, "supported_on": supported_on}, error=hint)

    async def _execute_hover(self, session: BrowserUseViewportSession, request: BrowserActionRequest) -> BrowserActionResult:
        # Pointer actionability scrolls the target into view and requires it at the point.
        target = await self._resolve_dom_target(session, request, focus=False)
        x = int(target.get("x") or 0)
        y = int(target.get("y") or 0)
        await self._send_cdp(session, "Input", "dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, **self._held_mouse_move_params(session), **self._mouse_modifier_params(request)})
        self._store_mouse_position(session, x, y)
        return BrowserActionResult(
            kind=request.kind,
            success=True,
            payload={
                "hovered_coordinate": {"x": x, "y": y},
                "resolved_target": build_resolved_target(target, source="snapshot_ref" if request.ref_hint is not None else "semantic").to_dict(),
            },
        )

    async def _execute_check_toggle(self, session: BrowserUseViewportSession, request: BrowserActionRequest, *, desired_checked: bool) -> BrowserActionResult:
        target = await self._resolve_dom_target(session, request, focus=True)
        payload = await self._execute_dom_eval(
            session,
            (
                "(() => {"
                "const el = document.activeElement;"
                "if (!(el instanceof HTMLInputElement)) return { ok: false, error: 'Focused element is not an input' };"
                "const type = String(el.type || '').toLowerCase();"
                "if (!['checkbox','radio'].includes(type)) return { ok: false, error: 'Focused element is not a checkbox or radio' };"
                f"const desired = {str(desired_checked).lower()};"
                "const before = Boolean(el.checked);"
                "if (before !== desired) el.click();"
                "return { ok: true, before, checked: Boolean(el.checked) };"
                "})();"
            ),
        )
        payload = payload if isinstance(payload, dict) else {"ok": False, "error": "Invalid checkbox payload"}
        checked = bool(payload.get("checked")) if payload.get("ok") else None
        success = bool(payload.get("ok")) and checked is desired_checked
        result_payload = {
            "before": payload.get("before"),
            "checked": checked,
            "desired_checked": desired_checked,
            "resolved_target": build_resolved_target(target, source="semantic").to_dict(),
        }
        return BrowserActionResult(kind=request.kind, success=success, payload=result_payload, error=None if success else str(payload.get("error") or "Checkbox state verification failed"))

    async def _execute_upload(self, session: BrowserUseViewportSession, request: BrowserActionRequest) -> BrowserActionResult:
        return await browser_use_file_chooser.execute_upload(self._file_chooser_ports(session), request)

    async def _upload_frame_context(
        self, session: BrowserUseViewportSession,
    ) -> tuple[str | None, dict[str, object]] | dict[str, object] | None:
        """Pin one CDP session and execution context for a frame-scoped upload."""
        frame_path = _BROWSER_USE_FRAME_PATH.get()
        if not frame_path:
            return None
        router = await self._frame_router(session)
        resolved = await router.resolve(browser_frame_request_payload(frame_path, include_geometry=True))
        if isinstance(resolved, dict):
            return resolved
        return resolved[-1].session_id, {"contextId": resolved[-1].context_id}

    async def _click_live_target(self, session: BrowserUseViewportSession, request: BrowserActionRequest) -> dict[str, object]:
        """Resolve, aim and dispatch one real click; no DOM-synthetic fallback.

        A synthesised click carries no user activation, so it cannot open a file
        chooser - it would only press the control a second time.
        """
        live_target = await self._resolve_live_target(
            session, request, focus=False, source="snapshot_ref" if request.ref_hint is not None else "semantic",
        )
        live_target, aim_note, aim_failure = await self._aim_click_at_target(session, request, live_target, focus=False)
        if aim_failure is not None:
            raise BrowserTargetResolutionError(str(aim_failure.get("error") or "Upload click target could not be aimed"), payload=dict(aim_failure))
        payload = await self._dispatch_mouse_click(
            session, x=int(live_target.payload.get("x") or 0), y=int(live_target.payload.get("y") or 0),
        )
        return {**payload, **(aim_note or {})}

    def _file_chooser_ports(self, session: BrowserUseViewportSession) -> browser_use_file_chooser.FileChooserRuntimePorts:
        """Lazily bound seams: tests that replace adapter methods keep working."""
        owned = self._runtime_is_kait_owned(session)
        return browser_use_file_chooser.FileChooserRuntimePorts(
            supports_direct_cdp=lambda: self._supports_direct_cdp(session),
            resolve_target=lambda request: self._resolve_dom_target(session, request, focus=False),
            focused_session=lambda: self._focused_cdp_session(session),
            frame_context=lambda: self._upload_frame_context(session),
            click_target=lambda request: self._click_live_target(session, request),
            release_held_buttons=lambda: self._release_held_mouse_buttons(session),
            journal=self._file_chooser_journal(session, always_on=owned),
            # Only a browser KAIT launched may keep interception on all the time; an
            # attached or owner-owned Chrome is guarded for one action and released.
            scoped=not owned,
            file_access=self._user_chrome_file_access(session),
        )

    @staticmethod
    def _runtime_is_kait_owned(session: BrowserUseViewportSession) -> bool:
        """Whether KAIT launched this browser process, not whether it is 'isolated'.

        The isolated adapter also drives an attached cdp_url Chrome, where a session-long
        file-chooser guard would swallow the owner's own dialogs.
        """
        mode = getattr(session, "resolved_runtime_mode", None)
        if not callable(mode):
            return False
        return mode() in {BrowserRuntimeMode.EPHEMERAL, BrowserRuntimeMode.MANAGED_PERSISTENT}

    async def _release_held_mouse_buttons(self, session: BrowserUseViewportSession) -> None:
        release = getattr(session, "release_held_mouse_buttons", None)
        if not callable(release):
            return
        try:
            await asyncio.wait_for(release(), timeout=2.0)
        except (asyncio.TimeoutError, TimeoutError, RuntimeError, OSError):
            logger.debug("Releasing held mouse buttons before a file drop failed", exc_info=True)

    def _file_chooser_journal(
        self, session: BrowserUseViewportSession, *, always_on: bool,
    ) -> browser_use_file_chooser.FileChooserJournal | None:
        try:
            return browser_use_file_chooser.journal_for(session.browser_session, always_on=always_on)
        except (AttributeError, RuntimeError):
            logger.debug("This browser session carries no CDP event tap for file choosers", exc_info=True)
            return None

    @staticmethod
    def _user_chrome_file_access(session: BrowserUseViewportSession) -> bool | None:
        """Decision D3: the owner's Chrome extension may not be allowed to read files."""
        connection = getattr(session, "_user_chrome_connection", None)
        info = getattr(getattr(connection, "handle", None), "extension_info", None)
        if not callable(info):
            return None
        try:
            extension = info()
        except (AttributeError, RuntimeError):
            logger.debug("Could not read the relay extension's file access flag", exc_info=True)
            return None
        return getattr(extension, "file_access", None)


    async def _live_page_target_ids(self, session: BrowserUseViewportSession) -> set[str]:
        payload = await session.send_root_cdp("Target", "getTargets", {"filter": [{"type": "page"}]})
        infos = payload.get("targetInfos") if isinstance(payload, dict) else None
        if not isinstance(infos, list):
            raise RuntimeError("Target.getTargets did not return targetInfos")
        return {str(info.get("targetId")) for info in infos if isinstance(info, dict)}

    async def _target_still_exists(self, session: BrowserUseViewportSession, target_id: str) -> bool:
        """A complete target list that omits the tab is proof; a failed read is not."""
        try:
            return target_id in await self._live_page_target_ids(session)
        except Exception:
            logger.debug("Target existence check failed for %s", target_id, exc_info=True)
            return True

    async def _close_created_target(self, session: BrowserUseViewportSession, target_id: str) -> dict[str, Any]:
        return await browser_use_tab_open.close_created_target(
            close=lambda tid: session.send_root_cdp("Target", "closeTarget", {"targetId": tid}),
            live_target_ids=lambda: self._live_page_target_ids(session),
            target_id=target_id,
            loop=asyncio.get_running_loop(),
        )

    def _record_orphan_tab(self, session: BrowserUseViewportSession, target_id: str, requested_url: str) -> None:
        """A cancelled tab_new still created a tab; say so where the next answer can see it."""
        state = dict(getattr(session, "state", {}) or {})
        orphans = [entry for entry in (state.get("orphan_tabs") or []) if isinstance(entry, dict)][-15:]
        orphans.append({"target_id": target_id, "requested_url": requested_url, "reason": "tab_new_cancelled"})
        state["orphan_tabs"] = orphans
        session.state = state
        logger.warning("tab_new was cancelled after creating target %s (%s); closing it in the background", target_id, requested_url)

    async def _open_new_tab(self, session: BrowserUseViewportSession, request: BrowserActionRequest, policy: BrowserPolicyContract) -> BrowserActionResult:
        """Create, guard, navigate and verify one tab, or leave no tab behind."""
        requested_url = request.url or request.params.get("url") or "about:blank"
        # The destination class comes from the URL the caller asked for.  A new tab
        # opened on a public page must not inherit local reach from whatever the
        # previous tab happened to be showing.
        destination_scope = browser_destination_scope_for_explicit_request(requested_url, source="explicit_tab_new")
        resolved_ips = await resolve_browser_navigation_addresses(
            requested_url,
            allow_local_targets=destination_scope.allows_local_targets,
        )
        assert_browser_navigation_allowed(
            requested_url,
            policy,
            resolved_ips=resolved_ips,
            allow_local_targets=destination_scope.allows_local_targets,
        )
        needs_interception = requested_url.lower() != 'about:blank'
        foreground = request.params.get("foreground") is True
        if not self._supports_direct_cdp(session) or session.root_cdp_client() is None:
            # Fail closed before a tab exists: a tab we cannot guard is a tab we
            # cannot honestly report on.
            if needs_interception:
                raise BrowserNavigationGuardViolation(
                    message="Browser navigation route guard is unavailable for new-tab network navigation",
                    url=requested_url,
                    reason="cdp_unavailable",
                    error_code="browser_navigation_guard_unavailable",
                    details={"runtime": "browser_use", "action": "tab_new"},
                )
            return self._unsupported_action(request.kind, "browser_use")
        loop = asyncio.get_running_loop()
        deadline = browser_use_tab_open.tab_open_deadline(
            loop.time(), resolve_browser_action_timeout_ms(BrowserActionKind.TAB_NEW, request.timeout_ms),
        )
        # Background by default: a new tab must not steal the page the AI is on.
        created = await session.send_root_cdp("Target", "createTarget", {"url": "about:blank", "background": not foreground})
        target_id = _normalize_text((created or {}).get("targetId") if isinstance(created, dict) else None)
        if target_id is None:
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={"error_code": "browser_tab_open_failed", "requested_url": requested_url,
                         "side_effect_started": True, "recovery": {"safe_retry": True}},
                error="Target.createTarget returned no target id",
            )
        target_generation = _observe_browser_use_target(session, target_id)
        try:
            cdp_session = await browser_use_tab_open.await_pooled_target_session(
                acquire=lambda tid: session.browser_session.get_or_create_cdp_session(tid, focus=False),
                target_exists=lambda tid: self._target_still_exists(session, tid),
                target_id=target_id,
                deadline=deadline,
                loop=loop,
            )
            token = _EXPLICIT_BROWSER_USE_TARGET.set(target_id)
            try:
                if needs_interception:
                    route_guard = await browser_use_navigation_guard.install_navigation_route_guard(
                        self._navigation_guard_runtime(session), policy,
                        requested_url=requested_url, target_id=target_id,
                    )
                    if not (route_guard.get("installed") and route_guard.get("callback_registered")):
                        raise BrowserNavigationGuardViolation(
                            message="Browser navigation route guard is unavailable for new-tab network navigation",
                            url=requested_url,
                            reason=str(route_guard.get("reason") or "route_guard_unavailable"),
                            error_code="browser_navigation_guard_unavailable",
                            details={"runtime": "browser_use", "action": "tab_new"},
                        )
                await self._ensure_target_observation(session, target_id)
                navigate_result = await asyncio.wait_for(
                    cdp_session.cdp_client.send.Page.navigate(params={"url": requested_url}, session_id=cdp_session.session_id),
                    max(deadline - loop.time(), 0.5),
                )
                navigate_result = navigate_result if isinstance(navigate_result, dict) else {}
                error_text = _normalize_text(navigate_result.get("errorText"))
                if error_text:
                    raise browser_use_tab_open.navigation_failure(
                        error_text,
                        is_download=bool(navigate_result.get("isDownload")) or error_text == browser_use_tab_open.DOWNLOAD_ABORT_TEXT,
                    )
                # DOMContentLoaded is what a new tab has always waited for; a slow
                # subresource must not close the tab the AI asked for.
                state = await self._wait_for_target_load(
                    session, previous_url=None,
                    timeout_seconds=max(deadline - loop.time(), 0.1),
                    ready_states=("interactive", "complete"),
                )
                resolved_url = _normalize_text(state.get("url")) or _normalize_text(requested_url)
                assert_browser_navigation_final_url_allowed(
                    requested_url,
                    resolved_url,
                    policy,
                    allow_local_targets=destination_scope.allows_local_targets,
                )
            finally:
                _EXPLICIT_BROWSER_USE_TARGET.reset(token)
        except BrowserNavigationGuardViolation as exc:
            cleanup = await asyncio.shield(self._close_created_target(session, target_id))
            raise BrowserNavigationGuardViolation(
                message=str(exc), url=exc.url, reason=exc.reason, error_code=exc.error_code,
                details={**(getattr(exc, "details", None) or {}), "created_target_id": target_id,
                         "cleanup_closed": str(cleanup.get("closed")), "cleanup_verified": str(cleanup.get("verified"))},
            ) from exc
        except browser_use_tab_open.TabOpenFailure as exc:
            cleanup = await asyncio.shield(self._close_created_target(session, target_id))
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={"error_code": exc.error_code, "created_target_id": target_id, "requested_url": requested_url,
                         "side_effect_started": True, "cleanup": cleanup,
                         "recovery": {"safe_retry": bool(exc.safe_retry and cleanup.get("verified"))}, **exc.extra},
                error=str(exc),
            )
        except asyncio.CancelledError:
            self._record_orphan_tab(session, target_id, requested_url)
            tasks = self._observation_tasks(session)
            tasks[f"cleanup:{target_id}"] = asyncio.get_running_loop().create_task(
                self._close_created_target(session, target_id),
            )
            raise
        resolved_title = _normalize_text(state.get("title"))
        settled = not state.get("load_timed_out")
        if foreground:
            # A new tab opens in the background unless the caller asks to select it.
            tabs = await session.browser_session.get_tabs()
            new_index = next((idx for idx, tab in enumerate(tabs) if _normalize_text(getattr(tab, "target_id", None)) == target_id), None)
            if new_index is not None:
                await session.execute_browser_use_command("switch", {"tab": int(new_index)})
        runtime_state = await session.refresh_runtime_state()
        active_target_id = _normalize_text(runtime_state.get("current_target_id"))
        payload = browser_use_tab_open.build_tab_open_payload(
            target_id=target_id, target_generation=target_generation, requested_url=requested_url,
            resolved_url=resolved_url, resolved_title=resolved_title, settled=settled,
            load_state=_normalize_text(state.get("ready_state")), active_target_id=active_target_id,
            active_url=_normalize_text(runtime_state.get("current_url")),
            active_title=_normalize_text(runtime_state.get("current_title")),
            active_generation=_observe_browser_use_target(session, active_target_id),
        )
        if self._is_owner_chrome(session):
            # The extension creates every KAIT tab inside the session's KAIT tab group (in the KAIT
            # window, never the owner's). Said only when the relay's view of the new tab confirms it:
            # the tab is shared with this session and belongs to a tab group.
            origin = self._owner_tab_origins(session).get(target_id)
            if origin is not None:
                payload["origin"] = origin
            if self._owner_tab_group_ids(session).get(target_id) is not None:
                payload["placement"] = "kait_group"
        error_page_reason = _browser_error_page_reason(url=resolved_url, title=resolved_title)
        if error_page_reason:
            return BrowserActionResult(kind=request.kind, success=False,
                                       payload={**payload, "error_code": "browser_navigation_error_page"},
                                       error=error_page_reason)
        return BrowserActionResult(kind=request.kind, success=True, payload=payload)

    @staticmethod
    def _owner_tab_group_ids(session: BrowserUseViewportSession) -> dict[str, int | None]:
        """runtime='user_chrome': target id -> the KAIT tab group it is in (None: a pop-up window)."""
        reader = getattr(session, "user_chrome_tab_group_ids", None)
        if not callable(reader):
            return {}
        try:
            groups = reader()
        except Exception:
            return {}
        return dict(groups) if isinstance(groups, dict) else {}

    @staticmethod
    def _owner_tab_origins(session: BrowserUseViewportSession) -> dict[str, str]:
        """runtime='user_chrome': target id -> ``agent``/``user``/``opener`` (empty elsewhere)."""
        reader = getattr(session, "user_chrome_tab_origins", None)
        if not callable(reader):
            return {}
        try:
            origins = reader()
        except Exception:
            return {}
        return dict(origins) if isinstance(origins, dict) else {}

    async def _execute_tab_action(self, session: BrowserUseViewportSession, request: BrowserActionRequest, policy: BrowserPolicyContract) -> BrowserActionResult:
        browser_session = session.browser_session
        if request.kind is BrowserActionKind.TAB_NEW:
            return await self._open_new_tab(session, request, policy)
        tab_index = request.params.get("tab")
        target_id = _normalize_text(request.params.get("target_id") or request.params.get("targetId"))
        if tab_index is None and target_id is not None and callable(getattr(browser_session, "get_tabs", None)):
            tabs = await browser_session.get_tabs()
            for idx, tab in enumerate(tabs):
                if _normalize_text(getattr(tab, "target_id", None)) == target_id:
                    tab_index = idx
                    break
        if request.kind is BrowserActionKind.TAB_SELECT:
            if tab_index is None:
                return BrowserActionResult(
                    kind=request.kind,
                    success=False,
                    payload={
                        "error_code": "browser_invalid_request",
                        "recovery": {
                            "tab": "Pass top-level tab=<zero-based index>, params.tab, or text='0'.",
                            "target_id": "Pass top-level target_id or params.target_id from a previous tabs response.",
                        },
                    },
                    error="tab_select requires tab or target_id (top-level or params). Example: {'kind': 'tab_select', 'tab': 0}",
                )
            result = await session.execute_browser_use_command("switch", {"tab": int(tab_index)})
            return _command_result(request.kind, result)
        if request.kind is BrowserActionKind.TAB_CLOSE:
            return await self._close_tab(session, request, target_id=target_id, tab_index=tab_index)
        raise ValueError(f"Unsupported tab action: {request.kind.value}")

    async def _close_tab(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        *,
        target_id: str | None,
        tab_index: int | None,
    ) -> BrowserActionResult:
        """Close the exact tab with Target.closeTarget and prove it disappeared.

        Browser-Use's ``close-tab`` command reports success from its own event dispatch,
        so a tab the browser refused to close (the owner's Chrome can refuse) was reported
        closed while it stayed open (measured 2026-09-22).  Ask the browser process, then
        verify against the live target list; a beforeunload dialog opened by the close is
        reported as the dialog it is.
        """
        browser_session = session.browser_session
        resolved_target = target_id
        if resolved_target is None and tab_index is not None and callable(getattr(browser_session, "get_tabs", None)):
            tabs = await browser_session.get_tabs()
            if 0 <= int(tab_index) < len(tabs):
                resolved_target = _normalize_text(getattr(tabs[int(tab_index)], "target_id", None))
        if resolved_target is None:
            resolved_target = _normalize_text(getattr(browser_session, "agent_focus_target_id", None))
        if resolved_target is None:
            return BrowserActionResult(
                kind=request.kind, success=False,
                payload={"error_code": "browser_invalid_request", "side_effect_started": False},
                error="tab_close requires target_id or tab; no tab could be resolved",
            )
        user_chrome = self._is_owner_chrome(session)
        origin = self._owner_tab_origins(session).get(resolved_target) if user_chrome else None
        owner_tab = origin is not None and origin != "agent"
        if owner_tab and not self._owner_allows_closing_shared_tabs(session):
            # Refused before anything is sent: KAIT may close tabs it opened in its KAIT group; a tab
            # the owner put there (or one such a tab opened) stays the owner's to close. The
            # extension enforces the same rule.
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={
                    "error_code": "browser_tab_close_refused",
                    "target_id": resolved_target,
                    "origin": origin,
                    "owner_shared": True,
                    "side_effect_started": False,
                    "safe_retry": False,
                    "requires_owner_action": True,
                    "recovery": {
                        "next_action": "ask_the_owner_to_close_the_tab",
                        "safe_retry": False,
                        "hint": (
                            f"This tab in the owner's {self._owner_browser_name(session)} belongs to the owner "
                            "(they shared it with KAIT). KAIT may close only tabs it opened. Ask the owner to close "
                            "it, or to allow closing shared tabs in the KAIT Connector popup."
                        ),
                    },
                },
                error="The owner's shared tab may not be closed by KAIT",
            )
        controller = self._dialog_controller(session)
        dialog_marker = controller.last_seq if controller is not None else 0
        # Named before the close is sent: Chrome's javascriptDialogClosed for a dying
        # renderer rewrites these records, and that is the close, not an answer.
        held_at_close = (
            controller.note_tab_close_started(resolved_target) if controller is not None else frozenset()
        )
        try:
            # Never behind the page-work gate: Target.closeTarget is a browser-domain
            # command that closed a tab holding a JavaScript dialog in 8ms (measured
            # 2026-09-23), and it is the recovery browser_dialog_unreachable hands out.
            # Gating it left a tab with an unanswerable dialog with no way out at all.
            await session.send_root_cdp("Target", "closeTarget", {"targetId": resolved_target})
        except Exception as exc:
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={
                    "error_code": "browser_tab_close_refused",
                    "target_id": resolved_target,
                    "side_effect_started": False,
                    "safe_retry": False,
                    "requires_owner_action": user_chrome,
                    "recovery": {
                        "next_action": "ask_the_owner_to_close_the_tab" if user_chrome else "observe_tabs_then_retry",
                        "safe_retry": False,
                        "hint": (
                            (
                                f"The owner's {self._owner_browser_name(session)} refused to close this tab, which the "
                                "owner shared. KAIT may close only tabs it opened; ask the owner to close it, or to "
                                "allow closing shared tabs in the KAIT Connector popup."
                            )
                            if owner_tab
                            else f"The owner's {self._owner_browser_name(session)} refused to close this tab."
                        ) if user_chrome else "The browser refused to close this tab.",
                    },
                },
                error=str(exc),
            )
        deadline = asyncio.get_running_loop().time() + 2.0
        while True:
            opened = self._dialog_opened_while_closing(controller, dialog_marker, resolved_target)
            if opened is not None:
                # The close itself ran beforeunload and the page asked a question.
                payload = browser_use_dialogs.dialog_opened_payload(
                    opened, user_chrome=user_chrome, controller=controller,
                )
                payload["blocked_action"] = request.kind.value
                payload["target_id"] = resolved_target
                return BrowserActionResult(
                    kind=request.kind, success=False, payload=payload,
                    error="Closing this tab opened a JavaScript dialog; answer it to finish the close",
                )
            if not await self._target_still_exists(session, resolved_target):
                if controller is not None:
                    # The tab is gone, so its dialogs are gone with it. Chrome's
                    # javascriptDialogClosed for this close is the tab dying, not an answer.
                    controller.forget_target(resolved_target, held_at_close=held_at_close)
                await session.refresh_runtime_state()
                closed_payload: dict[str, Any] = {"closed": True, "verified": True, "target_id": resolved_target}
                if origin is not None:
                    closed_payload["origin"] = origin
                return BrowserActionResult(kind=request.kind, success=True, payload=closed_payload)
            if asyncio.get_running_loop().time() >= deadline:
                break
            await asyncio.sleep(0.1)
        return BrowserActionResult(
            kind=request.kind,
            success=False,
            payload={
                "error_code": "browser_tab_close_unverified",
                "target_id": resolved_target,
                "side_effect_started": True,
                "safe_retry": False,
                "requires_owner_action": user_chrome,
                "recovery": {
                    "next_action": "observe_tabs",
                    "safe_retry": False,
                    "hint": "The browser accepted the close but the tab is still listed. Read tabs before acting on it again.",
                },
            },
            error="The browser accepted Target.closeTarget but the tab is still open",
        )

    @staticmethod
    def _dialog_opened_while_closing(
        controller: BrowserUseDialogController | None,
        marker: int,
        target_id: str,
    ) -> BrowserUseDialogRecord | None:
        """A dialog this close opened on the tab being closed (beforeunload), if any."""
        if controller is None:
            return None
        chain = set(controller.blocking_chain(target_id)) or {target_id}
        for record in controller.since(marker):
            if record.is_open and (record.target_id is None or record.target_id in chain):
                return record
        return None

    async def _execute_history_action(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
        baseline: dict[str, Any] | None,
    ) -> BrowserActionResult:
        baseline_url = _normalize_text((baseline or {}).get("url")) or _normalize_text(dict(getattr(session, "state", {}) or {}).get("current_url"))
        payload: dict[str, Any] = {"requested_from_url": baseline_url}
        if self._supports_direct_cdp(session):
            history_payload = await self._cdp_history_action(session, request, policy)
            payload.update({key: value for key, value in history_payload.items() if key != "success"})
            if not history_payload.get("success"):
                return BrowserActionResult(
                    kind=request.kind,
                    success=False,
                    payload={key: value for key, value in payload.items() if key != "error"},
                    error=_normalize_text(payload.get("error")),
                )
        else:
            return BrowserActionResult(
                kind=request.kind, success=False, error='No active request guard on this tab',
                payload={'error_code': 'browser_navigation_guard_unavailable', 'side_effect_started': False},
            )
        if baseline is not None and _command_succeeded(payload):
            payload.update(await browser_use_action_settle.wait_for_post_action_settle(self._action_settle_runtime(session), baseline=baseline))
        final_url = _normalize_text(
            payload.get("post_action_url") or payload.get("page_url") or payload.get("response_url") or payload.get("current_url") or payload.get("url")
        )
        try:
            assert_browser_navigation_final_url_allowed(
                baseline_url,
                final_url,
                policy,
                allow_local_targets=bool(payload.pop('_local_history_target', False)),
            )
        except BrowserNavigationGuardViolation as exc:
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={**payload, **exc.to_payload()},
                error=str(exc),
            )
        error_page_reason = _browser_error_from_action_payload(payload)
        if error_page_reason:
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={**payload, "error_code": "browser_navigation_error_page"},
                error=error_page_reason,
            )
        return _command_result(request.kind, payload)

    async def _execute_resize(self, session: BrowserUseViewportSession, request: BrowserActionRequest) -> BrowserActionResult:
        width = int(request.params.get("width"))
        height = int(request.params.get("height"))
        raw_dsf = request.params.get("device_scale_factor", request.params.get("deviceScaleFactor", 1.0))
        try:
            device_scale_factor = float(raw_dsf)
        except (TypeError, ValueError):
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={"error_code": "browser_invalid_device_scale_factor"},
                error="device_scale_factor must be a number between 0.5 and 3.0",
            )
        if device_scale_factor < 0.5 or device_scale_factor > 3.0:
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={"error_code": "browser_invalid_device_scale_factor"},
                error="device_scale_factor must be between 0.5 and 3.0",
            )
        before = await self._execute_runtime_expression(
            session,
            (
                "(() => ({ viewportWidth: window.innerWidth, viewportHeight: window.innerHeight, pageWidth: document.documentElement.scrollWidth || window.innerWidth, pageHeight: document.documentElement.scrollHeight || window.innerHeight, deviceScaleFactor: window.devicePixelRatio }))()"
            ),
            user_gesture=False,
        )
        browser_session = session.browser_session
        set_device_metrics = getattr(browser_session, "_cdp_set_viewport", None)
        if not callable(set_device_metrics):
            # Browser-Use owns viewport emulation through CDP; this runtime has no
            # Playwright page to size instead.
            return self._unsupported_action(request.kind, "browser_use")
        await set_device_metrics(width, height, device_scale_factor=device_scale_factor, mobile=False)
        state = await session.refresh_runtime_state()
        actual_width = state.get("viewport_width")
        actual_height = state.get("viewport_height")
        actual_dsf = state.get("device_scale_factor")
        try:
            verified_width = int(actual_width)
            verified_height = int(actual_height)
            verified_dsf = float(actual_dsf)
        except (TypeError, ValueError):
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={
                    "error_code": "browser_device_metrics_unverified",
                    "requested": {
                        "width": width,
                        "height": height,
                        "device_scale_factor": device_scale_factor,
                    },
                    "actual": {
                        "width": actual_width,
                        "height": actual_height,
                        "device_scale_factor": actual_dsf,
                    },
                },
                error="Browser runtime did not report verifiable viewport device metrics after resize",
            )
        if verified_width != width or verified_height != height or abs(verified_dsf - device_scale_factor) > 0.01:
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={
                    "error_code": "browser_device_metrics_mismatch",
                    "requested": {
                        "width": width,
                        "height": height,
                        "device_scale_factor": device_scale_factor,
                    },
                    "actual": {
                        "width": verified_width,
                        "height": verified_height,
                        "device_scale_factor": verified_dsf,
                    },
                },
                error="Browser runtime viewport or device_scale_factor did not match the requested metrics",
            )
        return BrowserActionResult(
            kind=request.kind,
            success=True,
            payload={
                "width": width,
                "height": height,
                "device_scale_factor": device_scale_factor,
                "before": before if isinstance(before, dict) else None,
                "actual": {
                    "width": verified_width,
                    "height": verified_height,
                    "device_scale_factor": verified_dsf,
                },
                "verified": True,
            },
        )

    @staticmethod
    def _dialog_controller(session: BrowserUseViewportSession) -> BrowserUseDialogController | None:
        """KAIT's dialog controller for this session; None when the runtime has none."""
        reader = getattr(session, "dialog_controller", None)
        if not callable(reader):
            return None
        try:
            return reader()
        except RuntimeError:
            return None

    @staticmethod
    def _dialog_gate_target(session: BrowserUseViewportSession) -> str | None:
        explicit = _EXPLICIT_BROWSER_USE_TARGET.get()
        if explicit:
            return explicit
        try:
            return _normalize_text(getattr(session.browser_session, "agent_focus_target_id", None))
        except RuntimeError:
            return None

    @staticmethod
    def _is_owner_chrome(session: BrowserUseViewportSession) -> bool:
        reader = getattr(session, "_resolved_user_chrome", None)
        return bool(reader()) if callable(reader) else False

    @staticmethod
    def _owner_allows_closing_shared_tabs(session: BrowserUseViewportSession) -> bool:
        reader = getattr(session, "user_chrome_allows_closing_owner_tabs", None)
        try:
            return bool(reader()) if callable(reader) else False
        except Exception:
            return False

    @staticmethod
    def _owner_browser_name(session: BrowserUseViewportSession) -> str:
        """How owner-facing text names the owner's browser: "Chrome", "Edge", or "browser".

        The user_chrome contracts (dialogs, downloads, hidden tabs, tab_close) depend only on
        ``_is_owner_chrome``; the brand changes the words, never the decision.
        """
        reader = getattr(session, "owner_browser_label", None)
        name = reader() if callable(reader) else None
        return name if isinstance(name, str) and name else "browser"

    async def _run_page_work(
        self,
        session: BrowserUseViewportSession,
        *,
        kind: str,
        work: Callable[[], Awaitable[object]],
        target_id: str | None = None,
    ) -> browser_use_dialogs.PageWorkOutcome:
        """The one gate every page-thread entry of this adapter goes through."""
        return await browser_use_dialogs.run_page_work_until_dialog(
            self._dialog_controller(session),
            target_id=target_id if target_id is not None else self._dialog_gate_target(session),
            kind=kind,
            user_chrome=self._is_owner_chrome(session),
            work=work,
        )

    async def _gated_payload(
        self,
        session: BrowserUseViewportSession,
        *,
        kind: str,
        work: Callable[[], Awaitable[object]],
    ) -> object:
        """Run page work behind the gate and answer in the caller's dict shape."""
        try:
            outcome = await self._run_page_work(session, kind=kind, work=work)
        except DialogHeldError as held:
            return browser_use_dialogs.payload_from_held(held)
        return browser_use_dialogs.merged_payload(outcome)

    async def _state_while_dialog_open(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        blocked: dict[str, object],
    ) -> BrowserActionResult:
        """State reads never stop at a held dialog: report the cache and the dialog.

        Same contract as the visible runtime, whose get_state keeps working and shows the
        dialog under ``observed.dialogs.pending``.
        """
        state = await session.refresh_runtime_state()
        controller = self._dialog_controller(session)
        payload: dict[str, object] = {
            "url": state.get("current_url"),
            "title": state.get("current_title"),
            "tab_count": state.get("tab_count"),
            "interactive_elements": state.get("interactive_elements"),
            "target_id": state.get("current_target_id"),
            "state_source": "cached_while_dialog_open",
            "dialog": blocked.get("dialog"),
            "observed": {"dialogs": controller.pending_payload() if controller is not None else {"pending": []}},
        }
        payload["content"] = (
            f"Title: {payload.get('title') or ''}\n"
            f"URL: {payload.get('url') or ''}\n"
            f"Tabs: {payload.get('tab_count') or 0}\n"
            "A JavaScript dialog is open and this tab is paused; answer it with dialog_accept or dialog_dismiss."
        )
        return BrowserActionResult(kind=request.kind, success=True, payload=payload)

    def _blocking_dialog_payload(
        self, session: BrowserUseViewportSession, *, kind: str, target_id: str | None = None,
    ) -> dict[str, object] | None:
        """The refusal for an entry that cannot be wrapped (tab_select, held-input release)."""
        controller = self._dialog_controller(session)
        if controller is None:
            return None
        resolved = target_id if target_id is not None else self._dialog_gate_target(session)
        record = controller.blocking_dialog(resolved)
        if record is None:
            return None
        payload = browser_use_dialogs.dialog_open_payload(
            record, target_id=resolved, user_chrome=self._is_owner_chrome(session), controller=controller,
        )
        payload["blocked_action"] = kind
        return payload

    async def _execute_dialog_action(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        *,
        action_probe_before: dict[str, Any] | None = None,
    ) -> BrowserActionResult:
        """Answer a held JavaScript dialog, or arm the answer for the next page action.

        KAIT holds dialogs open (Playwright/Chrome DevTools behaviour), so this is the
        only place a dialog is ever answered.  Target selection is explicit: the named
        tab, otherwise the single open dialog of the session; several open dialogs are
        ambiguous rather than guessed.
        """
        accept = request.kind is BrowserActionKind.DIALOG_ACCEPT
        prompt_text = request.params.get("prompt_text") or request.params.get("promptText") or request.text
        prompt_text = str(prompt_text) if prompt_text is not None else None
        controller = self._dialog_controller(session)
        user_chrome = self._is_owner_chrome(session)
        requested_target = self._dialog_gate_target(session)
        # Taken before the answer and without CDP: the held page answers no probe.
        settle_baseline = self._dialog_settle_baseline(session)
        if controller is None:
            return await self._answer_dialog_without_controller(
                session, request, accept=accept, prompt_text=prompt_text,
            )
        # Only orphans that can be holding the tab this answer is for: one on another
        # tab must not refuse every answer for the rest of the session.
        unreachable = controller.unreachable_dialogs(requested_target)
        record, ambiguity = self._select_answerable_dialog(controller, requested_target)
        if record is None and ambiguity is not None:
            return BrowserActionResult(
                kind=request.kind, success=False, payload=ambiguity,
                error="Several JavaScript dialogs are open; name the tab with target_id",
            )
        if record is None and unreachable:
            unreachable = await self._orphans_whose_tab_is_still_open(session, controller, unreachable)
            if unreachable:
                payload = browser_use_dialogs.dialog_unreachable_payload(unreachable[0], user_chrome=user_chrome)
                return BrowserActionResult(
                    kind=request.kind, success=False, payload=payload,
                    error="A JavaScript dialog opened outside this browser connection cannot be answered",
                )
        if record is not None and user_chrome and not record.opened_during_kait_action:
            owner_browser = self._owner_browser_name(session)
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={
                    "error_code": "browser_dialog_owner_pending",
                    "dialog": record.dialog_payload(),
                    "opened_during_kait_action": False,
                    "requires_owner_action": True,
                    "side_effect_started": False,
                    "safe_retry": False,
                    "recovery": {"next_action": "ask_the_owner_to_answer_it_in_chrome", "safe_retry": False},
                    "hint": (
                        f"This dialog did not open during a KAIT action in the owner's own {owner_browser}, so "
                        f"the AI must not answer it. The owner answers it in the {owner_browser} window."
                    ),
                },
                error=f"This JavaScript dialog was not opened by a KAIT action in the owner's {owner_browser}",
            )
        if record is not None:
            answered = await self._answer_open_dialog(
                session, request, controller=controller, record=record,
                accept=accept, prompt_text=prompt_text,
            )
            if not answered.success or settle_baseline is None:
                return answered
            try:
                settled = await browser_use_action_settle.wait_for_post_action_settle(
                    self._action_settle_runtime(session), baseline=settle_baseline,
                )
            except Exception:
                logger.debug("Post-dialog settle could not be read", exc_info=True)
                return answered
            return replace(answered, payload={**dict(answered.payload or {}), **settled})
        # Only dialogs a KAIT action opened since its last page work, and told once: an
        # Owner who answers their own dialogs in Chrome (decision D4) must not make
        # arming impossible for the rest of the session, and repeating the report would
        # do exactly that.
        answered_elsewhere = controller.kait_action_answers_taken_outside()
        if answered_elsewhere:
            latest = answered_elsewhere[-1]
            controller.consume_answered_outside(latest)
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={
                    "error_code": "browser_dialog_answered_elsewhere",
                    "dialog": latest.to_payload(),
                    "side_effect_started": False,
                    "safe_retry": False,
                    "recovery": {"next_action": "read_the_page_state", "safe_retry": False},
                    "hint": (
                        "No dialog is open: this one was already answered outside KAIT and the page "
                        "continued with that answer. Read the page before acting again."
                    ),
                },
                error="The JavaScript dialog was already answered outside KAIT",
            )
        arm = controller.arm(accept=accept, prompt_text=prompt_text if accept else None)
        return BrowserActionResult(
            kind=request.kind,
            success=True,
            payload={
                **arm.to_payload(),
                "method": "armed_dialog_answer",
                "side_effect_started": False,
                "hint": (
                    "No JavaScript dialog is open. This answer is armed for the next page action only: "
                    "if that action opens a dialog it is answered this way, otherwise the arm is reported "
                    "as unused_dialog_answer and cleared."
                ),
            },
        )

    async def _orphans_whose_tab_is_still_open(
        self,
        session: BrowserUseViewportSession,
        controller: BrowserUseDialogController,
        orphans: list[BrowserUseDialogRecord],
    ) -> list[BrowserUseDialogRecord]:
        """Keep only the orphaned dialogs whose tab the browser still lists.

        A websocket reconnect orphans every open dialog, and a tab closed while KAIT was
        disconnected reports no ``Target.targetDestroyed`` to a client that was not there.
        ``Target.getTargets`` is a browser-domain read that answers while a dialog holds a
        renderer, so this is a check, not a guess; a read that fails changes nothing.
        """
        try:
            live = await self._live_page_target_ids(session)
        except Exception:
            logger.debug("Could not read the tab list before reporting an unreachable dialog", exc_info=True)
            return orphans
        for record in orphans:
            if record.target_id is not None and record.target_id not in live:
                controller.forget_target(record.target_id)
        return [record for record in orphans if record.target_id is None or record.target_id in live]

    @staticmethod
    def _select_answerable_dialog(
        controller: BrowserUseDialogController, target_id: str | None,
    ) -> tuple[BrowserUseDialogRecord | None, dict[str, object] | None]:
        """The dialog this answer belongs to, or why the choice is ambiguous."""
        answerable = controller.answerable_dialogs()
        if not answerable:
            return None, None
        if target_id is not None:
            chain = set(controller.blocking_chain(target_id))
            for record in answerable:
                if record.target_id in chain or record.target_id is None:
                    return record, None
        if len(answerable) == 1:
            return answerable[0], None
        return None, {
            "error_code": "browser_dialog_ambiguous",
            "dialogs": [record.dialog_payload() for record in answerable],
            "side_effect_started": False,
            "safe_retry": True,
            "recovery": {"next_action": "repeat_with_target_id", "safe_retry": True},
            "hint": "More than one JavaScript dialog is open. Repeat with the target_id of the tab to answer.",
        }

    async def _answer_open_dialog(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        *,
        controller: BrowserUseDialogController,
        record: BrowserUseDialogRecord,
        accept: bool,
        prompt_text: str | None,
    ) -> BrowserActionResult:
        """Send the answer on the CDP session that reported the dialog and verify it closed."""
        params: dict[str, object] = {"accept": accept}
        if accept and prompt_text is not None:
            params["promptText"] = prompt_text
        try:
            await asyncio.wait_for(
                self._send_cdp_on_session(session, record.session_id, "Page", "handleJavaScriptDialog", params),
                timeout=browser_use_dialogs.DIALOG_ANSWER_TIMEOUT_SECONDS,
            )
        except (TimeoutError, Exception) as exc:
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={
                    "error_code": "browser_dialog_answer_failed",
                    "dialog": record.dialog_payload(),
                    "side_effect_started": False,
                    "safe_retry": True,
                    "recovery": {"next_action": "observe_state_then_retry", "safe_retry": True},
                },
                error=str(exc) or "Page.handleJavaScriptDialog did not answer",
            )
        controller.record_answer(
            record.seq, accepted=accept, answered_by=browser_use_dialogs.ANSWERED_BY_KAIT,
            user_input=prompt_text if accept else None,
        )
        payload: dict[str, object] = {
            "method": "cdp_page_handle_javascript_dialog",
            "accepted": accept,
            "verified": True,
            "dialog": record.dialog_payload(),
            **({"user_input": prompt_text} if accept and prompt_text is not None else {}),
        }
        interrupted = await controller.collect_interrupted(record.target_id)
        if interrupted is not None:
            payload["interrupted_action"] = interrupted
        return BrowserActionResult(kind=request.kind, success=True, payload=payload)

    def _dialog_settle_baseline(self, session: BrowserUseViewportSession) -> dict[str, object] | None:
        """A CDP-free baseline: the held page cannot answer a probe until it is released."""
        state = getattr(session, "state", None)
        if not isinstance(state, dict):
            return None
        url = _normalize_text(state.get("current_url"))
        if url is None:
            return None
        return {"url": url, "title": _normalize_text(state.get("current_title")), "probe_observed": False}

    async def _send_cdp_on_session(
        self,
        session: BrowserUseViewportSession,
        cdp_session_id: str | None,
        domain: str,
        method: str,
        params: dict[str, Any],
    ) -> Any:
        """Send on the exact CDP session that reported the dialog; Chrome answers no other."""
        client = session.root_cdp_client() if callable(getattr(session, "root_cdp_client", None)) else None
        sender = getattr(getattr(getattr(client, "send", None), domain, None), method, None)
        if cdp_session_id is None or not callable(sender):
            return await self._send_cdp(session, domain, method, params)
        return await sender(params=params, session_id=cdp_session_id)

    async def _answer_dialog_without_controller(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        *,
        accept: bool,
        prompt_text: str | None,
    ) -> BrowserActionResult:
        """One direct CDP attempt when no controller exists (never the owner's Chrome)."""
        if self._is_owner_chrome(session) or not self._supports_direct_cdp(session):
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={
                    "error_code": "browser_dialog_control_unavailable",
                    "side_effect_started": False,
                    "safe_retry": False,
                    "recovery": {"next_action": "restart_the_browser_session", "safe_retry": False},
                    "hint": "KAIT's JavaScript dialog controller is not installed on this browser session.",
                },
                error="No JavaScript dialog controller is installed for this browser session",
            )
        params: dict[str, object] = {"accept": accept}
        if accept and prompt_text is not None:
            params["promptText"] = prompt_text
        try:
            result = await self._send_cdp(session, "Page", "handleJavaScriptDialog", params)
        except Exception as exc:
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={
                    "error_code": "browser_dialog_not_open",
                    "method": "cdp_page_handle_javascript_dialog",
                    "params": params,
                    "side_effect_started": False,
                    "safe_retry": True,
                    "recovery": {"next_action": "trigger_the_dialog_then_answer_it", "safe_retry": True},
                },
                error=str(exc),
            )
        return BrowserActionResult(
            kind=request.kind,
            success=True,
            payload={
                "method": "cdp_page_handle_javascript_dialog",
                "accepted": accept,
                "verified": False,
                "result": result if isinstance(result, dict) else None,
                **({"user_input": prompt_text} if accept and prompt_text is not None else {}),
            },
        )

    async def _execute_html5_drag_and_drop(
        self,
        session: BrowserUseViewportSession,
        *,
        source_payload: dict[str, Any],
        target_payload: dict[str, Any],
    ) -> dict[str, Any]:
        descriptor_json = json.dumps(
            {
                "source": {key: value for key, value in source_payload.items() if key != "_hint"},
                "target": {key: value for key, value in target_payload.items() if key != "_hint"},
            },
            ensure_ascii=False,
        )
        return await self._execute_dom_eval(
            session,
            rf"""
(() => {{
  const descriptors = {descriptor_json};
  function norm(value) {{ return String(value ?? '').replace(/\s+/g, ' ').trim().toLowerCase(); }}
  function visible(el) {{
    if (!(el instanceof Element)) return false;
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style && style.display !== 'none' && style.visibility !== 'hidden' && (rect.width > 0 || rect.height > 0 || el.getClientRects().length > 0);
  }}
  function roleOf(el) {{
    const explicit = norm(el.getAttribute('role'));
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (tag === 'button') return 'button';
    if (tag === 'select') return 'combobox';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'section' || tag === 'main' || tag === 'article') return 'region';
    if (tag === 'input') {{
      const type = norm(el.getAttribute('type') || 'text');
      if (type === 'checkbox') return 'checkbox';
      if (type === 'radio') return 'radio';
      if (type === 'button' || type === 'submit' || type === 'reset') return 'button';
      return 'textbox';
    }}
    return tag;
  }}
  function nameOf(el) {{
    return (el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('alt') || el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
  }}
  function textOf(el) {{ return (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim(); }}
  function matches(el, descriptor) {{
    if (!visible(el)) return false;
    if (descriptor.role && roleOf(el) !== norm(descriptor.role)) return false;
    if (descriptor.name && !norm(nameOf(el)).includes(norm(descriptor.name))) return false;
    if (descriptor.text && !norm(textOf(el)).includes(norm(descriptor.text))) return false;
    return Boolean(descriptor.role || descriptor.name || descriptor.text || descriptor.ref);
  }}
  function resolve(descriptor) {{
    if (!descriptor || typeof descriptor !== 'object') return {{ element: null, error: 'invalid_descriptor' }};
    if (descriptor.selector) {{
      try {{
        const selected = document.querySelector(String(descriptor.selector));
        if (selected) return {{ element: selected, matchCount: 1, strategy: 'selector' }};
      }} catch (_err) {{}}
    }}
    const candidates = Array.from(document.querySelectorAll('body *'));
    const matched = candidates.filter((el) => matches(el, descriptor));
    if (matched.length) {{
      const chosen = matched[Math.max(0, Number(descriptor.nth || 0))] || matched[0];
      const tag = chosen instanceof Element ? chosen.tagName.toLowerCase() : '';
      const role = chosen instanceof Element ? roleOf(chosen) : '';
      const broad = matched.length > 1 || tag === 'body' || tag === 'html' || role === 'main' || role === 'region' || role === 'generic';
      if (broad && !descriptor.selector && !descriptor.ref && !descriptor.name && !descriptor.near_text) {{
        return {{ element: null, error: 'browser_target_too_broad', matchCount: matched.length, tag, role }};
      }}
      return {{ element: chosen, matchCount: matched.length, strategy: 'semantic' }};
    }}
    if (Number.isFinite(Number(descriptor.x)) && Number.isFinite(Number(descriptor.y))) {{
      return {{ element: document.elementFromPoint(Number(descriptor.x), Number(descriptor.y)), matchCount: 1, strategy: 'coordinate' }};
    }}
    return {{ element: null, error: 'no_match' }};
  }}
  const sourceResolution = resolve(descriptors.source);
  const targetResolution = resolve(descriptors.target);
  const source = sourceResolution.element;
  const target = targetResolution.element;
  if (!(source instanceof Element) || !(target instanceof Element)) {{
    const details = [sourceResolution.error, targetResolution.error].filter(Boolean).join(', ');
    return {{ ok: false, verified: false, error: details || 'Unable to resolve source or target element for drag_and_drop' }};
  }}
  const beforeTargetText = textOf(target);
  const beforeTargetValue = 'value' in target ? String(target.value ?? '') : undefined;
  const beforeBodyText = textOf(document.body || document.documentElement);
  let dataTransfer;
  try {{ dataTransfer = new DataTransfer(); }} catch (_err) {{ dataTransfer = null; }}
  const eventInit = {{ bubbles: true, cancelable: true, composed: true }};
  const makeDragEvent = (type) => {{
    if (typeof DragEvent === 'function') return new DragEvent(type, {{ ...eventInit, dataTransfer }});
    const ev = new Event(type, eventInit);
    if (dataTransfer) Object.defineProperty(ev, 'dataTransfer', {{ value: dataTransfer }});
    return ev;
  }};
  const sourceLabel = source.getAttribute('data-drag-token') || source.getAttribute('id') || nameOf(source) || textOf(source) || 'drag-item';
  const dispatchResults = {{
    dragstart: source.dispatchEvent(makeDragEvent('dragstart')),
    dragenter: target.dispatchEvent(makeDragEvent('dragenter')),
    dragover: target.dispatchEvent(makeDragEvent('dragover')),
  }};
  if (dataTransfer && Array.from(dataTransfer.types || []).length === 0) dataTransfer.setData('text/plain', sourceLabel);
  dispatchResults.drop = target.dispatchEvent(makeDragEvent('drop'));
  dispatchResults.dragend = source.dispatchEvent(makeDragEvent('dragend'));
  const afterTargetText = textOf(target);
  const afterTargetValue = 'value' in target ? String(target.value ?? '') : undefined;
  const afterBodyText = textOf(document.body || document.documentElement);
  const targetChanged = beforeTargetText !== afterTargetText || beforeTargetValue !== afterTargetValue;
  const bodyChanged = beforeBodyText !== afterBodyText;
  const changed = targetChanged || bodyChanged;
  return {{
    ok: true,
    verified: changed,
    verification: {{
      before_target_text: beforeTargetText,
      after_target_text: afterTargetText,
      before_target_value: beforeTargetValue,
      after_target_value: afterTargetValue,
      before_body_text: beforeBodyText,
      after_body_text: afterBodyText,
      target_changed: targetChanged,
      body_changed: bodyChanged,
      changed,
      method: 'dom_html5_drag_event',
      dispatch_results: dispatchResults,
    }},
  }};
}})();
""",
        )

    async def _execute_raw_mouse(self, session: BrowserUseViewportSession, request: BrowserActionRequest) -> BrowserActionResult:
        x, y, target = await self._resolve_action_xy(session, request)
        button = str(request.button or "left").strip().lower()
        if request.kind in {BrowserActionKind.MOUSE_DOWN, BrowserActionKind.MOUSE_UP} and button not in _MOUSE_BUTTON_BITS:
            raise ValueError(f"Unsupported mouse button: {request.button}")
        if request.kind is BrowserActionKind.MOUSE_MOVE:
            held = self._held_mouse_move_params(session)
            await self._send_cdp(session, "Input", "dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, **held, **self._mouse_modifier_params(request)})
            self._store_mouse_position(session, x, y)
            return BrowserActionResult(kind=request.kind, success=True, payload={
                "x": x, "y": y, "resolved_target": target,
                **({"held_buttons": sorted(session._held_mouse_buttons)} if held.get("buttons") else {}),
            })
        if request.kind is BrowserActionKind.MOUSE_DOWN:
            # Register before dispatch: cancellation can land after Chromium took the press.
            session._held_mouse_buttons[button] = {"x": x, "y": y, "target_id": _EXPLICIT_BROWSER_USE_TARGET.get()
                                                   or _normalize_text(getattr(session.browser_session, "agent_focus_target_id", None))}
            await self._send_cdp(session, "Input", "dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": button, "buttons": self._held_mouse_buttons_mask(session), "clickCount": int(request.params.get("click_count", 1)), **self._mouse_modifier_params(request)})
            self._store_mouse_position(session, x, y)
            return BrowserActionResult(kind=request.kind, success=True, payload={"x": x, "y": y, "button": button, "resolved_target": target})
        if request.kind is BrowserActionKind.MOUSE_UP:
            remaining = self._held_mouse_buttons_mask(session) & ~_MOUSE_BUTTON_BITS[button]
            await self._send_cdp(session, "Input", "dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": button, "buttons": remaining, "clickCount": int(request.params.get("click_count", 1)), **self._mouse_modifier_params(request)})
            session._held_mouse_buttons.pop(button, None)
            self._store_mouse_position(session, x, y)
            return BrowserActionResult(kind=request.kind, success=True, payload={"x": x, "y": y, "button": button, "resolved_target": target})
        if request.kind is BrowserActionKind.MOUSE_WHEEL:
            await self._send_cdp(session, "Input", "dispatchMouseEvent", {"type": "mouseWheel", "x": x, "y": y, "deltaX": int(request.delta_x or 0), "deltaY": int(request.delta_y or 0), "button": "none"})
            self._store_mouse_position(session, x, y)
            return BrowserActionResult(kind=request.kind, success=True, payload={"x": x, "y": y, "delta_x": request.delta_x or 0, "delta_y": request.delta_y or 0})
        raise ValueError(f"Unsupported raw mouse action: {request.kind.value}")

    async def _prepare_keyboard_request(
        self, session: BrowserUseViewportSession, request: BrowserActionRequest, operator_ai_id: str | None,
    ) -> BrowserActionRequest:
        keyboard_kinds = {BrowserActionKind.KEY_DOWN, BrowserActionKind.KEY_UP, BrowserActionKind.KEY, BrowserActionKind.PRESS}
        if not session._held_browser_keys and request.kind not in keyboard_kinds:
            return request
        target_id = _EXPLICIT_BROWSER_USE_TARGET.get() or _normalize_text(getattr(session.browser_session, "agent_focus_target_id", None))
        state = dict(getattr(session, "state", {}) or {})
        scope = (operator_ai_id, target_id, _normalize_text(state.get("current_url")))
        if session._held_browser_keys and (session._keyboard_release_pending or session._keyboard_input_scope != scope or request.kind in _HELD_INPUT_BOUNDARY_KINDS):
            self._refuse_held_input_release_on_dialog(session, kind=request.kind.value, held="keys")
            await asyncio.wait_for(session.release_held_browser_keys(), timeout=2.0)
        session._keyboard_input_scope = scope
        if request.kind not in {BrowserActionKind.KEY_DOWN, BrowserActionKind.KEY_UP, BrowserActionKind.KEY, BrowserActionKind.PRESS}:
            if request.kind in _POINTER_MODIFIER_ACTION_KINDS and session._held_browser_keys:
                # A pointer event reports every modifier still held down, like a real keyboard.
                held_mask = self._modifier_value([held.get("key", "") for held in session._held_browser_keys.values()])
                return replace(request, modifiers=tuple(self._modifier_names(self._modifier_value(request.modifiers) | held_mask)))
            return request
        held_mask = self._modifier_value([held.get("key", "") for held in session._held_browser_keys.values()])
        modifier_mask = self._modifier_value(request.modifiers) | held_mask
        own_bit = self._modifier_value([request.key or ""])
        if request.kind is BrowserActionKind.KEY_DOWN:
            modifier_mask |= own_bit
        elif request.kind is BrowserActionKind.KEY_UP:
            modifier_mask &= ~own_bit
        modifiers = tuple(name for name, bit in (("Alt", 1), ("Control", 2), ("Meta", 4), ("Shift", 8)) if modifier_mask & bit)
        return replace(request, modifiers=modifiers)

    def _refuse_held_input_release_on_dialog(
        self, session: BrowserUseViewportSession, *, kind: str, held: str,
    ) -> None:
        """A keyUp/mouseReleased on a tab a dialog holds never gets its ACK.

        Sending it anyway turns every following action into a 2 s TimeoutError instead of
        the dialog answer the AI needs, so the held state stays recorded (fail closed) and
        the dialog is reported instead.
        """
        blocked = self._blocking_dialog_payload(session, kind=kind)
        if blocked is None:
            return
        raise DialogHeldError(
            {**blocked, "held_input": held, "held_input_released": False},
            message=str(blocked.get("hint") or "A JavaScript dialog is holding this browser tab"),
        )

    async def _release_keyboard_after_failure(self, session: BrowserUseViewportSession) -> None:
        if not session._held_browser_keys:
            return
        session._keyboard_release_pending = True
        try:
            await asyncio.wait_for(session.release_held_browser_keys(), timeout=2.0)
        except Exception:
            # Preserve uncertain held keys for fail-closed recovery on the next
            # request; never reset accounting without a successful keyUp.
            logger.warning("Browser held-key cleanup failed session=%s", session.session_id, exc_info=True)

    @staticmethod
    def _held_mouse_buttons_mask(session: BrowserUseViewportSession) -> int:
        mask = 0
        for name in getattr(session, "_held_mouse_buttons", None) or {}:
            mask |= _MOUSE_BUTTON_BITS.get(name, 0)
        return mask

    @classmethod
    def _held_mouse_move_params(cls, session: BrowserUseViewportSession) -> dict[str, Any]:
        """A move reports every mouse button still held down, like a real mouse.

        Blink drops drag state (range thumb, pointer capture, drag heuristics) on a move
        whose button is "none", so a held button must travel as both button and buttons.
        """
        mask = cls._held_mouse_buttons_mask(session)
        if not mask:
            return {"button": "none"}
        button = next(name for name, bit in _MOUSE_BUTTON_BITS.items() if mask & bit)
        return {"button": button, "buttons": mask}

    async def _prepare_pointer_request(
        self, session: BrowserUseViewportSession, request: BrowserActionRequest, operator_ai_id: str | None,
    ) -> None:
        """Release held mouse buttons before another operator/tab or a page boundary uses the pointer.

        The page URL is not part of the scope: a drag may legitimately rewrite it (map pans).
        """
        held = getattr(session, "_held_mouse_buttons", None)
        if not held and request.kind is not BrowserActionKind.MOUSE_DOWN:
            return
        target_id = _EXPLICIT_BROWSER_USE_TARGET.get() or _normalize_text(getattr(session.browser_session, "agent_focus_target_id", None))
        scope = (operator_ai_id, target_id)
        if held and (
            getattr(session, "_pointer_release_pending", False)
            or getattr(session, "_pointer_input_scope", None) != scope
            or request.kind in _HELD_INPUT_BOUNDARY_KINDS
        ):
            self._refuse_held_input_release_on_dialog(session, kind=request.kind.value, held="mouse_buttons")
            await asyncio.wait_for(session.release_held_mouse_buttons(), timeout=2.0)
        if request.kind is BrowserActionKind.MOUSE_DOWN:
            session._pointer_input_scope = scope

    async def _execute_raw_key(self, session: BrowserUseViewportSession, request: BrowserActionRequest) -> BrowserActionResult:
        requested_key = request.key or request.text or ""
        repeat_count = self._repeat_count(request)
        hold_ms = self._hold_duration_ms(request) if request.kind is BrowserActionKind.KEY_DOWN else 0
        event_type = "keyDown" if request.kind is BrowserActionKind.KEY_DOWN else "keyUp"
        printable = len(requested_key) == 1 and requested_key.isprintable()
        effective_key = self._printable_key_text(request) if printable else requested_key
        if printable:
            code = str(request.params.get("code") or self._printable_key_code(effective_key))
            vk_code = ord(requested_key.upper()) if requested_key.isascii() and requested_key.isalnum() else None
        else:
            browser_use_utils = _current_import_browser_use_module()("browser_use.actor.utils")
            get_key_info = getattr(browser_use_utils, "get_key_info")
            resolved_code, vk_code = get_key_info(requested_key)
            code = str(request.params.get("code") or resolved_code)
        params: dict[str, Any] = {"type": event_type, "key": effective_key, "code": code}
        if vk_code is not None:
            params["windowsVirtualKeyCode"] = vk_code
        modifier_value = self._modifier_value(request.modifiers)
        own_bit = self._modifier_value([requested_key])
        if event_type == "keyDown":
            modifier_value |= own_bit
        else:
            modifier_value &= ~own_bit
        params["modifiers"] = modifier_value
        if event_type == "keyDown" and not (modifier_value & 7):
            if printable:
                params["text"] = effective_key
                params["unmodifiedText"] = requested_key
            elif requested_key == "Enter":
                params.update(text="\r", unmodifiedText="\r")
        for iteration in range(repeat_count):
            if event_type == "keyDown":
                # Register before dispatch: cancellation can arrive after Chromium
                # received the event but before its acknowledgement is delivered.
                session._held_browser_keys[code] = {**params, "target_id": getattr(session.browser_session, "agent_focus_target_id", None)}
            await self._send_cdp(session, "Input", "dispatchKeyEvent", params)
            if event_type == "keyUp":
                session._held_browser_keys.pop(code, None)
            if hold_ms > 0 and request.kind is BrowserActionKind.KEY_DOWN and iteration == repeat_count - 1:
                await asyncio.sleep(hold_ms / 1000.0)
                key_up_params = dict(params)
                key_up_params["type"] = "keyUp"
                key_up_params.pop("text", None)
                key_up_params.pop("unmodifiedText", None)
                key_up_params["modifiers"] = modifier_value & ~own_bit
                await self._send_cdp(session, "Input", "dispatchKeyEvent", key_up_params)
                session._held_browser_keys.pop(code, None)
        return BrowserActionResult(
            kind=request.kind,
            success=True,
            payload={
                "key": requested_key,
                "effective_key": effective_key,
                "code": code,
                "event_type": event_type,
                "modifiers": list(request.modifiers),
                "modifier_value": modifier_value,
                "repeat": repeat_count,
                "hold_ms": hold_ms,
            },
        )

    async def _execute_drag_and_drop(self, session: BrowserUseViewportSession, request: BrowserActionRequest) -> BrowserActionResult:
        params = dict(request.params or {})
        source_payload = self._target_payload_from_drag_params(params.get("source"), params.get("source_ref") or params.get("sourceRef"), params.get("source_hint"))
        target_payload = self._target_payload_from_drag_params(params.get("target"), params.get("target_ref") or params.get("targetRef"), params.get("target_hint"))
        sx, sy, source = await self._resolve_drag_endpoint(session, source_payload)
        tx, ty, target = await self._resolve_drag_endpoint(session, target_payload)
        verification_payload = await self._execute_html5_drag_and_drop(
            session,
            source_payload=source_payload,
            target_payload=target_payload,
        )
        verification_result = verification_payload if isinstance(verification_payload, dict) else {}
        verification = (
            verification_result.get("verification")
            if isinstance(verification_result.get("verification"), dict)
            else None
        )
        verified = bool(
            verification_result.get("ok")
            and (
                verification_result.get("verified")
                or (verification or {}).get("changed")
                or (verification or {}).get("body_changed")
            )
        )
        self._store_mouse_position(session, tx, ty)
        payload = {
            "source": source,
            "target": target,
            "from": {"x": sx, "y": sy},
            "to": {"x": tx, "y": ty},
            "verified": verified,
            "verification": verification or {"method": "dom_html5_drag_event", "changed": False},
        }
        if verification_result.get("error"):
            payload["verification"]["error"] = verification_result.get("error")
        error = (
            None
            if verified
            else str(verification_result.get("error") or "drag_and_drop did not produce a verified page state change")
        )
        return BrowserActionResult(kind=request.kind, success=verified, payload=payload, error=error)

    async def execute_action(
        self,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserActionResult:
        assert isinstance(session, BrowserUseViewportSession)
        if not self._is_owner_chrome(session):
            return await self._execute_action_unwrapped(session, request, policy, operator_ai_id=operator_ai_id)
        try:
            result = await self._execute_action_unwrapped(session, request, policy, operator_ai_id=operator_ai_id)
        except Exception as exc:
            ended = self._owner_ended_session_result(session, request, error=exc)
            if ended is not None:
                return ended
            raise
        if not result.success:
            ended = self._owner_ended_session_result(session, request, result=result)
            if ended is not None:
                return ended
        return result

    def _owner_ended_session_result(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        *,
        error: BaseException | None = None,
        result: BrowserActionResult | None = None,
    ) -> BrowserActionResult | None:
        """The owner's browser ended the session while this action ran: say why, typed.

        The owner pressed [Stop] or the debugging bar's Cancel, closed the KAIT window, revoked
        the pairing, or the browser went away. Without this the action fails with whatever the
        closed CDP connection said. Whether the action reached the page before that is unknown,
        so ``side_effect_started`` is None unless the action itself reported it.
        """
        reader = getattr(session, "user_chrome_end_code", None)
        code = reader() if callable(reader) else None
        if code is None:
            return None
        from kait_os_main.services.browser.user_chrome import user_chrome_session_end_error
        from kait_os_main.services.browser.user_chrome_errors import display_safe_error_text

        family_reader = getattr(session, "user_chrome_browser_family", None)
        family = family_reader() if callable(family_reader) else None
        typed = user_chrome_session_end_error(code, family)
        previous = dict(result.payload or {}) if result is not None else {}
        side_effect = previous.get("side_effect_started")
        payload: dict[str, Any] = {
            "error_code": typed.error_code,
            "end_reason": code,
            "side_effect_started": side_effect if isinstance(side_effect, bool) else None,
            "recovery": dict(typed.recovery),
            "underlying_error": display_safe_error_text(error if error is not None else (result.error if result is not None else None)),
        }
        return BrowserActionResult(kind=request.kind, success=False, payload=payload, error=str(typed))

    async def _execute_action_unwrapped(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserActionResult:
        if is_browser_modal_response_action(request.kind):
            # A dialog answer never prepares pointer/keyboard state first: releasing a held
            # button on a paused tab waits for an ACK the dialog itself is withholding.
            return await self._execute_dialog_action(session, request)
        explicit_target = _normalize_text(request.params.get("target_id") or request.params.get("targetId"))
        tab_kinds = {BrowserActionKind.TAB_NEW, BrowserActionKind.TAB_SELECT, BrowserActionKind.TAB_CLOSE}
        try:
            focused_target = _normalize_text(getattr(session.browser_session, "agent_focus_target_id", None))
        except RuntimeError:
            focused_target = None
        if (
            explicit_target is None
            or explicit_target == focused_target
            or request.kind in tab_kinds
            or _EXPLICIT_BROWSER_USE_TARGET.get() == explicit_target
        ):
            # The focused tab keeps the established path; mutation admission binds its generation.
            return await self._execute_action_in_frame(session, request, policy, operator_ai_id=operator_ai_id)
        raw_generation = request.params.get("target_generation", request.params.get("targetGeneration"))
        target_generation = request.target_generation if request.target_generation is not None else (
            raw_generation if type(raw_generation) is int and raw_generation > 0 else None
        )
        try:
            async with self.explicit_target_scope(session, explicit_target, target_generation, policy):
                return await self._execute_action_in_frame(session, request, policy, operator_ai_id=operator_ai_id)
        except BrowserTargetResolutionError as exc:
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={"error_code": exc.error_code, **(exc.payload or {})},
                error=str(exc),
            )

    async def _execute_action_in_frame(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserActionResult:
        """Run the action with its DOM target scripts scoped to the target's frame document."""
        try:
            path = browser_frame_path_for_request(request)
            if path and not self._supports_direct_cdp(session):
                raise BrowserFrameUnsupportedError(
                    "Frame control needs the connected Chromium CDP transport",
                    payload={"error_code": BrowserFrameUnsupportedError.error_code, "reason": "frame_cdp_unavailable", "side_effect_started": False},
                )
        except (ValueError, BrowserTargetResolutionError) as exc:
            payload = {"error_code": getattr(exc, "error_code", "browser_frame_invalid"), "side_effect_started": False, **(getattr(exc, "payload", None) or {})}
            return BrowserActionResult(kind=request.kind, success=False, payload=payload, error=str(exc))
        if not path:
            return await self._execute_action_reporting_dialogs(session, request, policy, operator_ai_id=operator_ai_id)
        async with self._frame_scope(path):
            return await self._execute_action_reporting_dialogs(session, request, policy, operator_ai_id=operator_ai_id)

    async def _execute_action_reporting_dialogs(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserActionResult:
        """Run the action; report JavaScript dialogs the isolated runtime answered meanwhile.

        Browser-Use answers each dialog the instant it opens (alert/confirm/beforeunload
        OK, prompt Cancel), so the action that opened one is where the AI must learn it.
        """
        if is_browser_modal_response_action(request.kind):
            return await self._execute_action_in_scope(session, request, policy, operator_ai_id=operator_ai_id)
        if request.kind in {BrowserActionKind.TAB_NEW, BrowserActionKind.TAB_CLOSE}:
            # Another tab's dialog does not stop creating or closing a tab.
            return await self._execute_action_in_scope(session, request, policy, operator_ai_id=operator_ai_id)
        if request.kind is BrowserActionKind.GET_STATE:
            blocked_state = self._blocking_dialog_payload(session, kind=request.kind.value)
            if blocked_state is not None:
                return await self._state_while_dialog_open(session, request, blocked_state)
        if request.kind is BrowserActionKind.TAB_SELECT:
            # Selecting into a held tab stalls Browser-Use's event bus (measured 2026-09-23).
            blocked = self._blocking_dialog_payload(
                session, kind=request.kind.value,
                target_id=_normalize_text(request.params.get("target_id") or request.params.get("targetId")),
            )
            if blocked is not None:
                return BrowserActionResult(kind=request.kind, success=False, payload=blocked, error=str(blocked.get("hint")))
            return await self._execute_action_in_scope(session, request, policy, operator_ai_id=operator_ai_id)
        session._pointer_visibility_report = None
        try:
            outcome = await self._run_page_work(
                session,
                kind=request.kind.value,
                work=lambda: self._execute_action_guarding_file_choosers(session, request, policy, operator_ai_id=operator_ai_id),
            )
        except DialogHeldError as held:
            return BrowserActionResult(kind=request.kind, success=False, payload=dict(held.payload), error=str(held))
        result = outcome.result
        annotations: dict[str, object] = dict(outcome.annotations)
        visibility_report = getattr(session, "_pointer_visibility_report", None)
        if isinstance(visibility_report, dict):
            # Decision D5: the owner's hidden tab still receives real input; the result
            # says it was hidden and how long observing it took, instead of pretending.
            annotations["visibility"] = visibility_report
            session._pointer_visibility_report = None
        if not isinstance(result, BrowserActionResult) or not annotations:
            return result
        return replace(result, payload={**dict(result.payload or {}), **annotations})

    async def _execute_action_guarding_file_choosers(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> object:
        """Catch a file chooser this action opens and name the input it belongs to.

        Contract C2: the caller then uploads to that element_token. Clicking the
        control again would press it twice, and a menu item would already be gone.
        """
        result, annotations = await browser_use_file_chooser.guard_action(
            self._file_chooser_ports(session),
            kind=request.kind,
            run=lambda: self._execute_action_in_scope(session, request, policy, operator_ai_id=operator_ai_id),
            # Contract C3: the guard needs the target to refuse a click it cannot cover.
            request=request,
        )
        if not isinstance(result, BrowserActionResult) or not annotations:
            return result
        return replace(result, payload=browser_use_file_chooser.merge_annotations(dict(result.payload or {}), annotations))

    async def _execute_action_in_scope(
        self,
        session: BrowserUseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserActionResult:
        background_target_id = self._background_target_id(session)
        if background_target_id is not None and request.kind is BrowserActionKind.OVERVIEW:
            return BrowserActionResult(
                kind=request.kind,
                success=False,
                payload={"error_code": BrowserBackgroundTargetUnsupportedError.error_code, "target_id": background_target_id, "side_effect_started": False},
                error="Page overview scroll-captures the visible tab only; select the tab first.",
            )
        if not is_browser_modal_response_action(request.kind):
            # Inside the target scope: a modal answer must not wait on anything.
            await self._ensure_target_observation(session)
        if request.kind not in {BrowserActionKind.FIND, BrowserActionKind.CONSOLE}:
            request = await self._prepare_keyboard_request(session, request, operator_ai_id)
            await self._prepare_pointer_request(session, request, operator_ai_id)
        try:
            action_probe_before = await self._read_action_probe(session) if self._requires_post_action_settle(request) else None
        except (Exception, asyncio.CancelledError):
            await self._release_keyboard_after_failure(session)
            raise
        coordinate_transform = None
        if (
            action_probe_before is not None
            and request.kind in {BrowserActionKind.CLICK, BrowserActionKind.DOUBLE_CLICK}
            and request.target is None
            and request.ref_hint is None
            and request.x is not None
            and request.y is not None
        ):
            coordinate_transform = clamp_coordinate_transform(
                request.x,
                request.y,
                build_display_snapshot(action_probe_before),
            )
            if coordinate_transform is not None:
                request = replace(
                    request,
                    x=coordinate_transform.resolved_x,
                    y=coordinate_transform.resolved_y,
                )
        if (
            request.kind is BrowserActionKind.UPLOAD
            and request.target is None
            and request.ref_hint is None
            and request.x is not None
            and request.y is not None
        ):
            # upload has no post-action settle, so its probe is read here only.
            coordinate_transform = clamp_coordinate_transform(
                request.x, request.y, build_display_snapshot(await self._read_action_probe(session)),
            )
            if coordinate_transform is not None:
                request = replace(request, x=coordinate_transform.resolved_x, y=coordinate_transform.resolved_y)

        try:
            if request.kind in {BrowserActionKind.CONSOLE, BrowserActionKind.EMULATE}:
                payload = await self._automation_feature(session, request.kind.value, dict(request.params))
                return BrowserActionResult(kind=request.kind, success=payload.get("success") is True, payload={key: value for key, value in payload.items() if key != "error"}, error=payload.get("error"))
            if request.kind is BrowserActionKind.FIND:
                from kait_os_main.services.browser.snapshot.dom import build_find_browser_targets_script
                target = self._semantic_target_payload(request) if request.target or request.ref_hint else {"selector": request.selector} if request.selector else {"text": request.text}
                script = build_find_browser_targets_script(target=target, limit=request.params.get("limit", 20))
                payload = await self._execute_dom_eval(session, script)
                frame_selectors = [hop.selector for hop in _BROWSER_USE_FRAME_PATH.get()]
                if frame_selectors and all(frame_selectors):
                    payload = with_find_frame_selector(payload, frame_selectors)
                if not isinstance(payload, dict) or payload.get("ok") is not True:
                    payload = payload if isinstance(payload, dict) else {}
                    payload = {**payload, "error": payload.get("error") or "Browser find returned an invalid payload"}
                return _command_result(request.kind, payload)

            if request.kind is BrowserActionKind.NAVIGATE:
                requested_url = request.url or ""
                destination_scope = browser_destination_scope_for_explicit_request(requested_url, source="explicit_navigate")
                resolved_ips = await resolve_browser_navigation_addresses(
                    requested_url,
                    allow_local_targets=destination_scope.allows_local_targets,
                )
                assert_browser_navigation_allowed(
                    requested_url,
                    policy,
                    resolved_ips=resolved_ips,
                    allow_local_targets=destination_scope.allows_local_targets,
                )
                route_guard = await browser_use_navigation_guard.install_navigation_route_guard(self._navigation_guard_runtime(session), policy, requested_url=requested_url)
                if requested_url.lower() != 'about:blank' and not (
                    route_guard.get("installed") and route_guard.get("callback_registered")
                ):
                    raise BrowserNavigationGuardViolation(
                        message="Browser navigation route guard is unavailable for network navigation",
                        url=requested_url,
                        reason=str(route_guard.get("reason") or "route_guard_unavailable"),
                        error_code="browser_navigation_guard_unavailable",
                        details={"runtime": "browser_use"},
                    )
                try:
                    if background_target_id is not None:
                        payload = await self._navigate_background_target(session, requested_url, request.timeout_ms)
                    else:
                        payload = await session.navigate_to_url(requested_url)
                except (RuntimeError, OSError) as exc:
                    return BrowserActionResult(
                        kind=request.kind,
                        success=False,
                        payload={
                            "error_code": "browser_navigation_failed",
                            "url": requested_url,
                            "runtime": "browser_use",
                        },
                        error=str(exc),
                    )
                if action_probe_before is not None:
                    payload.update(await browser_use_action_settle.wait_for_post_action_settle(self._action_settle_runtime(session), baseline=action_probe_before))
                final_url = payload.get("current_url") or payload.get("url")
                assert_browser_navigation_final_url_allowed(
                    request.url,
                    final_url,
                    policy,
                    allow_local_targets=destination_scope.allows_local_targets,
                )
                if final_url:
                    payload["final_url"] = final_url
                if route_guard.get("installed"):
                    payload["navigation_route_guard"] = {
                        "installed": True,
                        "method": route_guard.get("method"),
                        "callback_registered": bool(route_guard.get("callback_registered")),
                    }
                if coordinate_transform is not None:
                    payload["coordinate_transform"] = coordinate_transform.to_dict()
                return BrowserActionResult(kind=request.kind, success=True, payload=payload)

            if request.kind is BrowserActionKind.OVERVIEW:
                try:
                    payload = await self._execute_page_overview_action(session, request)
                except BrowserPageOverviewCaptureError as exc:
                    return BrowserActionResult(
                        kind=request.kind,
                        success=False,
                        payload={
                            "error_code": exc.error_code,
                            "render_status": "capture_failed",
                            "partial": True,
                            "capture": dict(exc.provenance),
                            "side_effect_started": True,
                            "recovery": {
                                "safe_retry": False,
                                "next_action": "observe_state_before_retry",
                                "reason": "overview_scroll_and_lazy_handlers_may_have_run",
                            },
                        },
                        error=str(exc),
                    )
                return BrowserActionResult(kind=request.kind, success=True, payload=payload)

            if request.kind is BrowserActionKind.SCREENSHOT:
                raw_full_page = request.params.get("full_page", request.params.get("fullPage", request.params.get("full", False)))
                if isinstance(raw_full_page, str):
                    full_page = raw_full_page.strip().lower() in {"1", "true", "yes", "on"}
                else:
                    full_page = bool(raw_full_page)
                raw_resize_to_coordinate_space = request.params.get(
                    "resize_to_coordinate_space",
                    request.params.get("resizeToCoordinateSpace", True),
                )
                if isinstance(raw_resize_to_coordinate_space, str):
                    resize_to_coordinate_space = raw_resize_to_coordinate_space.strip().lower() not in {
                        "0",
                        "false",
                        "no",
                        "off",
                        "",
                    }
                else:
                    resize_to_coordinate_space = bool(raw_resize_to_coordinate_space)
                element_clip = request.params.get("element_clip")
                region_requested = (
                    request.params.get("clip") is not None
                    or element_clip is not None
                    or request.params.get("scale", 1) != 1
                )
                if region_requested:
                    if full_page:
                        raise ValueError("Region capture uses viewport CSS coordinates; full_page and clip/scale cannot be combined")
                    resize_to_coordinate_space = False
                try:
                    if background_target_id is not None:
                        if full_page:
                            raise BrowserBackgroundTargetUnsupportedError(
                                "Full-page screenshots of a background tab are not supported; select the tab first.",
                                payload={"target_id": background_target_id, "side_effect_started": False},
                            )
                        payload = await self._background_screenshot_artifact(
                            session,
                            resize_to_coordinate_space=resize_to_coordinate_space,
                            capture_timeout_ms=request.timeout_ms,
                        )
                    else:
                        payload = await session.capture_screenshot_artifact(
                            full_page=full_page,
                            resize_to_coordinate_space=resize_to_coordinate_space,
                            capture_timeout_ms=request.timeout_ms,
                        )
                except BrowserScreenshotFrameTimeoutError as starved:
                    return await self._screenshot_frame_timeout_result(
                        session, request, starved, background_target_id=background_target_id,
                    )
                payload.setdefault("full_page", full_page)
                payload.setdefault("resize_to_coordinate_space", resize_to_coordinate_space)
                if region_requested:
                    from kait_os_main.services.browser.runtime_artifacts import (
                        BrowserScreenshotRegionError,
                        materialize_browser_screenshot_region,
                    )
                    try:
                        payload = materialize_browser_screenshot_region(
                            session.session_id, payload,
                            clip=request.params.get("clip"), scale=request.params.get("scale", 1),
                            element_clip=element_clip,
                        )
                    except BrowserScreenshotRegionError as exc:
                        failure = exc.to_failure_payload()
                        return BrowserActionResult(
                            kind=request.kind,
                            success=False,
                            payload={key: value for key, value in failure.items() if key != "error"},
                            error=str(exc),
                        )
                return BrowserActionResult(kind=request.kind, success=True, payload=payload)

            if request.kind is BrowserActionKind.GET_STATE:
                payload = (
                    {"success": True, "connected": True, "background_target": True}
                    if background_target_id is not None
                    else await session.get_live_state_result()
                )
                probe = await self._read_action_probe(session)
                self._apply_action_probe(session, probe)
                visibility = probe.get("document_visibility")
                render_observation = {
                    "document_visibility": visibility if visibility in ("visible", "hidden") else "unknown",
                }
                if visibility == "hidden":
                    render_observation["animation_frame_verification"] = "unavailable_while_hidden"
                payload["render_observation"] = render_observation
                for source_key, payload_key in (
                    ("url", "url"),
                    ("title", "title"),
                    ("interactive_elements", "interactive_elements"),
                    ("tab_count", "tab_count"),
                    ("target_id", "target_id"),
                    ("text_excerpt", "text_excerpt"),
                    ("text_length", "text_length"),
                ):
                    value = probe.get(source_key)
                    if value not in (None, ""):
                        payload[payload_key] = value
                payload["content"] = (
                    f"Title: {payload.get('title') or ''}\n"
                    f"URL: {payload.get('url') or ''}\n"
                    f"Tabs: {payload.get('tab_count') or 0}\n"
                    f"Interactive elements: {payload.get('interactive_elements') or 0}"
                )
                display_snapshot = build_display_snapshot(probe)
                if display_snapshot is not None:
                    payload["display_snapshot"] = display_snapshot.to_dict()
                state_controller = self._dialog_controller(session)
                if state_controller is not None:
                    payload["observed"] = {"dialogs": state_controller.pending_payload()}
                current_target_id = _normalize_text(
                    payload.get("target_id")
                    or payload.get("current_target_id")
                    or dict(getattr(session, "state", {}) or {}).get("current_target_id")
                )
                target_generation = _observe_browser_use_target(session, current_target_id)
                if target_generation is not None:
                    payload["target_generation"] = target_generation
                return BrowserActionResult(
                    kind=request.kind,
                    success=bool(payload.get("success")),
                    payload={key: value for key, value in payload.items() if key not in {"success", "error"}},
                    error=_normalize_text(payload.get("error")),
                )

            if request.kind in {BrowserActionKind.MOUSE_MOVE, BrowserActionKind.MOUSE_DOWN, BrowserActionKind.MOUSE_UP, BrowserActionKind.MOUSE_WHEEL}:
                return await self._execute_raw_mouse(session, request)

            if request.kind in {BrowserActionKind.KEY_DOWN, BrowserActionKind.KEY_UP}:
                result = await self._execute_raw_key(session, request)
                if action_probe_before is not None and result.success:
                    settle_payload = await browser_use_action_settle.wait_for_post_action_settle(self._action_settle_runtime(session), baseline=action_probe_before)
                    result = BrowserActionResult(
                        kind=result.kind,
                        success=result.success,
                        payload={**result.payload, **settle_payload},
                        error=result.error,
                    )
                return result

            if request.kind is BrowserActionKind.DRAG_AND_DROP:
                if self._drag_descriptor_is_broad(dict(request.params.get("source") or {})) or self._drag_descriptor_is_broad(dict(request.params.get("target") or {})):
                    return BrowserActionResult(
                        kind=request.kind,
                        success=False,
                        payload={"error_code": "browser_target_too_broad", "retry_hint": "Retry drag_and_drop with target.selector or snapshot refs."},
                        error="drag_and_drop target is too broad; retry with selector or snapshot refs",
                    )
                return await self._execute_drag_and_drop(session, request)

            if request.kind is BrowserActionKind.HOVER:
                return await self._execute_hover(session, request)

            if request.kind is BrowserActionKind.CHECK:
                return await self._execute_check_toggle(session, request, desired_checked=True)

            if request.kind is BrowserActionKind.UNCHECK:
                return await self._execute_check_toggle(session, request, desired_checked=False)

            if request.kind is BrowserActionKind.UPLOAD:
                upload = await self._execute_upload(session, request)
                if coordinate_transform is None:
                    return upload
                return replace(upload, payload={**dict(upload.payload or {}), "coordinate_transform": coordinate_transform.to_dict()})

            if request.kind in {BrowserActionKind.TAB_NEW, BrowserActionKind.TAB_SELECT, BrowserActionKind.TAB_CLOSE}:
                return await self._execute_tab_action(session, request, policy)

            if request.kind is BrowserActionKind.RESIZE:
                return await self._execute_resize(session, request)

            if request.kind in {BrowserActionKind.DIALOG_ACCEPT, BrowserActionKind.DIALOG_DISMISS}:
                return await self._execute_dialog_action(session, request, action_probe_before=action_probe_before)

            if request.kind in {BrowserActionKind.CLICK, BrowserActionKind.DOUBLE_CLICK}:
                if request.params.get("click_count", 1) > 1 and not self._supports_direct_cdp(session):
                    return BrowserActionResult(kind=request.kind, success=False, payload={"error_code": "browser_native_multiclick_unavailable"}, error="Native multi-click requires the connected Chromium input transport")
                if request.modifiers and not self._supports_direct_cdp(session):
                    return BrowserActionResult(kind=request.kind, success=False, payload={"error_code": "browser_modifier_click_unavailable", "side_effect_started": False}, error="Modifier clicks require the connected Chromium input transport")
                display_snapshot = build_display_snapshot(action_probe_before)
                resolved_target = None
                if request.ref_hint is not None or request.target is not None:
                    live_target = await self._resolve_live_target(
                        session,
                        request,
                        focus=request.kind is BrowserActionKind.DOUBLE_CLICK,
                        source="snapshot_ref" if request.ref_hint is not None else "semantic",
                    )
                    resolved_target = live_target.resolved_target_payload(display_snapshot=display_snapshot)
                    if self._supports_direct_cdp(session):
                        live_target, aim_note, aim_failure = await self._aim_click_at_target(
                            session, request, live_target, focus=request.kind is BrowserActionKind.DOUBLE_CLICK,
                        )
                        if aim_failure is not None:
                            return _command_result(request.kind, {**aim_failure, "resolved_target": resolved_target})
                        resolved_target = live_target.resolved_target_payload(display_snapshot=display_snapshot)
                        payload = await self._dispatch_mouse_click(
                            session,
                            x=int(live_target.payload.get("x") or 0),
                            y=int(live_target.payload.get("y") or 0),
                            button=request.button or "left",
                            double=request.kind is BrowserActionKind.DOUBLE_CLICK,
                            click_count=request.params.get("click_count"),
                            modifiers=self._modifier_value(request.modifiers),
                        )
                        if aim_note:
                            payload.update(aim_note)
                    elif request.kind is BrowserActionKind.DOUBLE_CLICK:
                        payload = await self._execute_dom_eval(
                            session,
                            (
                                "(() => {"
                                "const el = document.activeElement;"
                                "if (!(el instanceof Element)) return { ok: false, error: 'No focused element for double click' };"
                                "el.dispatchEvent(new MouseEvent('dblclick', { bubbles: true, cancelable: true, view: window }));"
                                "return { ok: true };"
                                "})();"
                            ),
                        )
                        payload = payload if isinstance(payload, dict) else {"ok": False, "error": "Double click target payload was invalid"}
                    else:
                        payload = await session.execute_browser_use_command(
                            "click",
                            {"args": [int(live_target.payload.get("x") or 0), int(live_target.payload.get("y") or 0)]},
                        )
                else:
                    if self._supports_direct_cdp(session):
                        payload = await self._dispatch_mouse_click(
                            session,
                            x=int(request.x or 0),
                            y=int(request.y or 0),
                            button=request.button or "left",
                            double=request.kind is BrowserActionKind.DOUBLE_CLICK,
                            click_count=request.params.get("click_count"),
                            modifiers=self._modifier_value(request.modifiers),
                        )
                    else:
                        args = [int(request.x or 0), int(request.y or 0)]
                        payload = await session.execute_browser_use_command("click", {"args": args})
                if coordinate_transform is not None:
                    payload["coordinate_transform"] = coordinate_transform.to_dict()
                if resolved_target is not None:
                    payload["resolved_target"] = resolved_target
                if action_probe_before is not None and _command_succeeded(payload):
                    payload.update(await browser_use_action_settle.wait_for_post_action_settle(self._action_settle_runtime(session), baseline=action_probe_before))
                return _command_result(request.kind, payload)

            if request.kind is BrowserActionKind.TYPE:
                display_snapshot = build_display_snapshot(action_probe_before)
                if request.ref_hint is not None or request.target is not None:
                    live_target = await self._resolve_live_target(
                        session,
                        request,
                        focus=True,
                        source="snapshot_ref" if request.ref_hint is not None else "semantic",
                    )
                    if self._supports_text_entry_target(live_target.payload):
                        payload = await self._execute_target_type(session, request, live_target)
                    else:
                        payload = await self._execute_non_text_target_type(session, request, live_target)
                    payload["resolved_target"] = live_target.resolved_target_payload(display_snapshot=display_snapshot)
                else:
                    payload = await self._execute_focus_routed_type(session, request)
                if action_probe_before is not None and _command_succeeded(payload):
                    payload.update(await browser_use_action_settle.wait_for_post_action_settle(self._action_settle_runtime(session), baseline=action_probe_before))
                return _command_result(request.kind, payload)

            if request.kind in {BrowserActionKind.KEY, BrowserActionKind.PRESS}:
                display_snapshot = build_display_snapshot(action_probe_before)
                if request.target is not None or request.ref_hint is not None:
                    live_target = await self._resolve_live_target(
                        session,
                        request,
                        focus=True,
                        source="snapshot_ref" if request.ref_hint is not None else "semantic",
                    )
                    if self._supports_direct_cdp(session) and self._supports_printable_key(request):
                        focus_details = await self._ensure_focus_for_resolved_target(session, live_target)
                        if focus_details.get("focus_acquired"):
                            payload = await self._execute_printable_press_key(session, request)
                        else:
                            payload = {"error": "Focused target could not be verified before printable key input"}
                        payload.update(focus_details)
                    elif self._supports_direct_cdp(session) and self._supports_fast_discrete_key(request):
                        payload = await self._execute_fast_press_key(session, request)
                        payload.update(await self._ensure_focus_for_resolved_target(session, live_target))
                    else:
                        payload = {"sent": _to_browser_use_key(request), "repeat": self._repeat_count(request)}
                        for _ in range(self._repeat_count(request)):
                            command_result = await session.execute_browser_use_command("keys", {"keys": _to_browser_use_key(request)})
                            if isinstance(command_result, dict):
                                payload.update(command_result)
                        payload.update(await self._ensure_focus_for_resolved_target(session, live_target))
                    payload["resolved_target"] = live_target.resolved_target_payload(display_snapshot=display_snapshot)
                else:
                    if self._supports_direct_cdp(session) and self._supports_printable_key(request):
                        page_focus = await self._focus_page_for_key_action(session)
                        payload = await self._execute_printable_press_key(session, request)
                        payload["pre_key_focus"] = page_focus
                    elif self._supports_direct_cdp(session) and self._supports_fast_discrete_key(request):
                        page_focus = await self._focus_page_for_key_action(session)
                        payload = await self._execute_fast_press_key(session, request)
                        payload["pre_key_focus"] = page_focus
                    else:
                        payload = {"sent": _to_browser_use_key(request), "repeat": self._repeat_count(request)}
                        for _ in range(self._repeat_count(request)):
                            command_result = await session.execute_browser_use_command("keys", {"keys": _to_browser_use_key(request)})
                            if isinstance(command_result, dict):
                                payload.update(command_result)
                if action_probe_before is not None and _command_succeeded(payload):
                    if payload.get("execution_mode") in {"cdp_fast_path", "cdp_printable_key"}:
                        payload.update(await browser_use_action_settle.build_reduced_post_action_payload(self._action_settle_runtime(session), baseline=action_probe_before))
                    else:
                        payload.update(await browser_use_action_settle.wait_for_post_action_settle(self._action_settle_runtime(session), baseline=action_probe_before))
                return _command_result(request.kind, payload)

            if request.kind is BrowserActionKind.SELECT:
                if request.ref_hint is not None:
                    payload = await self._execute_target_select(session, request)
                elif request.target is not None:
                    payload = await self._execute_target_select(session, request)
                else:
                    payload = {"error": "Select requires target/ref"}
                if action_probe_before is not None and _command_succeeded(payload):
                    payload.update(await browser_use_action_settle.wait_for_post_action_settle(self._action_settle_runtime(session), baseline=action_probe_before))
                return _command_result(request.kind, payload)

            if request.kind is BrowserActionKind.FILL:
                from kait_os_main.services.browser.form_controls import exact_element_expression

                results: list[dict[str, Any]] = []
                # One identity per frame document: fields of one form may live in different frames.
                document_identities: dict[tuple[Any, ...], Any] = {}
                initial_target_id = getattr(session.browser_session, "agent_focus_target_id", None)
                identity_script = "(() => ({document_token: window.__KAIT_BROWSER_ELEMENT_TOKENS__?.document_token, url: location.href}))()"
                for index, field in enumerate(request.fields):
                    is_select = field.type in {"combobox", "select", "listbox", "option"}
                    is_boolean = field.type in {"checkbox", "radio", "switch"}
                    text_value = "" if field.value is None else str(field.value)
                    select_values = tuple(field.value) if isinstance(field.value, list) else (text_value,)
                    field_kind = BrowserActionKind.TYPE
                    command = "direct_value_set"
                    if is_select:
                        field_kind, command = BrowserActionKind.SELECT, "select"
                    elif is_boolean:
                        field_kind = BrowserActionKind.CHECK if field.value else BrowserActionKind.UNCHECK
                        command = field_kind.value
                    field_request = BrowserActionRequest(
                        kind=field_kind, ref=field.ref, target=field.target, ref_hint=field.ref_hint,
                        values=select_values if is_select else (), text=text_value,
                    )
                    mutation_attempted = False
                    frame_token = None
                    try:
                        field_path = browser_frame_path_for_field(field)
                        if field_path and not self._supports_direct_cdp(session):
                            raise BrowserFrameUnsupportedError(
                                "Frame control needs the connected Chromium CDP transport",
                                payload={"error_code": BrowserFrameUnsupportedError.error_code, "reason": "frame_cdp_unavailable", "side_effect_started": False},
                            )
                        frame_token = _BROWSER_USE_FRAME_PATH.set(field_path)
                        identity_key = tuple(tuple(sorted(hop.to_payload().items())) for hop in field_path)
                        document_identity = document_identities.get(identity_key)
                        if getattr(session.browser_session, "agent_focus_target_id", None) != initial_target_id or (
                            document_identity is not None and await self._execute_dom_eval(session, identity_script) != document_identity
                        ):
                            raise BrowserTargetResolutionError("Browser document changed during fill", payload={"error_code": "browser_target_changed", "side_effect_started": False})
                        # Resolve without focus/input, then bind every helper to the
                        # exact element. A replacement must never inherit its selector.
                        resolved = await self._resolve_dom_target(session, field_request, focus=False)
                        token = resolved.get("element_token")
                        if not token:
                            raise BrowserTargetResolutionError("Fill requires an exact live element token")
                        current_identity = await self._execute_dom_eval(session, identity_script)
                        if not isinstance(current_identity, dict) or not current_identity.get("document_token"):
                            raise BrowserTargetResolutionError("Fill document identity could not be verified")
                        if document_identity is None:
                            document_identity = document_identities[identity_key] = current_identity
                        elif current_identity != document_identity:
                            raise BrowserTargetResolutionError("Browser document changed during fill", payload={"error_code": "browser_target_changed", "side_effect_started": False})
                        if is_select:
                            type_guard = "if (!(el instanceof HTMLSelectElement)) return {ok:false,error:'Select field requires a native select'};"
                        elif is_boolean:
                            type_guard = "if (!(el instanceof HTMLInputElement) || !['checkbox','radio'].includes(el.type)) return {ok:false,error:'Boolean field requires a native checkbox or radio'};"
                            if not field.value:
                                type_guard += "if (el.type === 'radio' && el.checked) return {ok:false,error:'A checked radio cannot be unchecked by clicking',error_code:'browser_target_not_actionable'};"
                        else:
                            type_guard = "if (!(el instanceof HTMLTextAreaElement || el.isContentEditable || (el instanceof HTMLInputElement && !['button','submit','reset','checkbox','radio','file','image','range','color','hidden'].includes(el.type)))) return {ok:false,error:'Field is not text editable'};"
                            type_guard += "if (el.readOnly || el.getAttribute('aria-readonly') === 'true') return {ok:false,error:'Field is readonly',error_code:'browser_target_not_editable'};"
                        preflight = await self._execute_dom_eval(session, "(() => { const el = " + exact_element_expression(token) + ";" +
                            "if (!(el instanceof Element) || !el.isConnected) return {ok:false,error:'Fill target was replaced',error_code:'browser_snapshot_ref_stale'};" +
                            "if (el.matches(':disabled') || el.closest('[inert], [aria-disabled=\"true\"]')) return {ok:false,error:'Fill target is disabled or inert',error_code:'browser_target_not_actionable'};" +
                            type_guard + "return {ok:true}; })()")
                        if not isinstance(preflight, dict) or preflight.get("ok") is not True:
                            detail = preflight if isinstance(preflight, dict) else {}
                            raise BrowserTargetResolutionError(str(detail.get("error") or "Fill preflight failed"), payload={**detail, "side_effect_started": False})
                        field_request = replace(field_request, ref=None, ref_hint=None, target=BrowserActionTarget(element_token=token))
                        if not is_select:
                            # Existing text/check helpers operate on activeElement.
                            # Reject focus-handler redirection before handing off.
                            await self._resolve_dom_target(session, field_request, focus=True)
                            focus_guard = await self._execute_dom_eval(session, "(() => { const el = " + exact_element_expression(token) + "; return Boolean(el?.isConnected && document.activeElement === el && !el.matches(':disabled') && !el.closest('[inert], [aria-disabled=\"true\"]')); })()")
                            if focus_guard is not True:
                                raise BrowserTargetResolutionError("Exact fill target did not retain focus", payload={"error_code": "browser_target_not_actionable", "side_effect_started": False})
                        mutation_attempted = True
                        if is_select:
                            fill_payload = await self._execute_target_select(session, field_request)
                            field_success = fill_payload.get("ok") is True
                        elif is_boolean:
                            toggled = await self._execute_check_toggle(session, field_request, desired_checked=bool(field.value))
                            fill_payload = {**toggled.payload, "verification": {"verified": toggled.success, "expected": bool(field.value), "actual": toggled.payload.get("checked")}}
                            field_success = toggled.success
                            if toggled.error:
                                fill_payload["error"] = toggled.error
                        else:
                            live_target = await self._resolve_live_target(session, field_request, focus=True, source="semantic")
                            fill_payload = await self._execute_target_fill(session, field_request, live_target)
                            field_success = not fill_payload.get("error") and fill_payload.get("verification", {}).get("verified") is True
                        # A handler may navigate or replace the node during input.
                        # Preserve the field receipt, but never continue on a new page.
                        same_target = getattr(session.browser_session, "agent_focus_target_id", None) == initial_target_id
                        same_document = same_target and await self._execute_dom_eval(session, identity_script) == document_identity
                        connected = await self._execute_dom_eval(session, "Boolean(" + exact_element_expression(token) + "?.isConnected)") if same_document else False
                        if not same_document or not same_target or not connected:
                            fill_payload.update(error="Fill target/document changed during the field", error_code="browser_target_changed")
                            receipt = fill_observation_receipt(text_value, None, observed=False,
                                dispatched=fill_payload.get("side_effect_started"))
                            fill_payload.update(receipt)
                            field_success = False
                        error_text = None if field_success else str(fill_payload.get("error") or "Field value verification failed")
                        result_payload = {"success": field_success, "kind": "fill", "payload": fill_payload}
                        if error_text:
                            result_payload["error"] = error_text
                    except Exception as exc:
                        detail = dict(getattr(exc, "payload", None) or {})
                        detail.setdefault("error_code", getattr(exc, "error_code", "browser_action_verification_failed"))
                        if mutation_attempted:
                            detail.update(fill_observation_receipt(text_value, None, observed=False, dispatched=None))
                            detail.setdefault("side_effect_possible", True)
                        else:
                            detail.setdefault("side_effect_started", False)
                        result_payload = {"success": False, "kind": "fill", "payload": detail, "error": str(exc)}
                        error_text = str(exc)
                    finally:
                        if frame_token is not None:
                            _BROWSER_USE_FRAME_PATH.reset(frame_token)
                    results.append({"ref": field.ref, "type": field.type, "command": command, "result": result_payload})
                    if error_text:
                        # Fail-fast is not rollback: completed field receipts remain
                        # observable and the unattempted suffix is reported explicitly.
                        return BrowserActionResult(kind=request.kind, success=False, error=error_text, payload={
                            "results": results, "completed_count": index, "failed_index": index,
                            "skipped_count": len(request.fields) - index - 1,
                            "error_code": result_payload.get("payload", {}).get("error_code", "browser_action_verification_failed"),
                            "side_effect_started": result_payload.get("payload", {}).get("side_effect_started") if mutation_attempted else (True if index else False),
                            "recovery": {"safe_retry": not mutation_attempted and index == 0, "next_action": "observe_state_before_retry"},
                        })
                return BrowserActionResult(kind=request.kind, success=True, payload={"results": results, "completed_count": len(results), "skipped_count": 0})

            if request.kind is BrowserActionKind.WAIT:
                if request.time_ms is not None:
                    seconds = max(float(request.time_ms), 0.0) / 1000.0
                    await session.dispatch_browser_use_event("WaitEvent", seconds=seconds)
                    return BrowserActionResult(kind=request.kind, success=True, payload={"waited_ms": request.time_ms})
                if request.selector:
                    payload = await session.execute_browser_use_command(
                        "wait",
                        {
                            "wait_command": "selector",
                            "selector": request.selector,
                            "timeout": request.timeout_ms or 30000,
                        },
                    )
                    return BrowserActionResult(
                        kind=request.kind,
                        success=bool(payload.get("found")),
                        payload={key: value for key, value in payload.items() if key != "error"},
                        error=None if payload.get("found") else f"Wait timed out while waiting for selector={request.selector!r}",
                    )
                if request.text:
                    payload = await session.execute_browser_use_command(
                        "wait",
                        {
                            "wait_command": "text",
                            "text": request.text,
                            "timeout": request.timeout_ms or 30000,
                        },
                    )
                    return BrowserActionResult(
                        kind=request.kind,
                        success=bool(payload.get("found")),
                        payload={key: value for key, value in payload.items() if key != "error"},
                        error=None if payload.get("found") else f"Wait timed out while waiting for text={request.text!r}",
                    )
                if request.text_gone:
                    timeout_seconds = (request.timeout_ms or 5000) / 1000.0
                    deadline = asyncio.get_running_loop().time() + timeout_seconds
                    success = False
                    while True:
                        payload = await self._execute_dom_eval(
                            session,
                            f"(() => !(document.body?.innerText?.includes({json.dumps(request.text_gone, ensure_ascii=False)}) ?? false))()",
                        )
                        success = bool(payload)
                        if success or asyncio.get_running_loop().time() >= deadline:
                            break
                        await asyncio.sleep(0.2)
                    return BrowserActionResult(
                        kind=request.kind,
                        success=success,
                        payload={"text_gone": request.text_gone},
                        error=None if success else f"Wait timed out while waiting for text_gone={request.text_gone!r}",
                    )
                if request.url:
                    timeout_seconds = (request.timeout_ms or 5000) / 1000.0
                    deadline = asyncio.get_running_loop().time() + timeout_seconds
                    current_url = None
                    success = False
                    while True:
                        state = await session.get_live_state_result()
                        current_url = _normalize_text(state.get("url"))
                        success = current_url == request.url
                        if success or asyncio.get_running_loop().time() >= deadline:
                            break
                        await asyncio.sleep(0.2)
                    return BrowserActionResult(
                        kind=request.kind,
                        success=success,
                        payload={"url": current_url},
                        error=None if success else f"Wait timed out while waiting for url={request.url!r}",
                    )
                if request.target is not None:
                    timeout_seconds = (request.timeout_ms or 5000) / 1000.0
                    deadline = asyncio.get_running_loop().time() + timeout_seconds
                    last_error = None
                    while True:
                        try:
                            payload = await self._resolve_dom_target(session, request, focus=False)
                            return BrowserActionResult(
                                kind=request.kind,
                                success=True,
                                payload={
                                    "matched": "target",
                                    "target": request.target.to_dict(),
                                    "resolved": {
                                        "role": payload.get("role"),
                                        "name": payload.get("name"),
                                        "x": payload.get("x"),
                                        "y": payload.get("y"),
                                    },
                                },
                            )
                        except RuntimeError as exc:
                            last_error = str(exc)
                        if asyncio.get_running_loop().time() >= deadline:
                            break
                        await asyncio.sleep(0.2)
                    return BrowserActionResult(
                        kind=request.kind,
                        success=False,
                        payload={"target": request.target.to_dict()},
                        error=f"Wait timed out while waiting for {request.describe_wait_condition()}: {last_error or 'target not found'}",
                    )
                raise ValueError(
                    "Unsupported Browser-Use wait request. Use time_ms, selector, url, text, text_gone, or target."
                )

            if request.kind is BrowserActionKind.SCROLL_INTO_VIEW:
                if request.ref_hint is not None:
                    payload = await self._resolve_dom_target(session, request, focus=False)
                    return BrowserActionResult(
                        kind=request.kind,
                        success=True,
                        payload={
                            "element_rect": element_rect_from_payload(payload),
                            "resolved_target": build_resolved_target(
                                payload,
                                source="snapshot_ref",
                                display_snapshot=build_display_snapshot(await self._read_action_probe(session)),
                            ).to_dict()
                        },
                    )
                if request.target is not None:
                    payload = await self._resolve_dom_target(session, request, focus=False)
                    return BrowserActionResult(
                        kind=request.kind,
                        success=True,
                        payload={
                            "target": request.target.to_dict(),
                            "x": payload.get("x"),
                            "y": payload.get("y"),
                            "element_rect": element_rect_from_payload(payload),
                            "resolved_target": build_resolved_target(
                                payload,
                                source="semantic",
                                display_snapshot=build_display_snapshot(await self._read_action_probe(session)),
                            ).to_dict(),
                        },
                    )
                raise ValueError("scrollIntoView requires target/ref")

            if request.kind is BrowserActionKind.SCROLL:
                payload = await self._execute_dom_eval(
                    session,
                    build_browser_page_scroll_script(request.delta_x or 0, request.delta_y or 0),
                )
                if not isinstance(payload, dict):
                    payload = {"error": "Document scroll returned no observation", "error_code": "browser_scroll_not_observed"}
                return _command_result(request.kind, payload)

            if request.kind in {BrowserActionKind.GO_BACK, BrowserActionKind.GO_FORWARD, BrowserActionKind.RELOAD}:
                if background_target_id is not None:
                    history_payload = await self._cdp_history_action(session, request, policy)
                    final_url = _normalize_text(history_payload.get("url"))
                    if history_payload.get("success"):
                        assert_browser_navigation_final_url_allowed(
                            history_payload.get("requested_from_url"),
                            final_url,
                            policy,
                            allow_local_targets=bool(history_payload.pop('_local_history_target', False)),
                        )
                    return BrowserActionResult(
                        kind=request.kind,
                        success=bool(history_payload.get("success")),
                        payload={key: value for key, value in history_payload.items() if key not in {"success", "error"}},
                        error=_normalize_text(history_payload.get("error")),
                    )
                return await self._execute_history_action(session, request, policy, action_probe_before)

            if request.kind is BrowserActionKind.EVALUATE:
                return await self._execute_browser_evaluate(session, request)

            if request.kind is BrowserActionKind.EXECUTE:
                try:
                    value = await self._execute_runtime_expression(session, request.script or request.fn or "")
                except RuntimeError as exc:
                    return BrowserActionResult(kind=request.kind, success=False, payload={}, error=str(exc))
                return BrowserActionResult(kind=request.kind, success=True, payload={"result": value})

            raise ValueError(f"Unsupported BrowserActionKind for Browser-Use adapter: {request.kind.value}")
        except _BrowserPointerPreflightError as exc:
            await self._release_keyboard_after_failure(session)
            return BrowserActionResult(kind=request.kind, success=False, payload=dict(exc.payload), error=str(exc))
        except BrowserTargetResolutionError as exc:
            await self._release_keyboard_after_failure(session)
            payload = {
                "error_code": getattr(exc, "error_code", "browser_target_resolution_failed"),
            }
            if isinstance(getattr(exc, "payload", None), dict):
                payload["resolved_target"] = dict(exc.payload)
            return BrowserActionResult(kind=request.kind, success=False, payload=payload, error=str(exc))
        except (Exception, asyncio.CancelledError):
            await self._release_keyboard_after_failure(session)
            raise

    async def capture_snapshot(
        self,
        session: BaseViewportSession,
        options: BrowserSnapshotOptions,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserSnapshotContract:
        assert isinstance(session, BrowserUseViewportSession)
        outcome = await self._run_page_work(
            session,
            kind="snapshot",
            work=lambda: self._capture_snapshot_page_work(
                session, options, policy, operator_ai_id=operator_ai_id,
            ),
        )
        return outcome.result

    async def _capture_snapshot_page_work(
        self,
        session: BaseViewportSession,
        options: BrowserSnapshotOptions,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserSnapshotContract:
        del policy, operator_ai_id
        assert isinstance(session, BrowserUseViewportSession)
        script = build_electron_dom_snapshot_script(
            max_depth=options.depth,
            interactive_only=options.interactive,
            compact=options.compact,
            root_element_token=options.root_element_token,
        )
        root_frame_path = browser_frame_path_from_tokens(options.root_frame_path)
        if root_frame_path:
            payload = assess_browser_frame_response(await self._frame_execute(session, root_frame_path, script), root_frame_path).result
        else:
            payload = await self._execute_top_dom_eval(session, script)
        if not isinstance(payload, dict):
            raise RuntimeError("Browser-Use DOM snapshot returned an invalid payload")
        if payload.get("ok") is False and payload.get("error_code") == BrowserSnapshotRefStaleError.error_code:
            raise BrowserSnapshotRefStaleError(str(payload.get("error") or "Snapshot root element is stale"))
        nodes = payload.get("nodes")
        if not isinstance(nodes, list):
            raise RuntimeError("Browser-Use DOM snapshot payload is missing nodes")
        if self._supports_direct_cdp(session):
            async def execute_in_frame(path: BrowserFramePath, frame_script: str) -> dict[str, Any]:
                return await self._frame_execute(session, path, frame_script)

            nodes = await expand_browser_snapshot_frames(
                [dict(node) for node in nodes if isinstance(node, dict)],
                execute_in_frame=execute_in_frame,
                build_frame_script=lambda remaining: build_electron_dom_snapshot_script(
                    max_depth=options.depth, node_limit=remaining, interactive_only=options.interactive, compact=options.compact,
                ),
                node_limit=BROWSER_SNAPSHOT_NODE_LIMIT,
                base_path=root_frame_path,
            )
        if root_frame_path:
            # A frame subtree still describes the page: identity is the top document's.
            top = await self._execute_top_dom_eval(session, "(() => ({ url: location.href, title: document.title || '' }))()")
            payload = {**payload, **(top if isinstance(top, dict) else {})}
        snapshot_target_id = _normalize_text(payload.get("target_id") or payload.get("targetId")) or _EXPLICIT_BROWSER_USE_TARGET.get()
        if snapshot_target_id is None:
            snapshot_target_id = _normalize_text(dict(getattr(session, "state", {}) or {}).get("current_target_id"))
        if snapshot_target_id is None:
            try:
                snapshot_target_id = _normalize_text(getattr(session.browser_session, "agent_focus_target_id", None))
            except RuntimeError:
                snapshot_target_id = None
        target_generation = _observe_browser_use_target(session, snapshot_target_id)
        return build_ai_snapshot_from_dom_nodes(
            browser_session_id=_browser_session_id_for(session.session_id),
            nodes=nodes,
            compact=options.compact,
            current_url=_normalize_text(payload.get("url")),
            current_title=_normalize_text(payload.get("title")),
            target_id=snapshot_target_id,
            target_epoch=target_generation or 0,
            max_chars=options.max_chars,
            refs_mode=options.refs_mode,
            **snapshot_ref_formatter_kwargs(options),
        )

    @staticmethod
    def _requires_post_action_settle(request: BrowserActionRequest) -> bool:
        request_options = getattr(request, "options", {})
        wait_options = request_options.get("wait") if isinstance(request_options, dict) else None
        if isinstance(wait_options, dict) and wait_options.get("mode") == "none":
            return False
        return request.kind in {
            BrowserActionKind.CLICK,
            BrowserActionKind.DOUBLE_CLICK,
            # Modal dialogs block DOM probes; respond before any page observation.
            BrowserActionKind.GO_BACK,
            BrowserActionKind.GO_FORWARD,
            BrowserActionKind.NAVIGATE,
            BrowserActionKind.RELOAD,
        } or request.kind in {BrowserActionKind.KEY, BrowserActionKind.PRESS} and not BrowserUseRuntimeAdapter._supports_fast_discrete_key(request)

    async def _read_action_probe(self, session: BrowserUseViewportSession) -> dict[str, Any]:
        state = dict(getattr(session, "state", {}) or {})
        try:
            browser_session = session.browser_session
        except RuntimeError:
            browser_session = None
        connected = bool(getattr(browser_session, "is_cdp_connected", False))
        background_target_id = self._background_target_id(session)
        if background_target_id is not None:
            # Never mix the focused tab's summary into a background tab observation.
            state = {"current_target_id": background_target_id, "tab_count": int(state.get("tab_count") or 0), "connected": connected}
        if browser_session is not None and connected and background_target_id is None:
            try:
                identity = await session.read_target_identity()
                if identity:
                    state.update(
                        {
                            "current_url": identity.get("url"),
                            "current_title": identity.get("title"),
                            "current_target_id": identity.get("target_id")
                            or getattr(browser_session, "agent_focus_target_id", None),
                        }
                    )
            except Exception:
                logger.debug("Browser target-identity probe failed", exc_info=True)
        viewport_metrics: dict[str, Any] = {}
        if browser_session is not None and connected:
            try:
                payload = await self._execute_top_dom_eval(session, build_browser_viewport_metrics_script())
                if isinstance(payload, dict):
                    viewport_metrics = payload
            except Exception:
                viewport_metrics = {}
            if viewport_metrics and _BROWSER_USE_FRAME_PATH.get():
                # Inside a frame the top document only reports the <iframe>; focus lives in the frame.
                try:
                    focus = await self._execute_dom_eval(session, build_browser_active_element_probe_script(), user_gesture=False)
                    if isinstance(focus, dict):
                        viewport_metrics = {**viewport_metrics, **{key: focus.get(key) for key in (
                            "activeElement", "activeElementRole", "activeElementValue", "selectionStart", "selectionEnd",
                        )}}
                except Exception:
                    logger.debug("Frame focus probe failed", exc_info=True)
        probe_observed = bool(
            viewport_metrics
            and viewport_metrics.get("ok") is not False
            and viewport_metrics.get("documentReadyState") is not None
        )
        document_ready_state = _normalize_text(viewport_metrics.get("documentReadyState"))
        is_loading = bool(viewport_metrics.get("isLoading")) if probe_observed else False
        ready = bool(viewport_metrics.get("ready")) if probe_observed else False
        identity_url = _normalize_text(state.get("current_url"))
        dom_url = _normalize_text(viewport_metrics.get("url"))
        if viewport_metrics:
            dom_url = _normalize_text(viewport_metrics.get("url"))
            dom_title = _normalize_text(viewport_metrics.get("title"))
            if dom_url:
                state["current_url"] = dom_url
            if dom_title:
                state["current_title"] = dom_title
            if viewport_metrics.get("interactiveCount") is not None:
                state["interactive_elements"] = int(viewport_metrics.get("interactiveCount") or 0)
            if viewport_metrics.get("textLength") is not None:
                state["text_length"] = int(viewport_metrics.get("textLength") or 0)
            text_excerpt = _normalize_text(viewport_metrics.get("textExcerpt") or viewport_metrics.get("textSample"))
            # Empty text is a real observation (e.g. navigation to a blank body),
            # not a reason to resurrect the previous document's cached excerpt.
            if dom_url or "textExcerpt" in viewport_metrics or "textSample" in viewport_metrics:
                state["text_excerpt"] = text_excerpt
            active_element = _normalize_text(viewport_metrics.get("activeElement"))
            if active_element:
                state["active_element"] = active_element
            active_element_role = _normalize_text(viewport_metrics.get("activeElementRole"))
            if active_element_role:
                state["active_element_role"] = active_element_role
            if "activeElementValue" in viewport_metrics:
                state["active_element_value"] = _string_or_none(viewport_metrics.get("activeElementValue"))
            if viewport_metrics.get("selectionStart") is not None:
                state["selection_start"] = int(viewport_metrics.get("selectionStart") or 0)
            if viewport_metrics.get("selectionEnd") is not None:
                state["selection_end"] = int(viewport_metrics.get("selectionEnd") or 0)
        if _is_opaque_like_browser_url(_normalize_text(state.get("current_url"))) and int(state.get("interactive_elements") or 0) == 0:
            try:
                snapshot = await self.capture_snapshot(
                    session,
                    BrowserSnapshotOptions(interactive=True, compact=True, depth=4, max_chars=6000),
                    BrowserPolicyContract(),
                )
                state["interactive_elements"] = int(snapshot.stats.interactive or len(snapshot.refs) or 0)
                if state["tab_count"] == 0:
                    state["tab_count"] = 1
                if snapshot.current_title and not _normalize_text(state.get("current_title")):
                    state["current_title"] = snapshot.current_title
                if snapshot.current_url and not _normalize_text(state.get("current_url")):
                    state["current_url"] = snapshot.current_url
            except Exception:
                logger.debug("Opaque-page snapshot fallback failed", exc_info=True)
        return {
            "url": dom_url or _normalize_text(state.get("current_url")),
            "document_observation": {"status": "coherent" if dom_url else "unverified",
                                     "document_url": dom_url, "identity_url": identity_url,
                                     "document_token": viewport_metrics.get("documentToken")},
            "title": _normalize_text(viewport_metrics.get("title")) if dom_url else _normalize_text(state.get("current_title")),
            "interactive_elements": int(state.get("interactive_elements") or 0),
            "tab_count": int(state.get("tab_count") or 0),
            "target_id": _normalize_text(state.get("current_target_id")),
            "connected": connected or bool(state.get("connected")),
            "probe_observed": probe_observed,
            "document_visibility": viewport_metrics.get("visibilityState") if probe_observed else None,
            "document_ready_state": document_ready_state,
            "is_loading": is_loading,
            "ready": ready,
            "viewport_width": int(viewport_metrics.get("viewportWidth") or 0),
            "viewport_height": int(viewport_metrics.get("viewportHeight") or 0),
            "page_width": int(viewport_metrics.get("pageWidth") or 0),
            "page_height": int(viewport_metrics.get("pageHeight") or 0),
            "scroll_x": int(viewport_metrics.get("scrollX") or 0),
            "scroll_y": int(viewport_metrics.get("scrollY") or 0),
            "device_scale_factor": viewport_metrics.get("devicePixelRatio"),
            "text_length": int(state.get("text_length") or viewport_metrics.get("textLength") or 0),
            "text_sample": _normalize_text(viewport_metrics.get("textSample")),
            "text_excerpt": _normalize_text(viewport_metrics.get("textExcerpt") or viewport_metrics.get("textSample")),
            "active_element": _normalize_text(state.get("active_element") or viewport_metrics.get("activeElement")),
            "active_element_role": _normalize_text(state.get("active_element_role") or viewport_metrics.get("activeElementRole")),
            "active_element_value": state.get("active_element_value") if state.get("active_element_value") is not None else _string_or_none(viewport_metrics.get("activeElementValue")),
            "selection_start": state.get("selection_start") if state.get("selection_start") is not None else (int(viewport_metrics.get("selectionStart") or 0) if viewport_metrics.get("selectionStart") is not None else None),
            "selection_end": state.get("selection_end") if state.get("selection_end") is not None else (int(viewport_metrics.get("selectionEnd") or 0) if viewport_metrics.get("selectionEnd") is not None else None),
        }

    @staticmethod
    def _apply_action_probe(session: BrowserUseViewportSession, probe: dict[str, Any]) -> None:
        if BrowserUseRuntimeAdapter._background_target_id(session) is not None:
            return
        state = dict(getattr(session, "state", {}) or {})
        state.update(
            {
                "connected": bool(probe.get("connected")),
                "document_ready_state": probe.get("document_ready_state"),
                "is_loading": bool(probe.get("is_loading")),
                "ready": bool(probe.get("ready")),
                "current_url": probe.get("url"),
                "current_title": probe.get("title"),
                "current_target_id": probe.get("target_id"),
                "interactive_elements": probe.get("interactive_elements"),
                "tab_count": probe.get("tab_count"),
                "text_length": probe.get("text_length"),
                "text_excerpt": probe.get("text_excerpt"),
                "active_element": probe.get("active_element"),
                "active_element_role": probe.get("active_element_role"),
                "active_element_value": probe.get("active_element_value"),
                "selection_start": probe.get("selection_start"),
                "selection_end": probe.get("selection_end"),
            }
        )
        session.state = state

    @staticmethod
    def _download_runtime_refusal(session: BrowserUseViewportSession) -> dict[str, object] | None:
        """Refuse before the click in a runtime whose downloads KAIT cannot collect."""
        if getattr(session, "routes_downloads", True):
            return None
        owner_browser = BrowserUseRuntimeAdapter._owner_browser_name(session)
        return {
            "success": False,
            "error_code": "browser_download_unsupported_runtime",
            "error": (
                f"The owner's {owner_browser} saves downloads in the owner's own folder; KAIT cannot collect the file"
            ),
            "side_effect_started": False,
            "recovery": {
                "safe_retry": False,
                "next_action": "use_isolated_or_visible_runtime",
                "hint": (
                    f"In the owner's {owner_browser} the relay extension cannot change the download directory, "
                    "so the browser saves into the owner's Downloads folder and KAIT never receives the file. "
                    "Open the page in the isolated or visible runtime to download it, or use click when the point "
                    "is to leave the file in the owner's folder."
                ),
            },
        }

    def _download_marker(self, session: BrowserUseViewportSession) -> int:
        controller = self._dialog_controller(session)
        return controller.download_marker() if controller is not None else 0

    def _download_began_since(self, session: BrowserUseViewportSession, marker: int) -> bool | None:
        """Whether Chrome reported a download start after the marker; None without evidence."""
        controller = self._dialog_controller(session)
        return controller.download_began_since(marker) if controller is not None else None

    async def _preflight_download_target(
        self,
        session: BrowserUseViewportSession,
        params: dict[str, Any],
    ) -> dict[str, Any] | None:
        target_payload = params.get("target")
        if not isinstance(target_payload, dict):
            return None
        ref_hint = BrowserSnapshotRef.from_payload(target_payload)
        if ref_hint is None or not _normalize_text(ref_hint.element_token):
            return None
        request = BrowserActionRequest(
            kind=BrowserActionKind.SCROLL_INTO_VIEW,
            target=BrowserActionTarget(
                selector=target_payload.get("selector"),
                role=target_payload.get("role"),
                name=target_payload.get("name"),
                text=target_payload.get("text"),
                near_text=target_payload.get("near_text", target_payload.get("nearText")),
                nth=target_payload.get("nth"),
            ),
            ref_hint=ref_hint,
        )
        return await self._resolve_dom_target(session, request, focus=True)

    async def probe_point_for_asset_candidates(
        self,
        session: BaseViewportSession,
        x: float,
        y: float,
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        assert isinstance(session, BrowserUseViewportSession)
        outcome = await self._run_page_work(
            session,
            kind="probe_point",
            work=lambda: self._probe_point_for_asset_candidates_page_work(session, x, y, policy),
        )
        return outcome.result

    async def _probe_point_for_asset_candidates_page_work(
        self,
        session: BaseViewportSession,
        x: float,
        y: float,
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        del policy
        assert isinstance(session, BrowserUseViewportSession)
        payload = await self._execute_dom_eval(session, build_asset_point_probe_script(float(x), float(y)))
        if not isinstance(payload, dict) or payload.get("ok") is False:
            raise RuntimeError(str((payload or {}).get("error") if isinstance(payload, dict) else "Browser-Use asset point probe returned an invalid payload"))
        return payload

    async def click_and_collect_download(
        self,
        session: BaseViewportSession,
        x: float,
        y: float,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        del policy
        assert isinstance(session, BrowserUseViewportSession)
        unsupported = self._download_runtime_refusal(session)
        if unsupported is not None:
            return unsupported

        async def download_page_work() -> dict[str, object]:
            timeout_ms = resolve_browser_download_timeout_ms(params)
            downloads_dir = _session_downloads_dir(session).resolve()
            try:
                resolved_download_target = await self._preflight_download_target(session, params)
            except BrowserTargetResolutionError as exc:
                resolved_target = dict(exc.payload) if isinstance(exc.payload, dict) else {}
                resolved_target.setdefault("side_effect_started", False)
                resolved_target.setdefault(
                    "recovery",
                    {"next_action": "snapshot_then_retry_with_fresh_ref", "safe_retry": True},
                )
                return {
                    "success": False,
                    "error_code": getattr(exc, "error_code", "browser_target_resolution_failed"),
                    "error": str(exc),
                    "resolved_target": resolved_target,
                }
            # Named apart from the closure's x/y: rebinding those would make them local
            # to this function and unbound whenever no exact target was resolved.
            click_x, click_y = x, y
            if isinstance(resolved_download_target, dict):
                click_x = float(resolved_download_target.get("x"))
                click_y = float(resolved_download_target.get("y"))
            def read_reported_downloads() -> object:
                browser_session = getattr(session, "browser_session", None)
                if browser_session is None:
                    return None
                try:
                    return getattr(browser_session, "downloaded_files", None)
                except Exception:
                    return None

            return await browser_use_downloads.acquire_download(
                x=click_x,
                y=click_y,
                downloads_dir=downloads_dir,
                timeout_ms=timeout_ms,
                direct_cdp=self._supports_direct_cdp(session),
                runtime=browser_use_downloads.DownloadRuntimePorts(
                    evaluate_download_probe=lambda script: self._execute_dom_eval(session, script),
                    click_download_point=lambda px, py, button: self._dispatch_mouse_click(
                        session, x=px, y=py, button=button,
                    ),
                    configure_root_download_directory=lambda root: self._send_root_browser_cdp(
                        session, "setDownloadBehavior", {
                            "behavior": "allow", "downloadPath": str(root), "eventsEnabled": True,
                        },
                    ),
                    current_download_profile=lambda: getattr(session.browser_session, "browser_profile", None),
                    read_reported_downloads=read_reported_downloads,
                    refresh_page_metadata=lambda: session.refresh_runtime_state(),
                    download_marker=lambda: self._download_marker(session),
                    download_began_since=lambda marker: self._download_began_since(session, marker),
                ),
                options=browser_use_downloads.DownloadOptionReads(
                    filename=lambda fallback: (
                        params.get("filename") or params.get("suggested_filename") or params.get("name") or fallback()
                    ),
                    overwrite=lambda: params.get("overwrite", False),
                    button=lambda: str(params.get("button") or "left"),
                    data_result_timeout_ms=lambda: resolve_browser_download_timeout_ms(params),
                ),
            )

        # A download click reaches the page like any other click: if it opens a dialog
        # the mouseReleased ACK never arrives, so without the gate this waited out the
        # whole download budget and then reported a download timeout for a dialog. It can
        # also open a file chooser, which this path used to swallow without a word.
        result, annotations = await browser_use_file_chooser.guard_action(
            self._file_chooser_ports(session),
            kind=BrowserActionKind.CLICK,
            run=lambda: self._gated_payload(session, kind="download", work=download_page_work),
        )
        if not isinstance(result, dict):
            return {"success": False, "error": "Download click returned an invalid payload"}
        return browser_use_file_chooser.merge_annotations(result, annotations)

    async def select_copy_to_asset(
        self,
        session: BaseViewportSession,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        assert isinstance(session, BrowserUseViewportSession)
        return await self._gated_payload(
            session,
            kind="select_copy_to_asset",
            work=lambda: self._select_copy_to_asset_page_work(session, params, policy),
        )

    async def _select_copy_to_asset_page_work(
        self,
        session: BaseViewportSession,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        del policy
        assert isinstance(session, BrowserUseViewportSession)
        payload = await self._execute_dom_eval(session, build_select_copy_to_asset_script(params))
        if not isinstance(payload, dict) or payload.get("ok") is False:
            return {"success": False, "error": str((payload or {}).get("error") if isinstance(payload, dict) else "Selection/text extraction returned an invalid payload")}
        return {"success": True, **payload}

    async def list_tabs(
        self,
        session: BaseViewportSession,
        policy: BrowserPolicyContract,
    ) -> list[BrowserTabContract]:
        assert isinstance(session, BrowserUseViewportSession)
        state = await session.refresh_runtime_state()
        current_url = state.get("current_url")
        current_title = state.get("current_title")
        # Chrome does not emit Target.targetInfoChanged when a document changes its
        # title, so the pool's cached rows go stale. Target.getTargets answers for
        # every tab in one browser-process round trip; fall back to the cache when the
        # runtime does not expose it.
        identities = await session.read_target_titles()
        return [
            replace(
                tab,
                url=identities.get(tab.target_id, {}).get("url") or tab.url,
                title=_resolved_title_for_browser_tab(
                    tab_title=identities.get(tab.target_id, {}).get("title") or tab.title,
                    tab_url=identities.get(tab.target_id, {}).get("url") or tab.url,
                    current_title=current_title,
                    current_url=current_url,
                    active=tab.active,
                ),
            )
            for tab in await self.list_tab_identities(session, policy)
        ]

    async def list_tab_identities(
        self,
        session: BaseViewportSession,
        policy: BrowserPolicyContract,
    ) -> list[BrowserTabContract]:
        # SessionManager's cached targets only: no CDP round trip, no DOM work.
        del policy
        assert isinstance(session, BrowserUseViewportSession)
        tabs, generations = await _enumerate_browser_use_targets(session)
        focused_target = _normalize_text(getattr(session.browser_session, "agent_focus_target_id", None))
        # runtime='user_chrome': whose tab each one is (the relay's view; no CDP round trip).
        origins = self._owner_tab_origins(session) if self._is_owner_chrome(session) else {}
        return [
            BrowserTabContract(
                target_id=str(tab.target_id),
                active=str(tab.target_id) == str(focused_target),
                url=_normalize_text(tab.url),
                title=_normalize_text(tab.title),
                target_generation=generations.get(str(tab.target_id)),
                origin=origins.get(str(tab.target_id)),
                owner_shared=(origins[str(tab.target_id)] != "agent") if str(tab.target_id) in origins else None,
            )
            for tab in tabs
        ]

    async def extract(
        self,
        session: BaseViewportSession,
        kind: BrowserExtractKind,
        policy: BrowserPolicyContract,
        *,
        limit: int = 8,
        max_chars: int = 12000,
        operator_ai_id: str | None = None,
    ) -> dict[str, Any]:
        assert isinstance(session, BrowserUseViewportSession)
        return await self._gated_payload(
            session,
            kind="extract",
            work=lambda: self._extract_page_work(
                session, kind, policy, limit=limit, max_chars=max_chars, operator_ai_id=operator_ai_id,
            ),
        )

    async def _extract_page_work(
        self,
        session: BaseViewportSession,
        kind: BrowserExtractKind,
        policy: BrowserPolicyContract,
        *,
        limit: int = 8,
        max_chars: int = 12000,
        operator_ai_id: str | None = None,
    ) -> dict[str, Any]:
        del policy, operator_ai_id
        assert isinstance(session, BrowserUseViewportSession)
        # Every runtime reads the page through the same shared DOM projection, so
        # ``markdown``/``content`` mean the same thing in isolated, visible and
        # user_chrome sessions instead of depending on which library is attached.
        payload = await self._execute_dom_eval(
            session,
            build_browser_dom_extract_script(kind=kind.value, limit=limit, max_chars=max_chars),
        )
        if not isinstance(payload, dict) or not payload.get("ok"):
            raise RuntimeError(str((payload or {}).get("error") or "Structured browser extract returned an invalid payload"))
        return payload


    @staticmethod
    def _browser_runtime_state(session: BrowserUseViewportSession) -> dict[str, Any]:
        state = dict(getattr(session, "state", {}) or {})
        state.setdefault("network_routes", [])
        state.setdefault("recordings", {})
        return state

    def _navigation_guard_runtime(
        self,
        session: BrowserUseViewportSession,
    ) -> browser_use_navigation_guard.NavigationGuardRuntimePorts:
        return browser_use_navigation_guard.NavigationGuardRuntimePorts(
            supports_direct_cdp=lambda: self._supports_direct_cdp(session),
            read_state=lambda: self._browser_runtime_state(session),
            write_state=lambda state: setattr(session, "state", state),
            target_cdp_session=lambda target_id: self._target_cdp_session(session, target_id),
            focused_cdp_session=lambda: self._focused_cdp_session(session),
        )

    async def _apply_blocked_routes(self, session: BrowserUseViewportSession, routes: list[dict[str, Any]]) -> None:
        blocked = [route["pattern"] for route in routes if route.get("mode") in {"abort", "block"} and route.get("pattern")]
        try:
            await self._send_cdp(session, "Network", "enable", {})
            await self._send_cdp(session, "Network", "setBlockedURLs", {"urls": blocked})
        except Exception:
            if blocked:
                raise


    async def manage_network(
        self,
        session: BaseViewportSession,
        kind: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        assert isinstance(session, BrowserUseViewportSession)
        return await self._gated_payload(
            session,
            kind="network",
            work=lambda: self._manage_network_page_work(session, kind, params, policy),
        )

    async def _manage_network_page_work(
        self,
        session: BaseViewportSession,
        kind: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        del policy
        assert isinstance(session, BrowserUseViewportSession)
        state = self._browser_runtime_state(session)
        routes = list(state.get("network_routes") or [])
        normalized_kind = (kind or "list").lower()
        if normalized_kind in {"list", "status", "response_body"}:
            feature_params = {**params, "kind": "list" if normalized_kind == "status" else normalized_kind}
            return await self._automation_feature(session, "network", feature_params)
        if normalized_kind == "routes":
            return {"kind": "routes", "routes": routes, "count": len(routes)}
        if normalized_kind == "route":
            pattern = _normalize_text(params.get("pattern") or params.get("url_pattern") or params.get("url"))
            if pattern is None:
                raise ValueError("network route requires pattern/url_pattern/url")
            mode = _normalize_text(params.get("mode") or params.get("action") or ("mock" if params.get("response") else "abort")) or "abort"
            match_mode = resolve_network_match_mode(pattern, _normalize_text(params.get("match_mode") or params.get("matchMode")))
            route_id = _normalize_text(params.get("route_id")) or f"route_{uuid.uuid4().hex[:10]}"
            route: dict[str, Any] = {
                "route_id": route_id,
                "pattern": pattern,
                "match_mode": match_mode,
                "mode": mode,
                "created_at": datetime.now(UTC).isoformat(),
            }
            response = params.get("response") if isinstance(params.get("response"), dict) else None
            if response:
                route["response"] = response
                body = str(response.get("body") or response.get("text") or "")
                status = int(response.get("status", 200))
                headers = response.get("headers") if isinstance(response.get("headers"), dict) else {"content-type": response.get("content_type", "text/plain")}
                script = build_fetch_route_script(
                    route_id=route_id,
                    pattern=pattern,
                    match_mode=match_mode,
                    body=body,
                    status=status,
                    headers=headers,
                )
                route["init_script_id"] = await session.browser_session._cdp_add_init_script(script)
                try:
                    await self._execute_dom_eval(session, script)
                    route["script_applied"] = True
                except Exception as exc:
                    route["script_applied"] = False
                    route["script_error"] = str(exc)
            routes = [existing for existing in routes if existing.get("route_id") != route_id]
            routes.append(route)
            state["network_routes"] = routes
            session.state = state
            await self._apply_blocked_routes(session, routes)
            return {"kind": "route", "route": route, "routes": routes}
        if normalized_kind == "unroute":
            route_id = _normalize_text(params.get("route_id"))
            pattern = _normalize_text(params.get("pattern") or params.get("url_pattern") or params.get("url"))
            removed: list[dict[str, Any]] = []
            kept: list[dict[str, Any]] = []
            for route in routes:
                if (route_id and route.get("route_id") == route_id) or (pattern and route.get("pattern") == pattern):
                    removed.append(route)
                else:
                    kept.append(route)
            for route in removed:
                init_script_id = _normalize_text(route.get("init_script_id"))
                if init_script_id:
                    try:
                        await session.browser_session._cdp_remove_init_script(init_script_id)
                    except Exception:
                        logger.warning(
                            "Browser route init-script cleanup failed for route %s",
                            route.get("route_id"),
                            exc_info=True,
                        )
            if removed:
                try:
                    await self._execute_dom_eval(session, build_fetch_unroute_script(route_id=route_id, pattern=pattern))
                except Exception:
                    logger.warning("Browser route runtime cleanup failed", exc_info=True)
            state["network_routes"] = kept
            session.state = state
            await self._apply_blocked_routes(session, kept)
            return {"kind": "unroute", "removed": removed, "routes": kept}
        raise ValueError("network kind must be route, unroute, or list")

    async def manage_storage(
        self,
        session: BaseViewportSession,
        kind: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        assert isinstance(session, BrowserUseViewportSession)
        return await self._gated_payload(
            session,
            kind="storage",
            work=lambda: self._manage_storage_page_work(session, kind, params, policy),
        )

    async def _manage_storage_page_work(
        self,
        session: BaseViewportSession,
        kind: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        del policy
        assert isinstance(session, BrowserUseViewportSession)
        area = _normalize_text(params.get("area") or params.get("storage") or params.get("type") or "localStorage") or "localStorage"
        normalized_kind = (kind or "get").lower()
        if area in {"cookie", "cookies"}:
            cookie_url = await _default_cookie_url(session, params)
            if normalized_kind in {"get", "list"}:
                if cookie_url is None:
                    return {
                        "kind": normalized_kind,
                        "area": "cookies",
                        "success": False,
                        "error": "cookie get requires a current http(s) origin or explicit url",
                        "error_code": "browser_cookie_origin_required",
                    }
                payload = await session.execute_browser_use_command("cookies", {"cookies_command": "get", "url": cookie_url})
                return {"kind": normalized_kind, "area": "cookies", "url": cookie_url, **payload}
            if normalized_kind == "set":
                cookie_params = _normalize_browser_use_cookie_set_params(params)
                if cookie_url and not cookie_params.get("url"):
                    cookie_params["url"] = cookie_url
                payload = await session.execute_browser_use_command("cookies", {"cookies_command": "set", **cookie_params})
                return {"kind": "set", "area": "cookies", **payload}
            if normalized_kind in {"clear", "delete"}:
                if cookie_url is None:
                    return {
                        "kind": normalized_kind,
                        "area": "cookies",
                        "success": False,
                        "error": "cookie clear/delete requires a current http(s) origin or explicit url",
                        "error_code": "browser_cookie_origin_required",
                    }
                payload = await session.execute_browser_use_command("cookies", {"cookies_command": "clear", "url": cookie_url})
                return {"kind": normalized_kind, "area": "cookies", "url": cookie_url, **payload}
            raise ValueError("cookie storage kind must be get, set, delete, or clear")
        storage_name = "sessionStorage" if area.lower() in {"session", "sessionstorage", "session_storage"} else "localStorage"
        key = params.get("key")
        value = params.get("value")
        if normalized_kind in {"get", "list"}:
            script = f"(() => {{ const s = window[{json.dumps(storage_name)}]; const k = {json.dumps(key)}; return k == null ? Object.fromEntries(Object.entries(s)) : s.getItem(String(k)); }})()"
        elif normalized_kind == "set":
            if key is None:
                raise ValueError("storage set requires key")
            script = f"(() => {{ window[{json.dumps(storage_name)}].setItem({json.dumps(str(key))}, {json.dumps('' if value is None else str(value))}); return true; }})()"
        elif normalized_kind == "delete":
            if key is None:
                raise ValueError("storage delete requires key")
            script = f"(() => {{ window[{json.dumps(storage_name)}].removeItem({json.dumps(str(key))}); return true; }})()"
        elif normalized_kind == "clear":
            script = f"(() => {{ window[{json.dumps(storage_name)}].clear(); return true; }})()"
        else:
            raise ValueError("storage kind must be get, set, delete, or clear")
        try:
            result = await self._execute_dom_eval(session, script)
        except RuntimeError as exc:
            return {"kind": normalized_kind, "area": storage_name, "key": key, "success": False, "error": str(exc)}
        return {"kind": normalized_kind, "area": storage_name, "key": key, "value": result, "success": True}

    def _recording_path(self, session: BrowserUseViewportSession, recording_type: str, suffix: str) -> Path:
        from kait_os_main.core.viewport.slots.browser_use.runtime_support import _screenshot_root, _safe_session_id

        root = _screenshot_root() / "recordings" / _safe_session_id(session.session_id)
        root.mkdir(parents=True, exist_ok=True)
        return root / f"{recording_type}_{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}.{suffix}"

    async def manage_recording(
        self,
        session: BaseViewportSession,
        kind: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        assert isinstance(session, BrowserUseViewportSession)
        return await self._gated_payload(
            session,
            kind="recording",
            work=lambda: self._manage_recording_page_work(session, kind, params, policy),
        )

    async def _manage_recording_page_work(
        self,
        session: BaseViewportSession,
        kind: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        del policy
        assert isinstance(session, BrowserUseViewportSession)
        recording_type = (kind or params.get("type") or params.get("recording_type") or "trace").lower()
        operation = _normalize_text(params.get("operation") or params.get("command") or params.get("state")) or "start"
        from kait_os_main.services.browser.video_recording import (
            VideoRecordingError, manage_session_video_recording,
            recording_artifact_payload, session_video_recording_status,
        )

        if recording_type in {"video", "gif"} and operation != "list":
            import base64

            pinned_browser = None
            pinned_target = None
            pinned_cdp = None

            async def capture_png() -> bytes:
                nonlocal pinned_browser, pinned_target, pinned_cdp
                browser = session.browser_session
                if pinned_browser is None:
                    pinned_browser = browser
                    pinned_target = _normalize_text(getattr(browser, "agent_focus_target_id", None))
                    if not pinned_target:
                        raise VideoRecordingError("Video capture requires an exact focused browser target")
                    pinned_cdp = await browser.get_or_create_cdp_session(pinned_target, focus=False)
                    if _normalize_text(getattr(pinned_cdp, "target_id", None)) != pinned_target:
                        raise VideoRecordingError("Video CDP session does not match the pinned target")
                if browser is not pinned_browser or not bool(getattr(browser, "is_cdp_connected", False)):
                    raise VideoRecordingError("Video browser transport disconnected or changed")
                if _normalize_text(getattr(browser, "agent_focus_target_id", None)) != pinned_target:
                    raise VideoRecordingError("Video capture target changed")
                blocked = self._blocking_dialog_payload(session, kind="recording_capture", target_id=pinned_target)
                if blocked is not None:
                    # A held dialog pauses the renderer: waiting the capture timeout out
                    # would end the recording 10 s later with nothing to say.
                    raise VideoRecordingError(
                        "Video capture paused: a JavaScript dialog is holding this tab. "
                        "Answer it with dialog_accept or dialog_dismiss."
                    )
                try:
                    await self._ensure_capture_target_renders(session, pinned_cdp)
                except _BrowserPointerPreflightError as hidden:
                    raise VideoRecordingError(
                        "Video capture stopped: the browser is not drawing this tab "
                        f"({hidden.payload.get('reason')}). Select it with tab_select."
                    ) from hidden
                # Direct Page capture guarantees PNG bytes from the pinned CDP
                # channel; take_screenshot() may resolve mutable focus internally.
                result = await pinned_cdp.cdp_client.send.Page.captureScreenshot(
                    params={"format": "png", "captureBeyondViewport": False},
                    session_id=pinned_cdp.session_id,
                )
                if session.browser_session is not pinned_browser or _normalize_text(getattr(browser, "agent_focus_target_id", None)) != pinned_target:
                    raise VideoRecordingError("Video capture target changed during screenshot")
                data = result.get("data") if isinstance(result, dict) else None
                if not isinstance(data, str) or not data:
                    raise VideoRecordingError("Video screenshot has no PNG bytes")
                return base64.b64decode(data, validate=True)

            return await manage_session_video_recording(
                session, operation, params, capture_png=capture_png, kind=recording_type,
                output_path=lambda: self._recording_path(session, recording_type, "gif" if recording_type == "gif" else "webm"),
            )
        state = self._browser_runtime_state(session)
        recordings = dict(state.get("recordings") or {})
        completed_recordings = dict(state.get("completed_recordings") or {})
        if recording_type in {"list", "status"} or operation == "list":
            video = session_video_recording_status(session)
            recordings.pop("video", None)
            completed_recordings.pop("video", None)
            recordings.pop("gif", None)
            completed_recordings.pop("gif", None)
            if video:
                (recordings if video["active"] else completed_recordings)[str(video["type"])] = video
            return {"kind": "list", "recordings": recordings, "completed_recordings": completed_recordings, "active_only": False}
        if recording_type != "trace":
            raise ValueError("record kind must be trace, video or gif")
        if operation == "status":
            record = recordings.get("trace") or completed_recordings.get("trace")
            return {"kind": "trace", "operation": "status", "recording": record, "success": True,
                    **(recording_artifact_payload(record) if record else {})}
        if operation == "start":
            if "trace" in recordings:
                return {"kind": "trace", "success": False, "error": "Trace recording is already active"}
            suffix = "jsonl"
            path = self._recording_path(session, recording_type, suffix)
            record = {"type": recording_type, "path": str(path), "started_at": datetime.now(UTC).isoformat(), "events": 0, "frames": []}
            record.update(state="recording", active=True)
            path.write_text("", encoding="utf-8")
            recordings[recording_type] = record
            state["recordings"] = recordings
            session.state = state
            return {"kind": recording_type, "operation": "start", "recording": record}
        if operation == "stop":
            record = recordings.get(recording_type)
            if not isinstance(record, dict):
                return {"kind": recording_type, "operation": "stop", "stopped": False, "error": "recording is not active"}
            record = dict(record)
            record["stopped_at"] = datetime.now(UTC).isoformat()
            record.update(state="completed", active=False)
            recordings.pop(recording_type, None)
            completed_recordings[recording_type] = record
            state["recordings"] = recordings
            state["completed_recordings"] = completed_recordings
            session.state = state
            return {"kind": recording_type, "operation": "stop", "stopped": True, "recording": record,
                    "success": True, **recording_artifact_payload(record)}
        raise ValueError("record operation must be start, stop, status, or list")

    async def append_recording_event(
        self,
        session: BaseViewportSession,
        event: str,
        payload: dict[str, Any],
    ) -> None:
        if not isinstance(session, BrowserUseViewportSession):
            return
        state = self._browser_runtime_state(session)
        recordings = dict(state.get("recordings") or {})
        if not recordings:
            return
        event_payload = {"ts": datetime.now(UTC).isoformat(), "event": event, "payload": payload}
        trace = recordings.get("trace")
        if isinstance(trace, dict):
            path = Path(trace["path"])
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event_payload, ensure_ascii=False) + "\n")
            trace["events"] = int(trace.get("events") or 0) + 1
            recordings["trace"] = trace
        state["recordings"] = recordings
        session.state = state

    async def execute_native_command(
        self,
        session: BaseViewportSession,
        command: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        assert isinstance(session, BrowserUseViewportSession)
        return await self._gated_payload(
            session,
            kind="native_command",
            work=lambda: self._execute_native_command_page_work(session, command, params, policy),
        )

    async def _execute_native_command_page_work(
        self,
        session: BaseViewportSession,
        command: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        del policy
        assert isinstance(session, BrowserUseViewportSession)
        return await session.execute_browser_use_command(command, params)
