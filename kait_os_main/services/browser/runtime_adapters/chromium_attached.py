from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import kait_os_main.contracts.browser.timeouts as browser_timeouts
from kait_os_main.contracts.browser import (
    BrowserActionKind,
    BrowserActionRequest,
    BrowserActionResult,
    BrowserActionTarget,
    BrowserExtractKind,
    BrowserPolicyContract,
    BrowserProfileStrategy,
    BrowserRuntimeMode,
    BrowserSessionCapabilities,
    BrowserSessionContract,
    BrowserSnapshotContract,
    BrowserSnapshotOptions,
    BrowserTabContract,
    BrowserTransport,
    SurfaceAttachmentMode,
    SurfaceKind,
    SurfaceSessionContract,
    SurfaceSessionStatus,
    resolve_browser_download_timeout_ms,
)
from kait_os_main.services.browser.snapshot import (
    build_browser_dom_extract_script,
    build_ai_snapshot_from_dom_nodes,
    build_dispatch_browser_target_script,
    build_electron_dom_readiness_script,
    build_electron_dom_snapshot_script,
    build_resolve_browser_target_script,
    build_resolve_ref_target_script,
    build_scroll_browser_target_script,
    build_html5_drag_and_drop_script,
    snapshot_ref_formatter_kwargs,
)
from kait_os_main.services.browser.pointer_aim import aim_pointer_at_target
from kait_os_main.services.browser.snapshot.dom import BROWSER_SNAPSHOT_NODE_LIMIT, build_browser_point_hit_script
from kait_os_main.services.browser.typing_route import (
    TYPING_FOCUS_SCRIPT,
    TYPING_ROUTE_INSERT_TEXT,
    typing_focus_summary,
    typing_route_for_focus,
)
from kait_os_main.services.browser.evaluate_script import (
    BrowserEvaluateTransportReply,
    bridge_evaluate_reply,
    electron_evaluate_reply_is_compile_failure,
    execute_browser_evaluate_plan,
    plan_browser_evaluate_request,
)
from kait_os_main.services.browser.runtime_scripts import (
    build_fetch_route_script,
    build_fetch_unroute_script,
    resolve_network_match_mode,
)
from kait_os_main.services.browser.frames import (
    BrowserFrameEvaluation,
    BrowserFramePath,
    assert_browser_frame_point_actionable,
    assess_browser_frame_response,
    browser_frame_path_for_request,
    browser_frame_path_from_payload,
    browser_frame_path_from_tokens,
    browser_frame_path_payload,
    browser_frame_request_payload,
    expand_browser_snapshot_frames,
    with_find_frame_selector,
)
from kait_os_main.services.browser.interaction import (
    assert_browser_target_unambiguous,
    assert_snapshot_ref_identity_current,
    BrowserBackgroundTargetUnsupportedError,
    BrowserSnapshotRefStaleError,
    BrowserTargetGenerationRequiredError,
    BrowserTargetNotActionableError,
    BrowserTargetResolutionError,
    build_action_verification,
    build_display_snapshot,
    build_resolved_target,
    clamp_coordinate_transform,
    element_rect_from_payload,
    project_snapshot_nodes_to_input_space,
    project_target_payload_to_input_space,
    resolved_target_geometry_error,
    target_coordinates_are_suspect,
)
from kait_os_main.services.browser.runtime_artifacts import (
    materialize_browser_page_overview_base64,
    materialize_browser_screenshot_base64,
)
from kait_os_main.services.browser.asset_capture import build_asset_point_probe_script, build_select_copy_to_asset_script
from kait_os_main.services.browser.observed_state import (
    OBSERVED_STATE_TABLE_KEY,
    append_browser_observed_event,
    compact_browser_observed_state,
    empty_browser_observed_state,
    normalize_browser_observed_state,
)
from kait_os_main.services.browser.navigation_guard import (
    BrowserDestinationScope,
    assert_browser_navigation_allowed,
    assert_browser_navigation_final_url_allowed,
    browser_destination_scope_allows_local_targets,
    browser_destination_scope_for_explicit_request,
    record_browser_destination_scope,
    resolve_browser_navigation_addresses,
)
from kait_os_main.services.browser.runtime_fingerprint import browser_runtime_fingerprint
from kait_os_main.services.browser.runtime_state import get_browser_runtime_state_store
from kait_os_main.services.browser.screenshot_freshness import (
    annotate_repeated_screenshot_frame,
)
from kait_os_main.core.viewport.base import BaseViewportSession, ViewportSessionStatus
from kait_os_main.core.viewport.slots.chromium_browser.session import ChromiumBrowserViewportSession

from .base import BrowserRuntimeAdapter
from . import chromium_attached_upload
from kait_os_main.services.browser.form_controls import (
    build_editable_observation_script,
    editable_observation_receipt,
    fill_observation_receipt,
    upload_target_waives_geometry,
)


CHROMIUM_ATTACHED_UNSUPPORTED_ACTION_KINDS: tuple[str, ...] = ()


def _surface_session_id_for(session_id: str) -> str:
    return f"surface:browser:{session_id}"


def _browser_session_id_for(session_id: str) -> str:
    return f"browser:{session_id}"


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


def _parse_document_cookie_header(value: Any) -> list[dict[str, str]]:
    raw = _normalize_text(value)
    if raw is None:
        return []
    cookies: list[dict[str, str]] = []
    for part in raw.split(";"):
        item = part.strip()
        if not item:
            continue
        name, sep, cookie_value = item.partition("=")
        if not sep or not name:
            continue
        cookies.append({"name": name, "value": cookie_value})
    return cookies

def _positive_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        resolved = int(value)
    except (TypeError, ValueError):
        return None
    return resolved if resolved > 0 else None


def _viewport_preset_name(width: int, height: int) -> str:
    return f"{int(width)}x{int(height)}"


def _capture_source_from_result(payload: dict[str, Any]) -> dict[str, Any] | None:
    raw = payload.get("capture_source")
    if not isinstance(raw, dict):
        raw = payload.get("captureSource")
    return dict(raw) if isinstance(raw, dict) else None


def _capture_source_requires_failure(capture_source: dict[str, Any] | None) -> bool:
    if not isinstance(capture_source, dict):
        return False
    status = str(capture_source.get("status") or "").strip().lower()
    if status in {"mismatched", "ambiguous"}:
        return True
    return bool(capture_source.get("mismatch") is True and capture_source.get("matched") is not True)


# Public/model-visible screenshots must be bytes produced by the browser guest
# process/page itself. Plain Electron webContents.capturePage() on a visible
# <webview> can return compositor/Studio-window pixels while still being labeled
# as guest_webcontents, so that source remains diagnostic-only.
_BROWSER_SCREENSHOT_TRUSTED_CAPTURE_TARGETS = {
    "guest_webcontents_cdp",
    "guest_webcontents_dom_canvas",
}
_BROWSER_SCREENSHOT_TRUSTED_SOURCE_TYPES = {"guest_cdp", "guest_dom_canvas"}


def _capture_source_is_model_visible_browser_content(capture_source: dict[str, Any] | None) -> bool:
    """Return true only for screenshot bytes captured from the browser guest itself.

    Host/owner-window captures can have correct subscription metadata while the
    pixels still come from the Studio/current viewport.  Treat them as
    diagnostics only; model-visible media must come from guest CDP/direct guest
    webContents capture.
    """

    if not isinstance(capture_source, dict) or _capture_source_requires_failure(capture_source):
        return False
    status = str(capture_source.get("status") or "").strip().lower()
    if status and status != "matched":
        return False
    actual = _capture_source_section(capture_source, "actual")
    capture_target = str(actual.get("captureTarget") or actual.get("capture_target") or "").strip().lower()
    source_type = str(actual.get("sourceType") or actual.get("source_type") or "").strip().lower()
    return capture_target in _BROWSER_SCREENSHOT_TRUSTED_CAPTURE_TARGETS or source_type in _BROWSER_SCREENSHOT_TRUSTED_SOURCE_TYPES


def _capture_source_unverified_message(capture_source: dict[str, Any] | None) -> str:
    if not isinstance(capture_source, dict):
        return "Browser screenshot capture source was not verified; refusing to expose screenshot pixels."
    actual = _capture_source_section(capture_source, "actual")
    capture_target = actual.get("captureTarget") or actual.get("capture_target") or capture_source.get("status") or "unknown"
    source_type = actual.get("sourceType") or actual.get("source_type") or "unknown"
    return (
        "Browser screenshot capture source is not model-visible browser content: "
        f"source_type={source_type}, capture_target={capture_target}"
    )


def _capture_source_failure_message(capture_source: dict[str, Any] | None) -> str:
    expected = capture_source.get("expected") if isinstance(capture_source, dict) else None
    actual = capture_source.get("actual") if isinstance(capture_source, dict) else None
    expected_payload = expected if isinstance(expected, dict) else {}
    actual_payload = actual if isinstance(actual, dict) else {}
    expected_surface = expected_payload.get("surfaceId") or expected_payload.get("surface_id") or expected_payload.get("guestWebContentsId") or "unknown"
    actual_surface = (
        actual_payload.get("surfaceId")
        or actual_payload.get("surface_id")
        or actual_payload.get("guestWebContentsId")
        or (capture_source.get("status") if isinstance(capture_source, dict) else None)
        or "unknown"
    )
    return f"Browser screenshot capture source mismatch: expected {expected_surface}, actual {actual_surface}"


def _webcontents_surface_id(value: Any) -> str | None:
    resolved = _positive_int(value)
    return f"electron-webcontents:{resolved}" if resolved is not None else None


def _capture_source_section(capture_source: dict[str, Any] | None, section_name: str) -> dict[str, Any]:
    section = capture_source.get(section_name) if isinstance(capture_source, dict) else None
    return dict(section) if isinstance(section, dict) else {}


def _target_id_from_capture_source(capture_source: dict[str, Any] | None) -> str | None:
    for section_name in ("actual", "expected"):
        section = _capture_source_section(capture_source, section_name)
        if not section:
            continue
        for key in ("targetId", "target_id", "surfaceId", "surface_id"):
            target_id = _normalize_text(section.get(key))
            if target_id:
                return target_id
        surface_id = _webcontents_surface_id(
            section.get("guestWebContentsId")
            or section.get("guest_webcontents_id")
            or section.get("guestId")
            or section.get("guest_id")
        )
        if surface_id:
            return surface_id
    return None


# Desktop reports these when a JavaScript dialog pauses the page: one was already open
# (nothing was sent) or one opened while the action ran (the action already reached the page).
# Non-click pointer input aimed at a target element; it must scroll that element into
# view and land on it, without moving keyboard focus (clicks have their own checks).
_POINTER_TARGET_ACTION_KINDS = frozenset({
    BrowserActionKind.HOVER, BrowserActionKind.MOUSE_MOVE, BrowserActionKind.MOUSE_DOWN,
    BrowserActionKind.MOUSE_UP, BrowserActionKind.MOUSE_WHEEL,
})
_DIALOG_PAUSED_ERROR_CODES = frozenset({"browser_dialog_open", "browser_dialog_opened"})


def _capture_source_matches_pinned_target(capture_source: dict[str, Any] | None, pinned_target: str | None) -> bool:
    """True when these captured pixels came from the pinned retained tab.

    Desktop reports capture identity as the registration key it captured for (``expected``)
    plus the guest webContents it actually captured; the ``actual`` section carries no
    retained target id of its own, so an id comparison alone would compare two different
    namespaces (retained target vs webContents surface) and never match.
    """
    if not pinned_target or not _capture_source_is_model_visible_browser_content(capture_source):
        return False
    if _target_id_from_capture_source({"actual": _capture_source_section(capture_source, "actual")}) == pinned_target:
        return True
    expected = _capture_source_section(capture_source, "expected")
    actual = _capture_source_section(capture_source, "actual")
    registration_key = _normalize_text(expected.get("viewport_id") or expected.get("viewportId"))
    if not registration_key or not registration_key.endswith(f"::target::{pinned_target}"):
        return False
    expected_guest = expected.get("guest_web_contents_id", expected.get("guestWebContentsId"))
    actual_guest = actual.get("guest_web_contents_id", actual.get("guestWebContentsId"))
    return expected_guest is not None and expected_guest == actual_guest


def _capture_source_text(capture_source: dict[str, Any] | None, key: str) -> str | None:
    for section_name in ("actual", "expected"):
        value = _normalize_text(_capture_source_section(capture_source, section_name).get(key))
        if value:
            return value
    return None


def _visible_source_identity_for(
    session: BaseViewportSession,
    payload: dict[str, Any],
    capture_source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    state = dict(getattr(session, "state", {}) or {})
    browser_session_id = _browser_session_id_for(session.session_id)
    viewport_id = (
        _capture_source_text(capture_source, "viewportId")
        or _capture_source_text(capture_source, "viewport_id")
        or _normalize_text(payload.get("viewport_id") or payload.get("viewportId"))
        or _resolve_viewport_id(session)
    )
    target_id = (
        _normalize_text(payload.get("target_id") or payload.get("targetId"))
        or _target_id_from_capture_source(capture_source)
        or _normalize_text(state.get("current_target_id"))
        or browser_session_id
    )
    url = _normalize_text(payload.get("url")) or _capture_source_text(capture_source, "url") or _normalize_text(state.get("current_url"))
    title = _normalize_text(payload.get("title")) or _capture_source_text(capture_source, "title") or _normalize_text(state.get("current_title"))
    identity: dict[str, Any] = {
        "kind": "visible_browser_session_source",
        "runtime_mode": BrowserRuntimeMode.CHROMIUM_ATTACHED.value,
        "attachment": SurfaceAttachmentMode.VISIBLE.value,
        "browser_session_id": browser_session_id,
        "viewport_id": viewport_id,
        "target_id": target_id,
        "surface_id": target_id,
    }
    if url:
        identity["url"] = url
    if title:
        identity["title"] = title
    if isinstance(capture_source, dict):
        for key in ("status", "method", "verified", "matched", "mismatch"):
            if key in capture_source:
                identity[f"capture_source_{key}"] = capture_source.get(key)
    return identity


def _record_visible_source_identity(
    session: BaseViewportSession,
    identity: dict[str, Any],
) -> None:
    state = dict(getattr(session, "state", {}) or {})
    state.update(
        {
            "connected": True,
            "current_target_id": identity.get("target_id"),
            "current_url": identity.get("url"),
            "current_title": identity.get("title"),
            "source_identity": dict(identity),
        }
    )
    session.state = state


def _enrich_visible_source_identity(
    session: BaseViewportSession,
    payload: dict[str, Any],
    capture_source: dict[str, Any] | None = None,
    *,
    update_session_state: bool = False,
) -> dict[str, Any]:
    enriched = dict(payload)
    identity = _visible_source_identity_for(session, enriched, capture_source)
    enriched.setdefault("browser_session_id", identity["browser_session_id"])
    enriched.setdefault("viewport_id", identity["viewport_id"])
    enriched.setdefault("target_id", identity["target_id"])
    enriched["source_identity"] = identity
    if update_session_state and not _session_bound_to_background_target(session):
        _record_visible_source_identity(session, identity)
    return enriched


def _session_bound_to_background_target(session: BaseViewportSession) -> bool:
    probe = getattr(session, "bound_target_is_background", None)
    return bool(callable(probe) and probe())


def _viewport_profile_from_resize_request(request: BrowserActionRequest) -> dict[str, Any]:
    params = dict(request.params or {})
    mode = str(params.get("mode") or params.get("viewport_profile_mode") or params.get("profile_mode") or "fixed").strip().lower()
    if mode in {"responsive", "auto", "dynamic"}:
        return {"mode": "responsive", "preset": str(params.get("preset") or "responsive")}
    width = _positive_int(params.get("width"))
    height = _positive_int(params.get("height"))
    if width is None or height is None:
        raise ValueError("resize requires positive params.width and params.height")
    preset = str(params.get("preset") or _viewport_preset_name(width, height))
    return {
        "mode": "fixed",
        "preset": preset,
        "ai_viewport_css_px": {"width": width, "height": height},
        "page_viewport_css_px": {"width": width, "height": height},
    }


def _resolve_viewport_id(session: BaseViewportSession) -> str:
    session_viewport_id = _normalize_text(getattr(session, "viewport_id", None))
    if session_viewport_id:
        return session_viewport_id
    session_config = getattr(session, "config", None)
    if isinstance(session_config, dict):
        config_viewport_id = _normalize_text(session_config.get("viewport_id"))
        if config_viewport_id:
            return config_viewport_id
    return session.session_id


class ChromiumAttachedBrowserRuntimeAdapter(BrowserRuntimeAdapter):
    """Runtime adapter that projects the current desktop-attached Chromium browser into browser contracts."""

    def __init__(self, runtime_state_store: Any | None = None) -> None:
        self._runtime_state = runtime_state_store or get_browser_runtime_state_store()

    _ACTION_SETTLE_TIMEOUT_SECONDS = 0.45
    _ACTION_SETTLE_INTERVAL_SECONDS = 0.05
    # A wheel input reaches the page at once but the scroll is applied on a later animation
    # frame. A window that is not focused (another window on top, or the Owner working
    # elsewhere) throttles animation frames to ~1 fps: measured 2026-12-18 on a 4000px page,
    # wheel at t=974412 and scroll landing at t=975154..975283 with rAF gaps of 666-1000 ms.
    # The 0.45 s window above closed before the scroll arrived, so a scroll that did happen
    # was reported as "no observable scroll movement". Scroll-family actions wait on their
    # own, longer window; a request already sitting on its boundary keeps the short exit.
    _SCROLL_SETTLE_TIMEOUT_SECONDS = 2.0
    _DOM_READINESS_INTERVAL_SECONDS = 0.08
    _DOM_READINESS_MAX_ATTEMPTS = 6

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
        return ("chromium_browser",)

    def supports(self, session: BaseViewportSession) -> bool:
        return isinstance(session, ChromiumBrowserViewportSession) or getattr(session, "slot_type", None) == "chromium_browser"

    async def _wait_for_dom_readiness(self, session: BaseViewportSession) -> None:
        readiness_script = build_electron_dom_readiness_script()
        for attempt in range(self._DOM_READINESS_MAX_ATTEMPTS):
            result = await session.handle_action("execute", {"script": readiness_script})
            if result.get("success"):
                payload = result.get("result")
                if isinstance(payload, dict) and payload.get("ready"):
                    return
            if attempt < self._DOM_READINESS_MAX_ATTEMPTS - 1:
                await asyncio.sleep(self._DOM_READINESS_INTERVAL_SECONDS)

    def build_surface_session_contract(self, session: BaseViewportSession) -> SurfaceSessionContract:
        viewport_id = _resolve_viewport_id(session)
        return SurfaceSessionContract(
            surface_session_id=_surface_session_id_for(session.session_id),
            surface_kind=SurfaceKind.BROWSER,
            runtime_mode=BrowserRuntimeMode.CHROMIUM_ATTACHED,
            transport=BrowserTransport.ELECTRON_WEBSOCKET,
            attachment=SurfaceAttachmentMode.VISIBLE,
            status=_map_status(session.status),
            browser_session_id=_browser_session_id_for(session.session_id),
            viewport_id=viewport_id,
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
        viewport_id = _resolve_viewport_id(session)
        state_snapshot = session.get_state_snapshot()
        state = state_snapshot.get("state", {}) if isinstance(state_snapshot, dict) else {}
        is_connected = bool(state.get("connected"))
        return BrowserSessionContract(
            browser_session_id=_browser_session_id_for(session.session_id),
            surface_session_id=_surface_session_id_for(session.session_id),
            runtime_mode=BrowserRuntimeMode.CHROMIUM_ATTACHED,
            transport=BrowserTransport.ELECTRON_WEBSOCKET,
            attachment=SurfaceAttachmentMode.VISIBLE,
            status=_map_status(session.status),
            viewport_id=viewport_id,
            profile_strategy=BrowserProfileStrategy.USER_REUSE,
            target_control=dict(state["target_control"]) if isinstance(state.get("target_control"), dict) else None,
            current_target_id=_normalize_text(state.get("current_target_id")),
            current_url=_normalize_text(state.get("current_url")),
            current_title=_normalize_text(state.get("current_title")),
            is_connected=is_connected,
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


    async def _frame_execute(
        self,
        session: BaseViewportSession,
        path: BrowserFramePath,
        script: str,
        *,
        hit_test_point: bool = False,
        require_geometry: bool = True,
    ) -> tuple[dict[str, Any], BrowserFrameEvaluation | None]:
        """Run a DOM script in a frame document; geometry comes back in top-viewport CSS px."""
        response = await session.handle_action(
            "frame_execute",
            {"script": script, "frame": browser_frame_request_payload(path, include_geometry=True), "hit_test_point": hit_test_point},
        )
        frame = {"path": browser_frame_path_payload(path)}
        if isinstance(response, dict) and response.get("error_code") == "browser_frame_script_failed":
            return {"success": False, "error": response.get("error") or "Frame script failed", "error_code": "browser_frame_script_failed", "frame": frame}, None
        if not require_geometry and isinstance(response, dict) and response.get("script_completed") is True:
            # The script's own effect already happened; only the owner measurement failed afterwards.
            return {"success": True, "result": response.get("result"), "frame": {**frame, "geometry": "unavailable", "reason": response.get("reason")}}, None
        evaluation = assess_browser_frame_response(response, path)
        return {"success": True, "result": evaluation.result, "frame": {**frame, **evaluation.frame_payload()}}, evaluation

    async def _run_target_script(self, session: BaseViewportSession, request: BrowserActionRequest, script: str) -> dict[str, Any]:
        """Run a DOM script in the document holding the request's target (top page or frame)."""
        path = browser_frame_path_for_request(request)
        if not path:
            return await session.handle_action("execute", {"script": script})
        result, _ = await self._frame_execute(session, path, script, require_geometry=False)
        return result

    @staticmethod
    def _frame_input_params(target: Any) -> dict[str, Any]:
        """Input aimed at a frame target travels with its frame so Desktop routes it there."""
        frame = target.get("frame") if isinstance(target, dict) else None
        if not isinstance(frame, dict) or not frame.get("path"):
            return {}
        payload = browser_frame_request_payload(browser_frame_path_from_payload(frame["path"]), include_geometry=False)
        point = frame.get("point")
        if isinstance(point, dict) and point.get("x") is not None and point.get("y") is not None:
            payload["point"] = {"x": point["x"], "y": point["y"]}
        return {"frame": payload}

    async def _capture_frame_snapshot_nodes(
        self,
        session: BaseViewportSession,
        nodes: list[dict[str, Any]],
        options: BrowserSnapshotOptions,
        *,
        base_path: BrowserFramePath,
    ) -> list[dict[str, Any]]:
        async def execute_in_frame(path: BrowserFramePath, script: str) -> dict[str, Any]:
            return await session.handle_action(
                "frame_execute",
                {"script": script, "frame": browser_frame_request_payload(path, include_geometry=True)},
            )

        return await expand_browser_snapshot_frames(
            nodes,
            execute_in_frame=execute_in_frame,
            build_frame_script=lambda remaining: build_electron_dom_snapshot_script(
                max_depth=options.depth,
                node_limit=remaining,
                interactive_only=options.interactive,
                compact=options.compact,
            ),
            node_limit=BROWSER_SNAPSHOT_NODE_LIMIT,
            base_path=base_path,
        )

    async def _resolve_action_xy(
        self, session: BaseViewportSession, request: BrowserActionRequest, *, pointer_input: bool = True,
    ) -> tuple[int, int, dict[str, Any] | None]:
        if request.ref_hint is not None or request.target is not None:
            # Pointer input neither moves keyboard focus nor uses edge-clamped coordinates.
            target = await self._resolve_target(session, request, focus=not pointer_input, pointer_input=pointer_input)
            return int(target.get("x") or 0), int(target.get("y") or 0), target
        if request.x is not None and request.y is not None:
            return int(request.x), int(request.y), None
        state = dict(getattr(session, "state", {}) or {})
        pos = state.get("mouse_position") if isinstance(state.get("mouse_position"), dict) else {}
        return int(pos.get("x") or 0), int(pos.get("y") or 0), None

    @staticmethod
    def _store_mouse_position(session: BaseViewportSession, x: int, y: int) -> None:
        state = dict(getattr(session, "state", {}) or {})
        state["mouse_position"] = {"x": x, "y": y}
        session.state = state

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
            payload = {"ref": str(ref_value)}
            hint_payload = ChromiumAttachedBrowserRuntimeAdapter._snapshot_ref_hint_payload(hint_value)
            if hint_payload:
                payload["_hint"] = hint_value
                payload.update(hint_payload)
            return payload
        raise ValueError("drag_and_drop target requires source/target or source_ref/target_ref")

    @staticmethod
    def _public_drag_target_payload(payload: dict[str, Any]) -> dict[str, Any]:
        """Strip adapter-internal drag metadata before DOM script/public bridge use."""
        return {key: value for key, value in payload.items() if not str(key).startswith("_")}

    async def _resolve_drag_endpoint(self, session: BaseViewportSession, payload: dict[str, Any]) -> tuple[int, int, dict[str, Any]]:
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

    async def _execute_raw_action(self, session: BaseViewportSession, request: BrowserActionRequest) -> dict[str, Any]:
        if request.kind in {BrowserActionKind.MOUSE_MOVE, BrowserActionKind.MOUSE_DOWN, BrowserActionKind.MOUSE_UP, BrowserActionKind.MOUSE_WHEEL}:
            x, y, target = await self._resolve_action_xy(session, request)
            action_name = {
                BrowserActionKind.MOUSE_MOVE: "mousemove",
                BrowserActionKind.MOUSE_DOWN: "mousedown",
                BrowserActionKind.MOUSE_UP: "mouseup",
                BrowserActionKind.MOUSE_WHEEL: "mousewheel",
            }[request.kind]
            params = dict(request.params)
            params.update({"x": x, "y": y, "button": request.button or "left", "deltaX": request.delta_x or 0, "deltaY": request.delta_y or 0})
            if request.kind is not BrowserActionKind.MOUSE_WHEEL:
                params.update(self._pointer_modifier_params(request))
            if target is not None:
                params["target"] = target
                params["coordinate_space"] = "dom_client"
                params.update(self._frame_input_params(target))
            if request.repeat is not None:
                params["repeat"] = request.repeat
            if request.hold_ms is not None:
                params["hold_ms"] = request.hold_ms
            if request.kind is BrowserActionKind.MOUSE_WHEEL and target is not None:
                script = build_scroll_browser_target_script(
                    target=self._semantic_target_payload(request),
                    delta_x=request.delta_x or 0,
                    delta_y=request.delta_y or 0,
                )
                dom_result = await self._run_target_script(session, request, script)
                payload = dom_result.get("result") if dom_result.get("success") and isinstance(dom_result.get("result"), dict) else {}
                if payload.get("ok"):
                    return {
                        "success": True,
                        "dispatch_method": payload.get("dispatch_method") or "dom_semantic_scroll",
                        "effect_observed": bool(payload.get("effect_observed")),
                        "effect_status": payload.get("effect_status"),
                        "scroll_target": payload.get("scroll_target"),
                        "target": payload.get("target"),
                        "before": payload.get("before"),
                        "match_count": payload.get("match_count"),
                        "delta_x": payload.get("delta_x", request.delta_x or 0),
                        "delta_y": payload.get("delta_y", request.delta_y or 0),
                        "resolved_target": target,
                    }
            result = await session.handle_action(action_name, params)
            if result.get("success"):
                self._store_mouse_position(session, x, y)
                if target is not None:
                    result["resolved_target"] = target
            return result
        if request.kind in {BrowserActionKind.KEY_DOWN, BrowserActionKind.KEY_UP}:
            action_name = "keydown" if request.kind is BrowserActionKind.KEY_DOWN else "keyup"
            params = dict(request.params)
            params.update({"key": request.key, "modifiers": list(request.modifiers)})
            if request.repeat is not None:
                params["repeat"] = request.repeat
            if request.hold_ms is not None:
                params["hold_ms"] = request.hold_ms
            return await session.handle_action(action_name, params)
        if request.kind is BrowserActionKind.DRAG_AND_DROP:
            raw_params = dict(request.params)
            source_payload = self._target_payload_from_drag_params(
                raw_params.get("source"),
                raw_params.get("source_ref") or raw_params.get("sourceRef"),
                raw_params.get("source_hint"),
            )
            target_payload = self._target_payload_from_drag_params(
                raw_params.get("target"),
                raw_params.get("target_ref") or raw_params.get("targetRef"),
                raw_params.get("target_hint"),
            )
            sx, sy, source = await self._resolve_drag_endpoint(session, source_payload)
            tx, ty, target = await self._resolve_drag_endpoint(session, target_payload)
            source_frame = (source.get("frame") or {}).get("path") if isinstance(source, dict) else None
            target_frame = (target.get("frame") or {}).get("path") if isinstance(target, dict) else None
            if (source_frame or None) != (target_frame or None):
                return {
                    "success": False,
                    "error_code": "browser_frame_unsupported",
                    "error": "Drag and drop between different frame documents is not supported",
                    "reason": "cross_frame_drag",
                    "side_effect_started": False,
                }
            html5_script = build_html5_drag_and_drop_script(
                source=self._public_drag_target_payload(source_payload),
                target=self._public_drag_target_payload(target_payload),
            )
            if source_frame:
                dom_result, _ = await self._frame_execute(
                    session, browser_frame_path_from_payload(source_frame), html5_script, require_geometry=False,
                )
            else:
                dom_result = await session.handle_action("execute", {"script": html5_script})
            dom_payload = dom_result.get("result") if dom_result.get("success") and isinstance(dom_result.get("result"), dict) else {}
            if dom_payload.get("ok"):
                self._store_mouse_position(session, tx, ty)
                verification = dom_payload.get("verification") if isinstance(dom_payload.get("verification"), dict) else {}
                verification = dict(verification)
                verification.setdefault("verified", bool(dom_payload.get("verified") or dom_payload.get("effect_observed")))
                return {
                    "success": True,
                    "dispatch_method": dom_payload.get("dispatch_method") or "dom_html5_drag_event",
                    "effect_observed": bool(dom_payload.get("effect_observed")),
                    "effect_status": dom_payload.get("effect_status"),
                    "verification": verification,
                    "source": dom_payload.get("source"),
                    "target": dom_payload.get("target"),
                    "source_match_count": dom_payload.get("source_match_count"),
                    "target_match_count": dom_payload.get("target_match_count"),
                    "resolved_source": source,
                    "resolved_target": target,
                }
            # source_hint/target_hint are internal BrowserSnapshotRef objects used
            # only while resolving refs.  They must never cross the desktop
            # bridge/public result boundary, which is a JSON command envelope.
            params = {
                key: value
                for key, value in raw_params.items()
                if key not in {"source_hint", "sourceHint", "target_hint", "targetHint"}
            }
            params.update({
                "source": source,
                "target": target,
                "from": {"x": sx, "y": sy},
                "to": {"x": tx, "y": ty},
                "button": request.button or raw_params.get("button") or "left",
                "coordinate_space": "dom_client",
            })
            params.update({key: value for key, value in self._frame_input_params(source).items()})
            if "frame" in params:
                params["frame"].pop("point", None)
            result = await session.handle_action("drag_and_drop", params)
            if result.get("success"):
                self._store_mouse_position(session, tx, ty)
                result.setdefault("dispatch_method", "coordinate")
                if dom_payload:
                    result["dom_fallback"] = {
                        "ok": bool(dom_payload.get("ok")),
                        "error": dom_payload.get("error"),
                        "effect_observed": bool(dom_payload.get("effect_observed")),
                        "effect_status": dom_payload.get("effect_status"),
                    }
            return result
        raise ValueError(f"Unsupported raw browser action: {request.kind.value}")

    @staticmethod
    def _requires_action_probe(request: BrowserActionRequest) -> bool:
        if request.kind in {BrowserActionKind.CLICK, BrowserActionKind.DOUBLE_CLICK}:
            return True
        return ChromiumAttachedBrowserRuntimeAdapter._requires_post_action_settle(request)

    @staticmethod
    def _is_ctrl_v_paste_request(request: BrowserActionRequest) -> bool:
        if request.kind not in {BrowserActionKind.KEY, BrowserActionKind.PRESS}:
            return False
        normalized_key = str(request.key or "").strip().lower()
        normalized_modifiers = {str(item).strip().lower() for item in request.modifiers}
        return normalized_key == "v" and bool(normalized_modifiers & {"control", "ctrl", "meta", "command"})

    async def capture_pre_action_evidence(
        self,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
    ) -> dict[str, Any] | None:
        del policy
        if request.kind is BrowserActionKind.FILL:
            fields: list[dict[str, Any]] = []
            for field in request.fields:
                field_type = str(field.type or "text").strip().lower()
                expected = self._expected_form_value(field_type, field.value)
                target_request = BrowserActionRequest(
                    kind=BrowserActionKind.SCROLL_INTO_VIEW,
                    ref=field.ref,
                    target=field.target,
                    ref_hint=field.ref_hint,
                )
                verification = await self._verify_target_value(session, target_request, expected=expected)
                fields.append(
                    {
                        "ref": field.ref,
                        "type": field.type,
                        "target": field.target.to_dict() if field.target is not None else None,
                        "expected": expected,
                        "actual": verification.get("actual"),
                        "observed": verification.get("actual") is not None,
                    }
                )
            return {"kind": "fill", "fields": fields}
        if self._is_ctrl_v_paste_request(request):
            probe = await self._read_action_probe(session)
            if probe is None:
                return {"kind": "keyboard_paste", "observable": False}
            value = probe.get("active_element_value")
            return {
                "kind": "keyboard_paste",
                "observable": value is not None,
                "field_value_length": len(str(value)) if value is not None else None,
                "active_element": probe.get("active_element"),
                "active_element_role": probe.get("active_element_role"),
                "clipboard_receipts": {
                    "browser_runtime": {
                        "delivery_scope": "browser_runtime_only",
                        "delivery_confirmed": False,
                    },
                    "os_tool_runtime": {
                        "delivery_confirmed": False,
                    },
                },
            }
        return None

    async def verify_timed_out_mutation(
        self,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
        *,
        pre_action_evidence: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if request.kind is BrowserActionKind.FILL:
            before_fields = (
                list(pre_action_evidence.get("fields") or [])
                if isinstance(pre_action_evidence, dict)
                else []
            )
            verified_fields: list[dict[str, Any]] = []
            committed_count = 0
            not_applied_count = 0
            unknown_count = 0
            for index, field in enumerate(request.fields):
                field_type = str(field.type or "text").strip().lower()
                expected = self._expected_form_value(field_type, field.value)
                target_request = BrowserActionRequest(
                    kind=BrowserActionKind.SCROLL_INTO_VIEW,
                    ref=field.ref,
                    target=field.target,
                    ref_hint=field.ref_hint,
                )
                verification = await self._verify_target_value(session, target_request, expected=expected)
                before = before_fields[index] if index < len(before_fields) and isinstance(before_fields[index], dict) else {}
                actual = verification.get("actual")
                committed = bool(verification.get("verified"))
                observed = actual is not None
                unchanged = observed and bool(before.get("observed")) and actual == before.get("actual")
                if committed:
                    field_status = "committed"
                    committed_count += 1
                elif unchanged:
                    field_status = "not_applied"
                    not_applied_count += 1
                else:
                    field_status = "unknown"
                    unknown_count += 1
                verified_fields.append(
                    {
                        "ref": field.ref,
                        "type": field.type,
                        "target": field.target.to_dict() if field.target is not None else None,
                        "status": field_status,
                        "verified": committed,
                        "expected": expected,
                        "actual": actual,
                    }
                )
            if verified_fields and committed_count == len(verified_fields):
                effect_status = "committed"
            elif verified_fields and not_applied_count == len(verified_fields):
                effect_status = "not_applied"
            elif committed_count:
                effect_status = "partial"
            else:
                effect_status = "unknown"
            return {
                "effect_status": effect_status,
                "acknowledgement": {
                    "status": effect_status,
                    "fields": verified_fields,
                },
            }
        if self._is_ctrl_v_paste_request(request):
            probe = await self._read_action_probe(session)
            value = probe.get("active_element_value") if isinstance(probe, dict) else None
            before_length = (
                pre_action_evidence.get("field_value_length")
                if isinstance(pre_action_evidence, dict)
                else None
            )
            current_length = len(str(value)) if value is not None else None
            observable = value is not None and before_length is not None
            unchanged = observable and current_length == before_length
            receipts = (
                dict(pre_action_evidence.get("clipboard_receipts") or {})
                if isinstance(pre_action_evidence, dict)
                else {}
            )
            return {
                "effect_status": "not_applied" if unchanged else "unknown",
                "acknowledgement": {
                    "status": "not_applied" if unchanged else "unknown",
                    "mutation": "keyboard_paste",
                    "postcondition": {
                        "field_value_length": current_length,
                        "verified": bool(unchanged),
                    },
                    "clipboard_receipts": receipts,
                    **({} if unchanged else {"reason": "paste_postcondition_not_conclusive"}),
                },
            }
        return await super().verify_timed_out_mutation(
            session,
            request,
            policy,
            pre_action_evidence=pre_action_evidence,
        )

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
        bind = getattr(session, "bind_explicit_target", None)
        if not callable(bind):
            raise BrowserBackgroundTargetUnsupportedError(
                "This visible browser bridge cannot pin commands to an explicit tab; use tab_select first.",
                payload={"target_id": target_id, "side_effect_started": False},
            )
        if target_generation is None:
            raise BrowserTargetGenerationRequiredError(
                "Explicit target_id requires target_generation from tabs",
                payload={"target_id": target_id, "side_effect_started": False},
            )
        # Desktop validates the exact retained guest and generation for every command.
        token = bind(target_id, target_generation)
        try:
            yield
        finally:
            session.reset_action_target(token)

    async def execute_action(
        self,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserActionResult:
        if request.kind is BrowserActionKind.WAIT and request.time_ms is not None:
            return await self._execute_action_bound(session, request, policy, operator_ai_id=operator_ai_id)
        bind = getattr(session, "bind_action_target", None)
        explicit_target = _normalize_text(request.params.get("target_id") or request.params.get("targetId"))
        unbound_kinds = {BrowserActionKind.TAB_NEW, BrowserActionKind.TAB_SELECT, BrowserActionKind.TAB_CLOSE}
        if explicit_target is None:
            unbound_kinds.add(BrowserActionKind.GET_STATE)
        if not callable(bind) or request.kind in unbound_kinds:
            return await self._execute_action_bound(session, request, policy, operator_ai_id=operator_ai_id)
        if explicit_target is None and not getattr(session, "state", {}).get("target_generation"):
            # Bind the first command to a fresh runtime observation, not a guessed neighbour.
            await session.handle_action("get_state", {})
        if explicit_target is not None and request.target_generation is None:
            return BrowserActionResult(kind=request.kind, success=False, error="Explicit target requires target_generation", payload={"error_code": "browser_target_generation_required", "side_effect_started": False})
        token = bind(request)
        try:
            return await self._execute_action_bound(session, request, policy, operator_ai_id=operator_ai_id)
        finally:
            session.reset_action_target(token)

    def _record_visible_destination_scope(
        self,
        session: BaseViewportSession,
        target_url: str | None,
        *,
        source: str,
    ) -> BrowserDestinationScope:
        """Record the destination class this explicit navigation selects.

        The visible runtime has no request-stage interception, so this record is
        the only durable statement of what the session may reach: later actions
        read it instead of re-deriving reach from whatever the page now reports.
        """

        scope = browser_destination_scope_for_explicit_request(target_url, source=source)
        state = dict(getattr(session, "state", {}) or {})
        state["destination_scope"] = record_browser_destination_scope(scope)
        session.state = state
        return scope

    def _recorded_visible_destination_scope_allows_local(self, session: BaseViewportSession) -> bool:
        """Whether the scope this session recorded permits local targets.

        Unrecorded means public.  The visible runtime has no request-stage
        interception, so this recorded scope is the only thing standing between a
        public page and a redirect into host files or the local network.
        """

        state = dict(getattr(session, "state", {}) or {})
        return browser_destination_scope_allows_local_targets(state.get("destination_scope"))

    async def _execute_action_bound(
        self,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserActionResult:
        del operator_ai_id
        if request.kind in {BrowserActionKind.NAVIGATE, BrowserActionKind.TAB_NEW}:
            requested_url = request.url or request.params.get("url") or "about:blank"
            # Local development work stays possible, but only because the caller
            # explicitly named a local target.  The same session sent to a public
            # page drops to the public scope, so a later redirect, subresource or
            # script cannot turn a public page into local-network access.
            source = 'explicit_navigate' if request.kind is BrowserActionKind.NAVIGATE else 'explicit_tab_new'
            destination_scope = browser_destination_scope_for_explicit_request(requested_url, source=source)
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
            self._record_visible_destination_scope(session, requested_url, source=source)
        needs_post_action_settle = self._requires_action_probe(request)
        requested_coordinate_space = str(request.params.get("coordinate_space") or request.params.get("coordinateSpace") or "dom_client").strip().lower()
        needs_coordinate_probe = (
            request.kind in {BrowserActionKind.CLICK, BrowserActionKind.DOUBLE_CLICK, BrowserActionKind.UPLOAD}
            and request.target is None
            and request.ref_hint is None
            and request.x is not None
            and request.y is not None
            and requested_coordinate_space in {"", "dom_client", "dom_client_css_px"}
        )
        action_probe_before = (
            await self._read_action_probe(session)
            if needs_coordinate_probe or needs_post_action_settle
            else None
        )
        coordinate_transform = None
        if action_probe_before is not None and needs_coordinate_probe:
            coordinate_transform = clamp_coordinate_transform(
                request.x,
                request.y,
                self._build_action_coordinate_display_snapshot(action_probe_before),
            )
            if coordinate_transform is not None:
                request = replace(
                    request,
                    x=coordinate_transform.resolved_x,
                    y=coordinate_transform.resolved_y,
                )
        try:
            if request.kind is BrowserActionKind.GET_STATE:
                result = await self._execute_state_action(session)
            elif request.kind in {BrowserActionKind.CONSOLE, BrowserActionKind.EMULATE}:
                result = await session.handle_action("automation_features", {**request.params, "feature": request.kind.value})
            elif request.kind is BrowserActionKind.FIND:
                from kait_os_main.services.browser.snapshot.dom import build_find_browser_targets_script
                target = self._semantic_target_payload(request) if request.target or request.ref_hint else {"selector": request.selector} if request.selector else {"text": request.text}
                script = build_find_browser_targets_script(target=target, limit=request.params.get("limit", 20))
                frame_path = browser_frame_path_for_request(request)
                if frame_path:
                    bridge_result, _ = await self._frame_execute(session, frame_path, script)
                    frame_selectors = [hop.selector for hop in frame_path]
                    if all(frame_selectors):
                        bridge_result["result"] = with_find_frame_selector(bridge_result.get("result"), frame_selectors)
                else:
                    bridge_result = await session.handle_action("execute", {"script": script})
                payload = bridge_result.get("result") if isinstance(bridge_result.get("result"), dict) else {}
                result = {**payload, "success": bridge_result.get("success") is True and payload.get("ok") is True}
                if not result["success"]:
                    result["error"] = payload.get("error") or bridge_result.get("error") or "Browser find returned an invalid payload"
            elif request.kind is BrowserActionKind.WAIT:
                result = await self._execute_wait_action(session, request)
            elif request.kind is BrowserActionKind.SCREENSHOT:
                result = await self._execute_screenshot_action(session, request)

            elif request.kind is BrowserActionKind.OVERVIEW:
                result = await self._execute_page_overview_action(session, request)
            elif request.kind is BrowserActionKind.FILL:
                result = await self._execute_fill_action(session, request)
            elif request.kind is BrowserActionKind.HOVER:
                result = await self._execute_hover_action(session, request)
            elif request.kind is BrowserActionKind.CHECK:
                result = await self._execute_boolean_target_action(session, request, desired_checked=True)
            elif request.kind is BrowserActionKind.UNCHECK:
                result = await self._execute_boolean_target_action(session, request, desired_checked=False)
            elif request.kind in {
                BrowserActionKind.MOUSE_MOVE,
                BrowserActionKind.MOUSE_DOWN,
                BrowserActionKind.MOUSE_UP,
                BrowserActionKind.MOUSE_WHEEL,
                BrowserActionKind.KEY_DOWN,
                BrowserActionKind.KEY_UP,
                BrowserActionKind.DRAG_AND_DROP,
            }:
                result = await self._execute_raw_action(session, request)
            elif request.kind is BrowserActionKind.EVALUATE:
                result = await self._execute_evaluate_action(session, request)
            elif request.kind is BrowserActionKind.RESIZE:
                result = await self._execute_resize_action(session, request)
            elif request.kind is BrowserActionKind.UPLOAD:
                result = await self._execute_upload_action(session, request)
            elif request.kind in {
                BrowserActionKind.TAB_NEW,
                BrowserActionKind.TAB_CLOSE,
                BrowserActionKind.TAB_SELECT,
            }:
                result = await self._execute_tab_action(session, request)
            elif request.target is not None or request.ref_hint is not None:
                result = await self._execute_target_action(session, request)
            elif request.kind is BrowserActionKind.TYPE:
                result = await self._execute_focus_routed_type(session, request)
            else:
                action_name, params = self._translate_request(request)
                result = await session.handle_action(action_name, params)
        except BrowserTargetResolutionError as exc:
            bridge_failure = exc.payload if isinstance(getattr(exc, "payload", None), dict) else {}
            if bridge_failure.get("error_code") in _DIALOG_PAUSED_ERROR_CODES:
                # The page is paused by a JavaScript dialog; that, not the target, is what to act on.
                result = dict(bridge_failure)
            else:
                result = {
                    "success": False,
                    "error": str(exc),
                    "error_code": getattr(exc, "error_code", "browser_target_resolution_failed"),
                    "resolved_target": dict(exc.payload) if isinstance(getattr(exc, "payload", None), dict) else None,
                }
        if result.get("success") and action_probe_before is not None and needs_post_action_settle:
            observed_dialog_count_before = self._observed_dialog_count(action_probe_before.get("observed"))
            settle_payload = await self._wait_for_post_action_settle(
                session,
                baseline=action_probe_before,
                request=request,
            )
            observed_dialog_delta = self._observed_dialog_count(settle_payload.get("post_action_observed")) > observed_dialog_count_before
            if request.kind is BrowserActionKind.NAVIGATE:
                # The guard keeps validating whatever URL the runtime actually landed on,
                # including the bridge-reported one: a redirect can reach a blocked host
                # before any document probe confirms it, and that must still be blocked.
                guard_url = settle_payload.get("post_action_url") or result.get("url")
                assert_browser_navigation_final_url_allowed(
                    request.url,
                    guard_url,
                    policy,
                    allow_local_targets=destination_scope.allows_local_url(guard_url),
                )
                # Report final_url only when the URL was read from the landed document.
                # The bridge acknowledges a navigation as soon as the guest accepts it, so
                # `result["url"]` is the requested URL, and a backgrounded or still-loading
                # tab leaves the bridge URL pointing at the previous document. Reporting
                # either as final_url made callers re-check with evaluate on every navigate.
                document_observation = settle_payload.get("document_observation")
                observation = document_observation if isinstance(document_observation, dict) else {}
                observed_url = _normalize_text(observation.get("document_url"))
                if observed_url and observation.get("status") == "coherent" and settle_payload.get("post_action_document_observed"):
                    result["final_url"] = observed_url
            if "verification" in result and "verification" in settle_payload:
                settle_payload["page_verification"] = settle_payload.pop("verification")
            settle_payload.pop("post_action_document_observed", None)
            result.update(settle_payload)
            self._apply_visible_dispatch_verification(
                request=request,
                result=result,
                post_action_changed=bool(settle_payload.get("post_action_changed")),
                observed_dialog_delta=observed_dialog_delta,
            )
        payload = {
            key: value
            for key, value in result.items()
            if key not in {"success", "error"}
        }
        if coordinate_transform is not None:
            payload["coordinate_transform"] = coordinate_transform.to_dict()
        return BrowserActionResult(
            kind=request.kind,
            success=bool(result.get("success")),
            payload=payload,
            error=str(result.get("error")) if result.get("error") is not None else None,
        )

    async def _execute_resize_action(self, session: BaseViewportSession, request: BrowserActionRequest) -> dict[str, object]:
        # The attached bridge configures an AI raster profile, not necessarily the
        # guest's layout viewport. Never call its acknowledgement responsive proof.
        profile = _viewport_profile_from_resize_request(request)
        result = await session.handle_action("set_viewport_profile", {"viewport_profile": profile})
        if not result.get("success"):
            return result
        expected = profile.get("page_viewport_css_px")
        try:
            observation = await session.handle_action("execute", {
                "script": "({width: window.innerWidth, height: window.innerHeight})",
            })
            actual = observation.get("result") if observation.get("success") else None
        except Exception:
            actual = None
        measured = (
            isinstance(actual, dict)
            and all(isinstance(actual.get(key), (int, float)) and not isinstance(actual.get(key), bool)
                    and actual[key] > 0 for key in ("width", "height"))
        )
        matched = measured and (not expected or all(abs(actual[key] - expected[key]) <= 1 for key in ("width", "height")))
        result = {**result, "requested_css_viewport": expected,
                  "observed_css_viewport": actual if measured else None,
                  "verification": "observed" if matched else "mismatch" if measured else "unobservable"}
        if not matched:
            result.update(success=False, error_code="browser_resize_unverified",
                          error="AI viewport profile was set, but the requested page CSS viewport was not observed",
                          side_effect_started=True, effect_status="applied_unverified",
                          recovery={"safe_retry": True, "next_action": "observe_state",
                                    "hint": "Attached resize may change only the AI raster profile. Do not use it as responsive-layout acceptance; inspect observed_css_viewport."})
        return result

    async def _execute_evaluate_action(self, session: BaseViewportSession, request: BrowserActionRequest) -> dict[str, object]:
        async def execute(script: str) -> BrowserEvaluateTransportReply:
            return bridge_evaluate_reply(await session.handle_action("execute", {"script": script}))

        # Electron's executeJavaScript reports a compile error only as a fixed
        # sentence without a position; the wrapper itself can never throw.
        execution = await execute_browser_evaluate_plan(
            plan_browser_evaluate_request(request),
            execute,
            is_compile_failure=electron_evaluate_reply_is_compile_failure,
            position_label="the visible runtime reports no position",
        )
        outcome: dict[str, object] = {"success": execution.success, **execution.payload}
        if execution.error is not None:
            outcome["error"] = execution.error
        return outcome

    async def _execute_state_action(self, session: BaseViewportSession) -> dict[str, Any]:
        state = await session.handle_action("get_state", {})
        if not state.get("success"):
            return state
        self._ingest_observed_state_from_bridge(session, state)
        probe = await self._read_action_probe(session)
        if probe is None:
            return _enrich_visible_source_identity(
                session,
                state,
                _capture_source_from_result(state),
                update_session_state=True,
            )
        enriched = dict(state)
        enriched.update(url=probe.get("url"), title=probe.get("title"),
                        document_observation=probe.get("document_observation"), ready=probe.get("ready"))
        if probe.get("text_sample"):
            enriched["text_excerpt"] = probe.get("text_sample")
        if probe.get("text_length") is not None:
            enriched["text_length"] = probe.get("text_length")
        display_snapshot = build_display_snapshot(probe)
        if display_snapshot is not None:
            enriched["display_snapshot"] = display_snapshot.to_dict()
        observed = self._observed_state_summary(session)
        if observed is not None:
            enriched["observed"] = observed
        return _enrich_visible_source_identity(
            session,
            enriched,
            _capture_source_from_result(enriched),
            update_session_state=True,
        )

    async def _execute_screenshot_action(self, session: BaseViewportSession, request: BrowserActionRequest) -> dict[str, Any]:
        params: dict[str, Any] = dict(request.params or {})
        # Same inner capture budget the Browser-Use runtime uses, from the one resolver:
        # a pixel capture must expire before the action it belongs to, on every runtime.
        capture_timeout_ms = browser_timeouts.resolve_browser_screenshot_capture_timeout_ms(request.timeout_ms)
        if capture_timeout_ms > 0:
            params.setdefault("timeout_ms", capture_timeout_ms)
            params.setdefault("timeoutMs", capture_timeout_ms)
            params.setdefault("totalTimeoutMs", capture_timeout_ms)
        result = await session.handle_action("screenshot", params)
        capture_source = _capture_source_from_result(result)
        if capture_source is not None:
            result = dict(result)
            result.pop("captureSource", None)
            result["capture_source"] = capture_source
        if not result.get("success"):
            return result
        if _capture_source_requires_failure(capture_source):
            return {
                "success": False,
                "error": str(result.get("error") or _capture_source_failure_message(capture_source)),
                "error_code": "browser_screenshot_capture_source_mismatch",
                "capture_source": capture_source,
                "diagnostics": result.get("diagnostics") if isinstance(result.get("diagnostics"), dict) else None,
            }
        result = _enrich_visible_source_identity(
            session,
            result,
            capture_source,
            update_session_state=True,
        )
        if not _capture_source_is_model_visible_browser_content(capture_source):
            return {
                "success": False,
                "error": _capture_source_unverified_message(capture_source),
                "error_code": "browser_screenshot_capture_source_unverified",
                "capture_source": capture_source,
                "source_identity": result.get("source_identity"),
                "diagnostics": result.get("diagnostics") if isinstance(result.get("diagnostics"), dict) else None,
            }
        screenshot_b64 = result.get("screenshot_b64") or result.get("screenshot")
        if not isinstance(screenshot_b64, str) or not screenshot_b64.strip():
            return {"success": False, "error": "Electron browser screenshot payload is missing image data"}
        viewport_width = _positive_int(result.get("width"))
        viewport_height = _positive_int(result.get("height"))
        raw_coordinate_space = result.get("coordinateSpace") if isinstance(result.get("coordinateSpace"), dict) else result.get("coordinate_space")
        coordinate_space = dict(raw_coordinate_space) if isinstance(raw_coordinate_space, dict) else {
            "coordinate_system": "viewport_css_px",
            "unit": "css_px",
            "origin": "top_left",
            "viewport_width": viewport_width or 0,
            "viewport_height": viewport_height or 0,
            "width": viewport_width or 0,
            "height": viewport_height or 0,
        }
        if result.get("url"):
            coordinate_space["current_url"] = result.get("url")
        if result.get("title"):
            coordinate_space["current_title"] = result.get("title")
        artifact_payload = materialize_browser_screenshot_base64(
            session_id=session.session_id,
            screenshot_b64=screenshot_b64,
            mime_type=(
                result.get("mime_type")
                if isinstance(result.get("mime_type"), str)
                else result.get("mimeType")
                if isinstance(result.get("mimeType"), str)
                else "image/png"
            ),
            source="chromium_attached",
            url=result.get("url") if isinstance(result.get("url"), str) else None,
            title=result.get("title") if isinstance(result.get("title"), str) else None,
            extra={
                **{
                    key: value
                    for key, value in result.items()
                    if key not in {
                        "success",
                        "error",
                        "screenshot",
                        "screenshot_b64",
                        "content",
                        "coordinateSpace",
                        "coordinate_space",
                        "captureSource",
                        # These are action-space declarations from the controller,
                        # not the decoded PNG dimensions owned by the artifact.
                        "width",
                        "height",
                    }
                },
                **({"capture_source": capture_source} if capture_source is not None else {}),
            },
            coordinate_space=coordinate_space if viewport_width and viewport_height else None,
            resize_to_coordinate_space=False,
        )
        element_clip = request.params.get("element_clip")
        if request.params.get("clip") is not None or element_clip is not None or request.params.get("scale", 1) != 1:
            from kait_os_main.services.browser.runtime_artifacts import (
                BrowserScreenshotRegionError,
                materialize_browser_screenshot_region,
            )
            try:
                artifact_payload = materialize_browser_screenshot_region(
                    session.session_id, artifact_payload,
                    clip=request.params.get("clip"), scale=request.params.get("scale", 1),
                    element_clip=element_clip,
                )
            except BrowserScreenshotRegionError as exc:
                return {"success": False, **exc.to_failure_payload()}
        artifact_payload = self._annotate_repeated_screenshot_frame(session, artifact_payload)
        artifact_payload["success"] = True
        return artifact_payload

    def _annotate_repeated_screenshot_frame(
        self, session: BaseViewportSession, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Delegate to the one owner of the repeated-frame fact.

        This used to hold its own copy of the check, scoped by
        ``browser_session_id|user|owner|bound``. Two problems with that: the scope
        changed whenever ``bound_ai_id`` differed between calls, so the previous digest
        was never seen, and this adapter is not even instantiated for live sessions
        (``RemoteViewportSession`` resolves to ``RemoteChromiumRuntimeAdapter``), so a
        fix living here never reached the surface. The fact and its scope now live in
        ``screenshot_freshness`` and both adapters call it.
        """
        return annotate_repeated_screenshot_frame(
            payload,
            runtime_state=self._runtime_state,
            browser_session_id=session.session_id,
        )


    async def _execute_page_overview_action(self, session: BaseViewportSession, request: BrowserActionRequest) -> dict[str, Any]:
        params: dict[str, Any] = dict(request.params or {})
        capture_timeout_ms = (
            request.timeout_ms
            if request.timeout_ms is not None
            else browser_timeouts.BROWSER_OVERVIEW_TIMEOUT_MS
        )
        if capture_timeout_ms > 0:
            params.setdefault("timeout_ms", capture_timeout_ms)
            params.setdefault("timeoutMs", capture_timeout_ms)
            params.setdefault("totalTimeoutMs", capture_timeout_ms)
        result = await session.handle_action("overview", params)
        capture_source = _capture_source_from_result(result)
        if capture_source is not None:
            result = dict(result)
            result.pop("captureSource", None)
            result["capture_source"] = capture_source
        if not result.get("success"):
            return result
        if _capture_source_requires_failure(capture_source):
            return {
                "success": False,
                "error": str(result.get("error") or _capture_source_failure_message(capture_source)),
                "error_code": "browser_overview_capture_source_mismatch",
                "capture_source": capture_source,
                "diagnostics": result.get("diagnostics") if isinstance(result.get("diagnostics"), dict) else None,
            }
        result = _enrich_visible_source_identity(
            session,
            result,
            capture_source,
            update_session_state=True,
        )
        if not _capture_source_is_model_visible_browser_content(capture_source):
            return {
                "success": False,
                "error": _capture_source_unverified_message(capture_source),
                "error_code": "browser_overview_capture_source_unverified",
                "capture_source": capture_source,
                "source_identity": result.get("source_identity"),
                "diagnostics": result.get("diagnostics") if isinstance(result.get("diagnostics"), dict) else None,
            }
        screenshot_b64 = result.get("screenshot_b64") or result.get("screenshot")
        if not isinstance(screenshot_b64, str) or not screenshot_b64.strip():
            return {"success": False, "error": "Electron browser overview payload is missing image data"}
        document_width = _positive_int(result.get("document_width") or result.get("documentWidth"))
        document_height = _positive_int(result.get("document_height") or result.get("documentHeight"))
        captured_document_width = _positive_int(result.get("captured_document_width") or result.get("capturedDocumentWidth"))
        captured_document_height = _positive_int(result.get("captured_document_height") or result.get("capturedDocumentHeight"))
        stabilization = result.get("stabilization") if isinstance(result.get("stabilization"), dict) else None
        coordinate_space = {
            "coordinate_system": "document_css_px",
            "unit": "css_px",
            "origin": "top_left",
            "page_width": document_width or captured_document_width or 0,
            "page_height": document_height or captured_document_height or 0,
            "viewport_width": document_width or captured_document_width or 0,
            "viewport_height": _positive_int((stabilization or {}).get("viewport_height")) or 0,
        }
        artifact_payload = materialize_browser_page_overview_base64(
            session_id=session.session_id,
            screenshot_b64=screenshot_b64,
            source="chromium_attached",
            mime_type=(
                result.get("mime_type")
                if isinstance(result.get("mime_type"), str)
                else result.get("mimeType")
                if isinstance(result.get("mimeType"), str)
                else "image/png"
            ),
            url=result.get("url") if isinstance(result.get("url"), str) else None,
            title=result.get("title") if isinstance(result.get("title"), str) else None,
            page_width=document_width or captured_document_width,
            page_height=document_height or captured_document_height,
            coordinate_space=coordinate_space,
            columns=params.get("columns"),
            tile_height=_positive_int(params.get("tile_height") or params.get("tileHeight")) or 1200,
            max_tiles=_positive_int(params.get("max_tiles") or params.get("maxTiles")) or 24,
            max_height=_positive_int(params.get("max_height") or params.get("maxHeight")) or 30000,
            extra={
                "view": params.get("view", "contact_sheet"),
                "capture_method": result.get("capture_method") or result.get("captureMethod"),
                "captured_document_width": captured_document_width,
                "captured_document_height": captured_document_height,
                "stabilization": stabilization,
                "capture_source": capture_source,
                "source_identity": result.get("source_identity"),
                "diagnostics": result.get("diagnostics") if isinstance(result.get("diagnostics"), dict) else None,
            },
        )
        artifact_payload["success"] = True
        return artifact_payload

    async def capture_snapshot(
        self,
        session: BaseViewportSession,
        options: BrowserSnapshotOptions,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserSnapshotContract:
        del policy, operator_ai_id
        await self._wait_for_dom_readiness(session)
        script = build_electron_dom_snapshot_script(
            max_depth=options.depth,
            interactive_only=options.interactive,
            compact=options.compact,
            root_element_token=options.root_element_token,
        )
        root_frame_path = browser_frame_path_from_tokens(options.root_frame_path)
        if root_frame_path:
            result, _ = await self._frame_execute(session, root_frame_path, script)
        else:
            result = await session.handle_action("execute", {"script": script})
        if not result.get("success"):
            raise RuntimeError(str(result.get("error") or "Failed to capture browser snapshot"))
        raw_snapshot = result.get("result")
        if not isinstance(raw_snapshot, dict):
            raise RuntimeError("Browser snapshot script returned an invalid payload")
        if raw_snapshot.get("ok") is False and raw_snapshot.get("error_code") == "browser_snapshot_ref_stale":
            raise BrowserSnapshotRefStaleError(str(raw_snapshot.get("error") or "Snapshot root element is stale"))
        nodes = raw_snapshot.get("nodes")
        if not isinstance(nodes, list):
            raise RuntimeError("Browser snapshot payload is missing nodes")
        try:
            probe = await self._read_action_probe(session)
        except Exception:
            probe = None
        command_target_id = _normalize_text(result.get("target_id") or result.get("targetId"))
        command_generation = _positive_int(result.get("target_generation"))
        if command_target_id and probe and (command_target_id != probe.get("target_id") or command_generation != probe.get("target_generation")):
            raise BrowserSnapshotRefStaleError("Browser target changed during snapshot; capture again")
        projected_nodes = project_snapshot_nodes_to_input_space(nodes, probe)
        projected_nodes = await self._capture_frame_snapshot_nodes(session, projected_nodes, options, base_path=root_frame_path)
        snapshot_target_id = command_target_id or _normalize_text(
            raw_snapshot.get("target_id") or raw_snapshot.get("targetId") or (probe or {}).get("target_id")
        )
        # A frame subtree still describes the page: identity is the top document's.
        document = (probe or {}) if root_frame_path else raw_snapshot
        return build_ai_snapshot_from_dom_nodes(
            browser_session_id=_browser_session_id_for(session.session_id),
            nodes=projected_nodes,
            compact=options.compact,
            current_url=document.get("url") if isinstance(document.get("url"), str) else None,
            current_title=document.get("title") if isinstance(document.get("title"), str) else None,
            target_id=snapshot_target_id,
            target_epoch=command_generation or _positive_int((probe or {}).get("target_generation")) or 0,
            max_chars=options.max_chars,
            refs_mode=options.refs_mode,
            **snapshot_ref_formatter_kwargs(options),
        )


    async def probe_point_for_asset_candidates(
        self,
        session: BaseViewportSession,
        x: float,
        y: float,
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        """Collect deterministic read-only asset candidates under a viewport point."""
        del policy
        result = await session.handle_action(
            "execute",
            {"script": build_asset_point_probe_script(float(x), float(y))},
        )
        if not result.get("success"):
            raise RuntimeError(str(result.get("error") or "Browser asset point probe failed"))
        payload = result.get("result")
        if not isinstance(payload, dict) or payload.get("ok") is False:
            raise RuntimeError(str((payload or {}).get("error") if isinstance(payload, dict) else "Browser asset point probe returned an invalid payload"))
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
        payload = {str(key): value for key, value in dict(params or {}).items() if not str(key).startswith("_")}
        timeout_ms = resolve_browser_download_timeout_ms(payload)
        payload.pop("timeout_ms", None)
        payload.pop("timeoutMs", None)
        payload.update({
            "x": float(x),
            "y": float(y),
            "download_timeout_ms": timeout_ms,
            "asset_name": payload.get("asset_name") or payload.get("filename") or payload.get("name"),
        })
        result = await session.handle_action("click_and_collect_download", payload)
        if not result.get("success"):
            return {"success": False, "error": result.get("error") or "Chromium-attached download collection failed", **{k: v for k, v in result.items() if k not in {"success", "error"}}}
        return result

    async def select_copy_to_asset(
        self,
        session: BaseViewportSession,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        del policy
        result = await session.handle_action(
            "execute",
            {"script": build_select_copy_to_asset_script(params)},
        )
        if not result.get("success"):
            return {"success": False, "error": result.get("error") or "Selection/text extraction failed"}
        payload = result.get("result")
        if not isinstance(payload, dict) or payload.get("ok") is False:
            return {"success": False, "error": str((payload or {}).get("error") if isinstance(payload, dict) else "Selection/text extraction returned an invalid payload")}
        return {"success": True, **payload}

    async def _execute_tab_action(self, session: BaseViewportSession, request: BrowserActionRequest) -> dict[str, Any]:
        params = dict(request.params)
        if request.kind is BrowserActionKind.TAB_NEW:
            params["url"] = request.url or params.get("url") or "about:blank"
        else:
            target_id = _normalize_text(params.get("target_id") or params.get("targetId"))
            if not target_id or request.target_generation is None:
                return {"success": False, "error_code": "browser_target_generation_required", "error": "Tab mutation requires target_id and target_generation", "side_effect_started": False}
            params["target_id"] = target_id
            params["target_generation"] = request.target_generation
        result = await session.handle_action(request.kind.value, params)
        if result.get("success") and not result.get("background_target"):
            # Refs belong to the selected tab; a tab opened in the background leaves them valid.
            self._runtime_state.clear_snapshot(_browser_session_id_for(session.session_id))
        return result

    async def list_tabs(
        self,
        session: BaseViewportSession,
        policy: BrowserPolicyContract,
    ) -> list[BrowserTabContract]:
        del policy
        result = await session.handle_action("list_targets", {})
        if not result.get("success"):
            raise RuntimeError(str(result.get("error") or "Failed to list browser targets"))
        targets = result.get("targets")
        if not isinstance(targets, list):
            raise RuntimeError("Browser target listing returned an invalid payload")
        tabs: list[BrowserTabContract] = []
        for item in targets:
            if not isinstance(item, dict):
                continue
            target_id = item.get("targetId")
            if not isinstance(target_id, str):
                continue
            tabs.append(
                BrowserTabContract(
                    target_id=target_id,
                    target_generation=_positive_int(item.get("target_generation") or item.get("targetGeneration")),
                    active=bool(item.get("active", False)),
                    url=item.get("url") if isinstance(item.get("url"), str) else None,
                    title=item.get("title") if isinstance(item.get("title"), str) else None,
                )
            )
        return tabs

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
        del policy, operator_ai_id
        result = await session.handle_action(
            "execute",
            {"script": build_browser_dom_extract_script(kind=kind.value, limit=limit, max_chars=max_chars)},
        )
        if not result.get("success"):
            raise RuntimeError(str(result.get("error") or "Failed to extract structured browser content"))
        payload = result.get("result")
        if not isinstance(payload, dict) or not payload.get("ok"):
            raise RuntimeError(str((payload or {}).get("error") or "Structured browser extract returned an invalid payload"))
        return payload


    @staticmethod
    def _runtime_browser_session_id(session: BaseViewportSession) -> str:
        return _browser_session_id_for(session.session_id)

    @staticmethod
    def _runtime_state_scope_key(session: BaseViewportSession) -> str:
        user_id = str(getattr(session, "user_id", "") or "")
        owner_profile_id = str(getattr(session, "owner_profile_id", "") or "")
        bound_ai_id = str(getattr(session, "bound_ai_id", "") or "")
        return "|".join(
            (
                _browser_session_id_for(session.session_id),
                f"user:{user_id}",
                f"owner:{owner_profile_id}",
                f"bound:{bound_ai_id}",
            )
        )

    def _state_table(self, session: BaseViewportSession, key: str, default: Any) -> Any:
        browser_session_id = self._runtime_browser_session_id(session)
        scope_key = self._runtime_state_scope_key(session)
        if self._runtime_state.has_table(browser_session_id, scope_key, key):
            return self._runtime_state.get_table(browser_session_id, scope_key, key, default)
        state = dict(getattr(session, "state", {}) or {})
        return state.get(key, default)

    def _write_state_table(self, session: BaseViewportSession, key: str, value: Any) -> None:
        self._runtime_state.set_table(
            self._runtime_browser_session_id(session),
            self._runtime_state_scope_key(session),
            key,
            value,
        )
        state = dict(getattr(session, "state", {}) or {})
        state[key] = value
        session.state = state

    def record_observed_event(
        self,
        session: BaseViewportSession,
        *,
        kind: str,
        event: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        observed = append_browser_observed_event(
            self._state_table(session, OBSERVED_STATE_TABLE_KEY, empty_browser_observed_state()),
            kind=kind,
            event=event,
        )
        self._write_state_table(session, OBSERVED_STATE_TABLE_KEY, observed)
        return observed

    def _observed_state_summary(self, session: BaseViewportSession) -> dict[str, Any] | None:
        return compact_browser_observed_state(
            self._state_table(session, OBSERVED_STATE_TABLE_KEY, empty_browser_observed_state())
        )

    def _ingest_observed_state_from_bridge(self, session: BaseViewportSession, state: dict[str, Any]) -> None:
        if _session_bound_to_background_target(session):
            return
        observed = state.get("observed") if isinstance(state, dict) else None
        if isinstance(observed, dict):
            self._write_state_table(session, OBSERVED_STATE_TABLE_KEY, normalize_browser_observed_state(observed))

    async def manage_network(
        self,
        session: BaseViewportSession,
        kind: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        del policy
        normalized_kind = (kind or "list").lower()
        if normalized_kind in {"list", "status", "response_body"}:
            return await session.handle_action("automation_features", {**params, "feature": "network", "kind": "list" if normalized_kind == "status" else normalized_kind})
        routes = list(self._state_table(session, "network_routes", []))
        if normalized_kind == "routes":
            return {"kind": "routes", "routes": routes, "count": len(routes)}
        if normalized_kind == "route":
            pattern = _normalize_text(params.get("pattern") or params.get("url_pattern") or params.get("url"))
            if pattern is None:
                raise ValueError("network route requires pattern/url_pattern/url")
            route_id = _normalize_text(params.get("route_id")) or f"route_{uuid.uuid4().hex[:10]}"
            mode = _normalize_text(params.get("mode") or params.get("action") or ("mock" if params.get("response") else "observe")) or "observe"
            response = params.get("response") if isinstance(params.get("response"), dict) else None
            match_mode = resolve_network_match_mode(pattern, _normalize_text(params.get("match_mode") or params.get("matchMode")))
            route = {
                "route_id": route_id,
                "pattern": pattern,
                "match_mode": match_mode,
                "mode": mode,
                "response": response,
                "created_at": datetime.now(UTC).isoformat(),
            }
            if response:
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
                exec_result = await session.handle_action("execute", {"script": script})
                route["script_applied"] = bool(exec_result.get("success"))
                route["script_error"] = exec_result.get("error")
            routes = [existing for existing in routes if existing.get("route_id") != route_id]
            routes.append(route)
            self._write_state_table(session, "network_routes", routes)
            return {"kind": "route", "route": route, "routes": routes}
        if normalized_kind == "unroute":
            route_id = _normalize_text(params.get("route_id"))
            pattern = _normalize_text(params.get("pattern") or params.get("url_pattern") or params.get("url"))
            removed = [route for route in routes if (route_id and route.get("route_id") == route_id) or (pattern and route.get("pattern") == pattern)]
            kept = [route for route in routes if route not in removed]
            if removed:
                await session.handle_action("execute", {"script": build_fetch_unroute_script(route_id=route_id, pattern=pattern)})
            self._write_state_table(session, "network_routes", kept)
            return {"kind": "unroute", "removed": removed, "routes": kept}
        raise ValueError("network kind must be route, unroute, or list")

    async def manage_storage(
        self,
        session: BaseViewportSession,
        kind: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        del policy
        area = _normalize_text(params.get("area") or params.get("storage") or params.get("type") or "localStorage") or "localStorage"
        normalized_kind = (kind or "get").lower()
        if area in {"cookie", "cookies"}:
            action_params = {"area": area, "kind": normalized_kind, **params}
            result = await session.handle_action("storage", action_params)
            cookie_value = result.get("result") if isinstance(result, dict) else None
            cookies = _parse_document_cookie_header(cookie_value)
            success = result.get("success") is not False if isinstance(result, dict) else True
            return {
                "kind": normalized_kind,
                "area": "cookies",
                "result": result,
                "value": cookie_value,
                "cookies": cookies,
                "success": success,
            }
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
        result = await session.handle_action("execute", {"script": script})
        if not result.get("success"):
            return {"kind": normalized_kind, "area": storage_name, "success": False, "error": result.get("error")}
        return {"kind": normalized_kind, "area": storage_name, "key": key, "value": result.get("result"), "success": True}

    def _recording_path(self, session: BaseViewportSession, recording_type: str, suffix: str) -> Path:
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
        del policy
        recording_type = (kind or params.get("type") or params.get("recording_type") or "trace").lower()
        operation = _normalize_text(params.get("operation") or params.get("command") or params.get("state")) or "start"
        from kait_os_main.services.browser.video_recording import (
            VideoRecordingError,
            manage_session_video_recording,
            recording_artifact_payload,
            session_video_recording_status,
        )

        if recording_type in {"video", "gif"} and operation != "list":
            import base64

            pinned_target = None
            pinned_generation = None
            pinned_controller = None

            async def capture_png() -> bytes:
                nonlocal pinned_target, pinned_generation, pinned_controller
                if pinned_target is None:
                    probe = await session.handle_action("get_state", {})
                    if not probe.get("success"):
                        raise VideoRecordingError(str(probe.get("error") or "Cannot identify video target"))
                    pinned_target = _normalize_text(probe.get("target_id") or probe.get("targetId"))
                    pinned_target = pinned_target or _target_id_from_capture_source(_capture_source_from_result(probe))
                    if not pinned_target:
                        raise VideoRecordingError("Video capture requires a verified exact browser target")
                    pinned_generation = probe.get("target_generation") or probe.get("targetGeneration")
                    pinned_controller = getattr(session, "_controller", None)
                if getattr(session, "_controller", None) is not pinned_controller:
                    raise VideoRecordingError("Video capture controller changed")
                current = _normalize_text(dict(getattr(session, "state", {}) or {}).get("current_target_id"))
                if current and current != pinned_target:
                    raise VideoRecordingError("Video capture target changed")
                capture_params = {"target_id": pinned_target, "format": "png", "full": False}
                if pinned_generation is not None:
                    capture_params["target_generation"] = pinned_generation
                result = await session.handle_action("screenshot", capture_params)
                source = _capture_source_from_result(result)
                if not result.get("success") or not _capture_source_is_model_visible_browser_content(source):
                    raise VideoRecordingError(str(result.get("error") or _capture_source_unverified_message(source)))
                if not _capture_source_matches_pinned_target(source, pinned_target) or getattr(session, "_controller", None) is not pinned_controller:
                    raise VideoRecordingError("Video screenshot source does not match the pinned target")
                current = _normalize_text(dict(getattr(session, "state", {}) or {}).get("current_target_id"))
                if current and current != pinned_target:
                    raise VideoRecordingError("Video capture target changed during screenshot")
                data = result.get("screenshot_b64") or result.get("screenshot")
                if not isinstance(data, str) or not data:
                    raise VideoRecordingError("Video screenshot has no PNG bytes")
                if data.startswith("data:image/png;base64,"):
                    data = data.split(",", 1)[1]
                return base64.b64decode(data, validate=True)

            return await manage_session_video_recording(
                session, operation, params, capture_png=capture_png, kind=recording_type,
                output_path=lambda: self._recording_path(session, recording_type, "gif" if recording_type == "gif" else "webm"),
            )
        recordings = dict(self._state_table(session, "recordings", {}))
        completed_recordings = dict(self._state_table(session, "completed_recordings", {}))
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
            self._write_state_table(session, "recordings", recordings)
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
            self._write_state_table(session, "recordings", recordings)
            self._write_state_table(session, "completed_recordings", completed_recordings)
            return {"kind": recording_type, "operation": "stop", "stopped": True, "recording": record,
                    "success": True, **recording_artifact_payload(record)}
        raise ValueError("record operation must be start, stop, status, or list")

    async def append_recording_event(self, session: BaseViewportSession, event: str, payload: dict[str, Any]) -> None:
        recordings = dict(self._state_table(session, "recordings", {}))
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
        self._write_state_table(session, "recordings", recordings)

    async def execute_native_command(
        self,
        session: BaseViewportSession,
        command: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        del session, params, policy
        raise NotImplementedError(
            f"Electron-attached runtime does not expose the Browser-Use native command surface: {command}"
        )

    async def _resolve_target(
        self,
        session: BaseViewportSession,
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
            # A file input behind a label is hidden by design; upload alone may reach it.
            target_payload = {**target_payload, "upload_target": True}
        hit_test = require_click or require_pointer
        script = build_resolve_browser_target_script(target=target_payload, focus=focus)
        frame_path = browser_frame_path_for_request(request)
        frame_evaluation: BrowserFrameEvaluation | None = None
        if frame_path:
            result, frame_evaluation = await self._frame_execute(session, frame_path, script, hit_test_point=hit_test)
        else:
            result = await session.handle_action("execute", {"script": script})
        if not result.get("success"):
            raise BrowserTargetResolutionError(
                str(result.get("error") or "Failed to resolve browser target"),
                payload=result,
            )
        payload = result.get("result")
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
            payload = {**payload, "frame": {**result["frame"], "point": {"x": local.get("x"), "y": local.get("y")}}}
        action_probe = await self._read_action_probe(session)
        projected_payload = project_target_payload_to_input_space(payload, action_probe) or payload
        geometry_error = (
            None if upload_target_waives_geometry(projected_payload)
            else resolved_target_geometry_error(projected_payload)
        )
        if geometry_error is not None:
            raise BrowserTargetResolutionError(geometry_error, payload=projected_payload)
        return projected_payload

    @staticmethod
    def _is_boolean_target(target: dict[str, Any]) -> bool:
        return str(target.get("role") or "").lower() in {"checkbox", "radio", "switch"}

    @staticmethod
    def _target_checked_state(target: dict[str, Any]) -> bool | None:
        checked = target.get("checked")
        if isinstance(checked, bool):
            return checked
        value = str(target.get("value") or "").strip().lower()
        if value == "checked":
            return True
        if value == "unchecked":
            return False
        return None

    @staticmethod
    def _target_actual_value(target: dict[str, Any]) -> Any:
        if ChromiumAttachedBrowserRuntimeAdapter._is_boolean_target(target):
            return ChromiumAttachedBrowserRuntimeAdapter._target_checked_state(target)
        raw_value = target.get("raw_value")
        if raw_value is not None:
            return str(raw_value)
        value = target.get("value")
        return "" if value is None else str(value)

    @staticmethod
    def _expected_form_value(field_type: str, value: Any) -> Any:
        normalized_type = str(field_type or "text").strip().lower()
        if normalized_type in {"checkbox", "radio", "switch"}:
            if isinstance(value, bool):
                return value
            return str(value).strip().lower() in {"1", "true", "checked", "on", "yes"}
        return "" if value is None else str(value)

    async def _verify_target_value(
        self,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        *,
        expected: Any,
    ) -> dict[str, Any]:
        try:
            target = await self._resolve_target(session, request, focus=False)
        except RuntimeError as exc:
            return {
                "verified": False,
                "expected": expected,
                "actual": None,
                "error_code": "browser_action_verification_failed",
                "error": str(exc),
            }
        actual = self._target_actual_value(target)
        verified = actual == expected
        return {
            "verified": verified,
            "expected": expected,
            "actual": actual,
            "role": target.get("role"),
            "name": target.get("name"),
            "value": target.get("value"),
            "checked": target.get("checked"),
            "error_code": None if verified else "browser_action_verification_failed",
        }

    async def _verify_boolean_click(
        self,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        *,
        before_target: dict[str, Any],
    ) -> dict[str, Any]:
        before_checked = self._target_checked_state(before_target)
        try:
            after_target = await self._resolve_target(session, request, focus=False)
        except RuntimeError as exc:
            return {
                "verified": False,
                "expected": (not before_checked) if before_checked is not None else "state_delta",
                "actual": None,
                "before": before_checked,
                "error_code": "browser_action_verification_failed",
                "error": str(exc),
            }
        after_checked = self._target_checked_state(after_target)
        allow_noop = bool(request.params.get("allow_noop") or request.params.get("allowNoop"))
        expected = (not before_checked) if before_checked is not None else "state_delta"
        verified = after_checked is not None and (
            after_checked != before_checked or (allow_noop and after_checked == before_checked)
        )
        return {
            "verified": verified,
            "expected": expected,
            "actual": after_checked,
            "before": before_checked,
            "role": after_target.get("role"),
            "name": after_target.get("name"),
            "allow_noop": allow_noop,
            "error_code": None if verified else "browser_action_verification_failed",
        }

    @staticmethod
    def _dispatch_verification_target_matched(verification: dict[str, Any]) -> bool:
        if verification.get("targetMatched") is True or verification.get("target_matched") is True:
            return True
        if verification.get("clickTargetMatched") is True or verification.get("click_target_matched") is True:
            return True
        if verification.get("fallbackTargetMatched") is True or verification.get("fallback_target_matched") is True:
            return True
        for key in ("events", "fallbackEvents"):
            events = verification.get(key)
            if isinstance(events, list) and any(isinstance(event, dict) and event.get("targetMatched") is True for event in events):
                return True
        return False

    @staticmethod
    def _dispatch_verification_navigation_observed(verification: dict[str, Any]) -> bool:
        """A click that started a main-frame navigation replaced the document holding the probe.

        The probe is gone, so target match cannot be proven across the swap; the navigation
        itself proves the input reached the page and changed it. Treating this as "nothing
        happened" made the model retry a click the page had already acted on.
        """
        return verification.get("navigationObserved") is True or verification.get("navigation_observed") is True

    @staticmethod
    def _has_mouse_dispatch_evidence(result: dict[str, Any], *, require_target_match: bool = False) -> bool:
        verification = result.get("dispatch_verification") or result.get("dispatchVerification")
        if require_target_match:
            if not isinstance(verification, dict):
                return False
            if ChromiumAttachedBrowserRuntimeAdapter._dispatch_verification_navigation_observed(verification):
                return True
            return verification.get("verified") is True and ChromiumAttachedBrowserRuntimeAdapter._dispatch_verification_target_matched(verification)
        if isinstance(verification, dict) and verification.get("verified") is True:
            return True
        dispatch_method = str(result.get("dispatch_method") or result.get("dispatchMethod") or "").strip().lower()
        return dispatch_method in {"native", "dom_fallback"}

    @staticmethod
    def _requires_visible_dispatch_effect(request: BrowserActionRequest) -> bool:
        if request.kind in {
            BrowserActionKind.MOUSE_MOVE,
            BrowserActionKind.MOUSE_DOWN,
            BrowserActionKind.MOUSE_UP,
            BrowserActionKind.MOUSE_WHEEL,
            BrowserActionKind.DRAG_AND_DROP,
            BrowserActionKind.SCROLL,
        }:
            return True
        if request.kind in {BrowserActionKind.CLICK, BrowserActionKind.DOUBLE_CLICK}:
            return request.target is not None or request.ref_hint is not None
        return False

    @staticmethod
    def _observed_dialog_count(observed: Any) -> int:
        if not isinstance(observed, dict):
            return 0
        dialogs = observed.get("dialogs")
        if not isinstance(dialogs, dict):
            return 0
        return (1 if dialogs.get("pending") else 0) + len(dialogs.get("recent") or [])

    @staticmethod
    def _fail_after_dispatch(result: dict[str, object], *, error_code: str, error: str) -> None:
        """Turn a dispatched-but-unobserved visible action into an honest failure.

        Desktop already put the input on the page: only the effect is missing. A
        result that says nothing about side effects reads as "nothing happened",
        and the model retries a click the page has already seen.
        """
        result["success"] = False
        result["error_code"] = result.get("error_code") or error_code
        result["error"] = result.get("error") or error
        if result.get("side_effect_started") is None and result.get("sideEffectStarted") is None:
            result["side_effect_started"] = True
        if not isinstance(result.get("recovery"), dict):
            result["recovery"] = {
                "safe_retry": False,
                "hint": "The input reached the page; observe the exact target before acting again.",
            }

    @staticmethod
    def _apply_visible_dispatch_verification(
        *,
        request: BrowserActionRequest,
        result: dict[str, Any],
        post_action_changed: bool,
        observed_dialog_delta: bool = False,
    ) -> None:
        if not ChromiumAttachedBrowserRuntimeAdapter._requires_visible_dispatch_effect(request):
            return

        if request.kind in {BrowserActionKind.SCROLL, BrowserActionKind.MOUSE_WHEEL}:

            dispatch_method = str(result.get("dispatch_method") or result.get("dispatchMethod") or "").strip().lower()
            if dispatch_method == "dom_semantic_scroll":
                effect_status = str(result.get("effect_status") or "").strip().lower()
                if result.get("effect_observed") is True or effect_status == "observed":
                    return
                result["effect_observed"] = False
                result["effect_status"] = effect_status or "not_observed"
                ChromiumAttachedBrowserRuntimeAdapter._fail_after_dispatch(
                    result, error_code="browser_action_verification_failed",
                    error="Chromium-attached semantic scroll produced no observable target movement")
                return
            scroll_evidence = result.get("post_action_scroll")
            if not isinstance(scroll_evidence, dict):
                result["effect_status"] = "unknown"
                ChromiumAttachedBrowserRuntimeAdapter._fail_after_dispatch(
                    result, error_code="browser_action_verification_failed",
                    error="Chromium-attached scroll effect could not be observed")
                return
            delta = scroll_evidence.get("delta") if isinstance(scroll_evidence.get("delta"), dict) else {}
            moved = bool(int(delta.get("x") or 0) or int(delta.get("y") or 0))
            if moved:
                result["effect_observed"] = True
                result["effect_status"] = "observed"
                return
            if scroll_evidence.get("no_change_at_boundary") is True:
                result["effect_observed"] = False
                result["effect_status"] = "no_change_at_boundary"
                return
            result["effect_observed"] = False
            result["effect_status"] = "not_observed"
            ChromiumAttachedBrowserRuntimeAdapter._fail_after_dispatch(
                result, error_code="browser_action_verification_failed",
                error="Chromium-attached scroll dispatch produced no observable scroll movement")
            return
        target_verification = result.get("verification")
        if isinstance(target_verification, dict) and target_verification.get("verified") is True:
            return
        dispatch_method = str(result.get("dispatch_method") or result.get("dispatchMethod") or "").strip().lower()
        if dispatch_method in {"dom_semantic", "dom_semantic_scroll"}:
            effect_status = str(result.get("effect_status") or "").strip().lower()
            if result.get("effect_observed") is True or effect_status in {"observed", "navigation_started"} or observed_dialog_delta:
                if observed_dialog_delta:
                    result["dialog_effect_observed"] = True
                return
            ChromiumAttachedBrowserRuntimeAdapter._fail_after_dispatch(
                result, error_code="browser_action_verification_failed",
                error="Chromium-attached DOM semantic dispatch produced no observable target/effect change")
            return
        require_target_match = request.kind in {BrowserActionKind.CLICK, BrowserActionKind.DOUBLE_CLICK} and (request.target is not None or request.ref_hint is not None)
        has_dispatch_evidence = ChromiumAttachedBrowserRuntimeAdapter._has_mouse_dispatch_evidence(
            result,
            require_target_match=require_target_match,
        )
        # Targeted visible clicks must prove that the observed event reached the
        # resolved target (or its descendant).  A generic post-action state delta
        # can come from focus/body changes and must not mask coordinate-space
        # bugs where Electron clicks the page shell instead of the requested DOM
        # element.
        if has_dispatch_evidence or observed_dialog_delta or (post_action_changed and not require_target_match):
            if observed_dialog_delta:
                result["dialog_effect_observed"] = True
            return
        ChromiumAttachedBrowserRuntimeAdapter._fail_after_dispatch(
            result, error_code="browser_action_verification_failed",
            error="Chromium-attached mouse dispatch produced no observable target/event effect")

    @staticmethod
    def _unsupported_action(request: BrowserActionRequest, *, supported_on: str | None = None) -> dict[str, Any]:
        hint = f"{request.kind.value} is not supported by the chromium_attached runtime"
        if supported_on:
            if supported_on == "browser_use":
                hint += ". Open a detached Browser-Use session with browser.open(runtime='isolated'), then retry this action with that returned session_id."
            else:
                hint += f". Use {supported_on} for this action."
        unsupported_action_kinds = list(CHROMIUM_ATTACHED_UNSUPPORTED_ACTION_KINDS)
        return {
            "success": False,
            "error": hint,
            "error_code": "browser_runtime_action_unsupported",
            "runtime": "chromium_attached",
            "supported_on": supported_on,
            "runtime_capability_hint": {
                "unsupported_action_kinds": unsupported_action_kinds,
                "hint": "Visible Chromium-attached sessions are the default shared viewport path. For tab management and other advanced controls, open a detached Browser-Use session with browser.open(runtime='isolated'), then retry using that returned session_id. Resize is supported here as the backend viewport_profile contract.",
                "advanced_retry": {
                    "action": "open",
                    "runtime": "isolated",
                    "then": "retry the original action with the returned session_id",
                },
                "runtime_fingerprint": browser_runtime_fingerprint(),
            },
            "recovery": {
                "safe_retry": True,
                "reason": "unsupported_runtime_action",
                "runtime_mode": "chromium_attached",
                "unsupported_action_kinds": unsupported_action_kinds,
                "next_actions": [
                    {
                        "action": "open",
                        "runtime": "isolated",
                        "required": ["url"],
                        "hint": "Create a detached Browser-Use session for this advanced action.",
                    },
                    {
                        "action": "retry_original_action",
                        "required": ["session_id"],
                        "source": "open.session_id",
                    },
                ],
            },
        }

    @staticmethod
    def _pointer_modifier_params(request: BrowserActionRequest) -> dict[str, Any]:
        """Held Alt/Control/Meta/Shift travel with trusted pointer input (Control+click, Shift+drag)."""
        return {"modifiers": list(request.modifiers)} if request.modifiers else {}

    async def _execute_hover_action(self, session: BaseViewportSession, request: BrowserActionRequest) -> dict[str, Any]:
        x, y, target = await self._resolve_action_xy(session, request)
        params: dict[str, Any] = dict(request.params)
        # intent=hover: a synthetic DOM mousemove cannot create :hover or mouseenter, so Desktop
        # reports an undelivered move instead of substituting one.
        params.update({"x": x, "y": y, "button": "left", "intent": "hover", **self._pointer_modifier_params(request)})
        if target is not None:
            params["target"] = target
            params["coordinate_space"] = "dom_client"
            params.update(self._frame_input_params(target))
        result = await session.handle_action("mousemove", params)
        if result.get("success"):
            self._store_mouse_position(session, x, y)
            result["hovered_coordinate"] = {"x": x, "y": y}
            if target is not None:
                result["resolved_target"] = build_resolved_target(
                    target,
                    source="snapshot_ref" if request.ref_hint is not None else "semantic",
                ).to_dict()
        return result

    async def _execute_boolean_target_action(self, session: BaseViewportSession, request: BrowserActionRequest, *, desired_checked: bool) -> dict[str, Any]:
        target = await self._resolve_target(session, request, focus=True)
        before_checked = self._target_checked_state(target)
        if before_checked is desired_checked:
            return {
                "success": True,
                "resolved_target": build_resolved_target(target, source="snapshot_ref" if request.ref_hint is not None else "semantic").to_dict(),
                "verification": {
                    "verified": True,
                    "expected": desired_checked,
                    "actual": before_checked,
                    "before": before_checked,
                    "allow_noop": True,
                },
            }
        click_request = BrowserActionRequest(
            kind=BrowserActionKind.CLICK,
            ref=request.ref,
            target=request.target,
            ref_hint=request.ref_hint,
            button=request.button,
            params={**dict(request.params), "allow_noop": True},
        )
        result = await self._execute_target_action(session, click_request)
        verification = result.get("verification") if isinstance(result.get("verification"), dict) else {}
        actual = verification.get("actual")
        verified = bool(result.get("success")) and actual is desired_checked
        result["success"] = verified
        result["desired_checked"] = desired_checked
        if not verified:
            result["error"] = result.get("error") or "Boolean target state verification failed"
            result["error_code"] = result.get("error_code") or "browser_action_verification_failed"
        return result

    async def _clear_active_editable_value(self, session: BaseViewportSession) -> dict[str, Any]:
        script = """
(() => {
  const el = document.activeElement;
  if (!(el instanceof Element)) return { ok: false, error: 'No focused element to clear' };
  if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement) {
    el.value = '';
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return { ok: true, value: el.value };
  }
  if (el.isContentEditable) {
    el.textContent = '';
    el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'deleteContentBackward', data: null }));
    return { ok: true, value: el.innerText || el.textContent || '' };
  }
  return { ok: false, error: 'Focused element is not editable' };
})();
""".strip()
        result = await session.handle_action("execute", {"script": script})
        if not result.get("success"):
            return {"success": False, "error": result.get("error") or "Failed to clear focused field"}
        payload = result.get("result") if isinstance(result.get("result"), dict) else {}
        return {
            "success": bool(payload.get("ok")),
            "value": payload.get("value"),
            "error": payload.get("error"),
        }

    async def _execute_dom_semantic_target_action(
        self,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        *,
        action_name: str,
        resolved_target: Any,
    ) -> dict[str, Any]:
        if action_name in {"click", "double_click"} and request.button not in (None, "left"):
            return {
                "success": False,
                "error": "Non-left clicks require fresh usable coordinates; DOM fallback supports only left clicks.",
                "error_code": "browser_dom_pointer_button_unsupported",
                "dispatch_method": "dom_semantic",
                "side_effect_started": False,
            }
        target_payload = self._semantic_target_payload(request)
        result = await self._run_target_script(
            session,
            request,
            build_dispatch_browser_target_script(target=target_payload, action=action_name),
        )
        if not result.get("success"):
            return {
                "success": False,
                "error": result.get("error") or "DOM semantic dispatch failed",
                "error_code": "browser_dom_semantic_dispatch_failed",
                "dispatch_method": "dom_semantic",
                "side_effect_started": False,
                "resolved_target": resolved_target.to_dict(),
                "runtime_fingerprint": browser_runtime_fingerprint(),
            }
        payload = result.get("result") if isinstance(result.get("result"), dict) else {}
        success = bool(payload.get("ok"))
        response: dict[str, Any] = {
            "success": success,
            "dispatch_method": "dom_semantic",
            "effect_observed": bool(payload.get("effect_observed")),
            "effect_status": payload.get("effect_status") or ("observed" if payload.get("effect_observed") else "unobserved"),
            "side_effect_started": bool(payload.get("side_effect_started")),
            "dom_dispatch": {
                key: payload.get(key)
                for key in (
                    "action",
                    "event_count",
                    "matched_event_count",
                    "target_matched",
                    "observed_event_types",
                    "match_count",
                    "active_before",
                    "active_after",
                )
                if key in payload
            },
            "resolved_target": resolved_target.to_dict(),
            "runtime_fingerprint": browser_runtime_fingerprint(),
        }
        target_after = payload.get("target")
        if isinstance(target_after, dict):
            response["dom_target"] = target_after
        if payload.get("error"):
            response["error"] = str(payload.get("error"))
        if not success:
            response["error_code"] = str(payload.get("error_code") or "browser_dom_semantic_dispatch_failed")
            if payload.get("side_effect_started") is False:
                response["side_effect_started"] = False
        return response

    async def _typing_focus(self, session: BaseViewportSession, request: BrowserActionRequest) -> dict[str, Any] | None:
        """What holds keyboard focus in the document owning the request (top page or target frame)."""
        probe = await self._run_target_script(session, request, TYPING_FOCUS_SCRIPT)
        focus = probe.get("result") if isinstance(probe, dict) and probe.get("success") else None
        return focus if isinstance(focus, dict) else None

    async def _execute_focus_routed_type(self, session: BaseViewportSession, request: BrowserActionRequest) -> dict[str, Any]:
        """Untargeted type goes where keyboard focus is; services/browser/typing_route.py owns the route."""
        if not request.text:
            return await session.handle_action("type", {"text": request.text})
        focus = await self._typing_focus(session, request)
        route = typing_route_for_focus(focus)
        result = await session.handle_action("type", {"text": request.text, "route": route})
        return {**result, "typing_route": route, "typing_focus": typing_focus_summary(focus)}

    async def _aim_click_at_target(
        self, session: BaseViewportSession, request: BrowserActionRequest, target: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
        """Pointer at the click point with the target still under it (services/browser/pointer_aim.py).

        Desktop moves the pointer as part of the click; this move comes first so a layout
        change it causes is seen before the press. Frame targets keep their resolve-time hit test.
        """

        def aim_of(current: dict[str, Any]) -> tuple[str, int, int] | None:
            token = str(current.get("element_token") or "").strip()
            if not token or current.get("frame"):
                return None
            return token, int(current.get("x") or 0), int(current.get("y") or 0)

        async def move(x: int, y: int) -> bool:
            # intent=hover: a synthetic DOM move would neither change :hover nor show the shift.
            moved = await session.handle_action("mousemove", {
                "x": x, "y": y, "button": "left", "coordinate_space": "dom_client", "intent": "hover",
                **self._pointer_modifier_params(request),
            })
            if not isinstance(moved, dict) or not moved.get("success"):
                return False
            self._store_mouse_position(session, x, y)
            return True

        async def hit(token: str, x: int, y: int) -> Any:
            probe = await session.handle_action("execute", {"script": build_browser_point_hit_script(element_token=token, x=x, y=y)})
            return probe.get("result") if isinstance(probe, dict) and probe.get("success") else None

        return await aim_pointer_at_target(
            target, aim_of=aim_of, move=move, hit=hit, resolve=lambda: self._resolve_target(session, request, focus=True),
        )

    async def _execute_upload_action(self, session: BaseViewportSession, request: BrowserActionRequest) -> dict[str, object]:
        """Three routes to Desktop (contract C1): fill an input, catch a chooser, or drop."""
        files = [str(source) for source in request.sources]
        if not files:
            return {"success": False, "error_code": "browser_invalid_request", "side_effect_started": False,
                    "error": "Upload requires at least one source"}
        if request.target is None and request.ref_hint is None:
            if request.x is None or request.y is None:
                return {"success": False, "error_code": "browser_invalid_request", "side_effect_started": False,
                        "error": "Upload without a target requires both x and y to drop the files at"}
            params = chromium_attached_upload.build_drop_upload_params(
                files=files, x=int(request.x), y=int(request.y), timeout_ms=request.timeout_ms,
                pointer_params=request.params,
            )
            return chromium_attached_upload.project_upload_result(
                await session.handle_action("upload", params), via=chromium_attached_upload.UPLOAD_VIA_DROP,
            )
        chooser_token = self._upload_element_token(request)
        try:
            target = await self._resolve_target(session, request, focus=False)
        except BrowserSnapshotRefStaleError:
            if chooser_token is None:
                raise
            # Desktop may still hold this chooser; it knows which session owns it.
            filled = await self._fill_desktop_chooser_token(session, files, chooser_token)
            if filled is None:
                raise
            return filled
        source = "snapshot_ref" if request.ref_hint is not None else "semantic"
        resolved_target = build_resolved_target(target, source=source).to_dict()
        if not target.get("element_token"):
            return {"success": False, "error_code": "browser_upload_target_unverified", "side_effect_started": False,
                    "resolved_target": resolved_target,
                    "error": "Upload requires an exact live file input token and sources"}
        control = target.get("upload_control")
        if isinstance(control, dict) and control.get("directory") is True:
            return {"success": False, "error_code": "browser_upload_target_invalid", "side_effect_started": False,
                    "reason": "directory", "resolved_target": resolved_target,
                    "error": "This file input accepts a directory (webkitdirectory); KAIT uploads files, not folders"}
        if isinstance(control, dict) or self._target_is_file_input(target):
            params = chromium_attached_upload.build_input_upload_params(
                files=files, target=target, control=control if isinstance(control, dict) else None,
                frame_params=self._frame_input_params(target),
            )
            result = chromium_attached_upload.project_upload_result(
                await session.handle_action("upload", params), via=chromium_attached_upload.UPLOAD_VIA_INPUT,
            )
            result["resolved_target"] = resolved_target
            return result
        refusal = target.get("upload_click_refusal")
        if isinstance(refusal, str) and refusal:
            return {"success": False, "error_code": "browser_upload_target_invalid", "side_effect_started": False,
                    "reason": refusal, "resolved_target": resolved_target,
                    "error": ("This element submits the form or navigates; clicking it to open a file chooser would do "
                              "that instead. Target the file input, its label, or the button that opens the chooser.")}
        click_request = replace(request, kind=BrowserActionKind.CLICK, sources=(), values=(), text=None)
        aimed, aim_note, aim_failure = await self._aim_click_at_target(session, click_request, target)
        if aim_failure is not None:
            return {"success": False, **aim_failure, "resolved_target": resolved_target}
        params = chromium_attached_upload.build_file_chooser_upload_params(
            files=files, target=aimed, x=int(aimed.get("x") or 0), y=int(aimed.get("y") or 0),
            frame_params=self._frame_input_params(aimed), timeout_ms=request.timeout_ms,
        )
        result = chromium_attached_upload.project_upload_result(
            await session.handle_action("upload", params), via=chromium_attached_upload.UPLOAD_VIA_FILE_CHOOSER,
        )
        result["resolved_target"] = build_resolved_target(aimed, source=source).to_dict()
        if aim_note:
            result.update(aim_note)
        return result

    @staticmethod
    def _upload_element_token(request: BrowserActionRequest) -> str | None:
        """The exact element token an upload names, if it named one."""
        target = request.target
        token = getattr(target, "element_token", None) if target is not None else None
        text = str(token or "").strip()
        return text or None

    async def _fill_desktop_chooser_token(
        self,
        session: BaseViewportSession,
        files: list[str],
        element_token: str,
    ) -> dict[str, object] | None:
        """Ask Desktop to fill a token the top document could not see; None when it cannot.

        Returning None keeps the original ``browser_snapshot_ref_stale`` answer for a
        token that really is stale, which is the message the model can act on.
        """
        params = chromium_attached_upload.build_input_upload_params(
            files=files, target={"element_token": element_token}, control=None, frame_params={},
        )
        result = chromium_attached_upload.project_upload_result(
            await session.handle_action("upload", params), via=chromium_attached_upload.UPLOAD_VIA_INPUT,
        )
        if not result.get("success"):
            # Not an error here: the caller re-raises the stale-ref answer, which
            # names the recovery (snapshot again) better than this one would.
            return None
        result["resolved_target"] = {"element_token": element_token, "source": "intercepted_file_chooser"}
        result["chooser_token_filled_in_its_own_frame"] = True
        return result

    @staticmethod
    def _target_is_file_input(target: dict[str, object]) -> bool:
        """Older snapshot payloads carry no upload_control; a file input is still one."""
        tag = str(target.get("tag") or target.get("tag_name") or "").strip().lower()
        return tag == "input" and str(target.get("input_type") or "").strip().lower() == "file"

    async def _execute_target_action(self, session: BaseViewportSession, request: BrowserActionRequest) -> dict[str, Any]:
        # scrollIntoView only scrolls; it must not move keyboard focus.
        target = await self._resolve_target(session, request, focus=request.kind is not BrowserActionKind.SCROLL_INTO_VIEW)
        display_snapshot = build_display_snapshot(await self._read_action_probe(session))
        resolved_target = build_resolved_target(
            target,
            source="snapshot_ref" if request.ref_hint is not None else "semantic",
            display_snapshot=display_snapshot,
        )
        x = int(target.get("x"))
        y = int(target.get("y"))
        coordinate_suspect = target_coordinates_are_suspect(target, display_snapshot)
        if coordinate_suspect and request.modifiers and request.kind in {BrowserActionKind.CLICK, BrowserActionKind.DOUBLE_CLICK}:
            return {"success": False, "error_code": "browser_target_coordinates_unverified", "side_effect_started": False,
                    "error": "Modifier clicks require verified target coordinates; refresh the snapshot before retrying"}
        if request.kind is BrowserActionKind.CLICK:
            if coordinate_suspect and request.params.get("click_count", 1) > 1:
                return {"success": False, "error_code": "browser_target_coordinates_unverified", "error": "Native multi-click requires verified target coordinates; refresh the snapshot before retrying"}
            if coordinate_suspect:
                result = await self._execute_dom_semantic_target_action(
                    session,
                    request,
                    action_name="click",
                    resolved_target=resolved_target,
                )
                result["coordinate_fallback_skipped"] = bool(result.get("side_effect_started"))
                result["fallback_reason"] = "suspect_target_coordinates"
                return result
            target, aim_note, aim_failure = await self._aim_click_at_target(session, request, target)
            if aim_failure is not None:
                return {"success": False, **aim_failure, "resolved_target": resolved_target.to_dict()}
            if aim_note:
                x, y = int(target.get("x")), int(target.get("y"))
                resolved_target = build_resolved_target(
                    target, source="snapshot_ref" if request.ref_hint is not None else "semantic", display_snapshot=display_snapshot,
                )
            result = await session.handle_action(
                "click",
                {
                    "x": x,
                    "y": y,
                    "button": request.button or "left",
                    "target": target,
                    "coordinate_space": "dom_client",
                    **({"click_count": request.params["click_count"]} if "click_count" in request.params else {}),
                    **self._pointer_modifier_params(request),
                    **self._frame_input_params(target),
                },
            )
            if result.get("success"):
                # Desktop leaves the label off a failure on purpose: a dispatch_method
                # is read as evidence that input reached the page.
                result["dispatch_method"] = result.get("dispatch_method") or "coordinate"
            result["resolved_target"] = resolved_target.to_dict()
            chromium_attached_upload.apply_file_chooser_annotations(result)
            if aim_note:
                result.update(aim_note)
            if result.get("success") and self._is_boolean_target(target):
                verification = await self._verify_boolean_click(session, request, before_target=target)
                result["verification"] = verification
                if not verification.get("verified"):
                    result["success"] = False
                    result["error_code"] = "browser_action_verification_failed"
                    result["error"] = "Boolean target click did not change checked state"
            return result
        if request.kind is BrowserActionKind.DOUBLE_CLICK:
            if coordinate_suspect:
                result = await self._execute_dom_semantic_target_action(
                    session,
                    request,
                    action_name="double_click",
                    resolved_target=resolved_target,
                )
                result["coordinate_fallback_skipped"] = bool(result.get("side_effect_started"))
                result["fallback_reason"] = "suspect_target_coordinates"
                return result
            target, aim_note, aim_failure = await self._aim_click_at_target(session, request, target)
            if aim_failure is not None:
                return {"success": False, **aim_failure, "resolved_target": resolved_target.to_dict()}
            if aim_note:
                x, y = int(target.get("x")), int(target.get("y"))
                resolved_target = build_resolved_target(
                    target, source="snapshot_ref" if request.ref_hint is not None else "semantic", display_snapshot=display_snapshot,
                )
            result = await session.handle_action(
                "double_click",
                {"x": x, "y": y, "button": request.button or "left", "target": target, "coordinate_space": "dom_client", **self._pointer_modifier_params(request), **self._frame_input_params(target)},
            )
            if result.get("success"):
                # Desktop leaves the label off a failure on purpose: a dispatch_method
                # is read as evidence that input reached the page.
                result["dispatch_method"] = result.get("dispatch_method") or "coordinate"
            result["resolved_target"] = resolved_target.to_dict()
            chromium_attached_upload.apply_file_chooser_annotations(result)
            if aim_note:
                result.update(aim_note)
            return result
        if request.kind is BrowserActionKind.TYPE:
            focus = await self._typing_focus(session, request)
            route = typing_route_for_focus(focus)
            if target.get("active_matched") is False and (target.get("is_text_editable") or route == TYPING_ROUTE_INSERT_TEXT):
                # The target did not take focus: its text would go to whatever still holds it.
                return {
                    "success": False,
                    "error": "Target did not take keyboard focus; the text would go elsewhere. Click the target first or type without a target.",
                    "error_code": "browser_target_not_actionable",
                    "reason": "target_not_focusable",
                    "side_effect_started": False,
                    "typing_focus": typing_focus_summary(focus),
                    "resolved_target": resolved_target.to_dict(),
                }
            result = await session.handle_action("type", {"text": request.text, "route": route, **self._frame_input_params(target)})
            result["typing_route"] = route
            result["typing_focus"] = typing_focus_summary(focus)
            result["resolved_target"] = resolved_target.to_dict()
            chromium_attached_upload.apply_file_chooser_annotations(result)
            return result
        if request.kind in {BrowserActionKind.KEY, BrowserActionKind.PRESS}:
            result = await session.handle_action(
                "key",
                {"key": request.key, "modifiers": list(request.modifiers), **self._frame_input_params(target)},
            )
            result["resolved_target"] = resolved_target.to_dict()
            chromium_attached_upload.apply_file_chooser_annotations(result)
            return result
        if request.kind is BrowserActionKind.SCROLL:
            script = build_scroll_browser_target_script(
                target=self._semantic_target_payload(request),
                delta_x=request.delta_x or 0,
                delta_y=request.delta_y or 0,
            )
            dom_result = await self._run_target_script(session, request, script)
            payload = dom_result.get("result") if dom_result.get("success") and isinstance(dom_result.get("result"), dict) else {}
            success = bool(payload.get("ok"))
            result = {
                "success": success,
                "dispatch_method": payload.get("dispatch_method") or "dom_semantic_scroll",
                "effect_observed": bool(payload.get("effect_observed")),
                "effect_status": payload.get("effect_status"),
                "scroll_target": payload.get("scroll_target"),
                "target": payload.get("target"),
                "before": payload.get("before"),
                "match_count": payload.get("match_count"),
                "delta_x": payload.get("delta_x", request.delta_x or 0),
                "delta_y": payload.get("delta_y", request.delta_y or 0),
                "resolved_target": resolved_target.to_dict(),
            }
            if not success:
                result["error"] = str(payload.get("error") or dom_result.get("error") or "Semantic scroll target did not move")
                result["error_code"] = "browser_action_verification_failed"
            return result
        if request.kind is BrowserActionKind.SCROLL_INTO_VIEW:
            return {
                "success": True,
                "x": x,
                "y": y,
                "role": target.get("role"),
                "name": target.get("name"),
                "element_rect": element_rect_from_payload(target),
                "resolved_target": resolved_target.to_dict(),
            }
        if request.kind is BrowserActionKind.SELECT:
            from kait_os_main.services.browser.form_controls import build_select_script
            script = build_select_script(target.get("element_token"), request.values)
            result = await self._run_target_script(session, request, script)
            if not result.get("success"):
                return result
            payload = result.get("result") if isinstance(result.get("result"), dict) else {}
            verification = payload.get("verification") or {"verified": False}
            success = payload.get("ok") is True and bool(verification.get("verified"))
            response = {
                "success": success,
                "value": payload.get("value"),
                "values": payload.get("values"),
                "verification": verification,
                "resolved_target": resolved_target.to_dict(),
                **{key: payload[key] for key in ("missing", "available_options", "total_options") if key in payload},
            }
            if payload.get("error") or not success:
                response["error"] = payload.get("error") or "Select value verification failed"
            if not success:
                response["error_code"] = payload.get("error_code") or "browser_action_verification_failed"
            return response
        raise RuntimeError(f"Semantic target action not yet supported for kind={request.kind.value}")

    async def _read_bridge_target_id(self, session: BaseViewportSession) -> str | None:
        state = await session.handle_action("get_state", {})
        if not state.get("success"):
            return None
        return _normalize_text(state.get("target_id") or state.get("targetId"))

    @staticmethod
    def _target_changed_result(expected_target_id: str, actual_target_id: str) -> dict[str, Any]:
        return {
            "success": False,
            "error_code": "browser_target_changed",
            "error": "Visible browser target changed during compound action.",
            "before_target_id": expected_target_id,
            "after_target_id": actual_target_id,
            "recovery": {"safe_retry": True, "refresh_snapshot_before_retry": True, "retry_once": True},
        }

    async def _assert_bridge_action_target(
        self,
        session: BaseViewportSession,
        expected_target_id: str | None,
    ) -> dict[str, Any] | None:
        actual_target_id = await self._read_bridge_target_id(session)
        if expected_target_id is None or actual_target_id is None or actual_target_id == expected_target_id:
            return None
        return self._target_changed_result(expected_target_id, actual_target_id)

    async def _assert_compound_action_target(
        self,
        session: BaseViewportSession,
        expected_target_id: str | None,
    ) -> dict[str, Any] | None:
        if expected_target_id is None:
            return None
        probe = await self._read_action_probe(session)
        actual_target_id = _normalize_text((probe or {}).get("target_id"))
        if actual_target_id is None or actual_target_id == expected_target_id:
            return None
        return self._target_changed_result(expected_target_id, actual_target_id)


    async def _set_target_value_dom_direct(
        self,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        *,
        value: str,
    ) -> dict[str, Any]:
        target_payload = self._semantic_target_payload(request)
        script = build_dispatch_browser_target_script(
            target=target_payload,
            action="fill",
            action_payload={"value": value},
        )
        try:
            result = await self._run_target_script(session, request, script)
        except Exception as exc:
            # Transport loss can happen after the setter; never resend it here.
            return {"success": False, "error": str(exc), "error_code": "browser_fill_unverified",
                    **fill_observation_receipt(value, None, observed=False, dispatched=None)}
        payload = result.get("result") if result.get("success") and isinstance(result.get("result"), dict) else {}
        native_edit = payload.get("native_edit_required") is True
        if native_edit:
            try:
                # The script selected exactly this editing host without replacing its nodes.
                # Native input owns beforeinput/input (including Slate's preventDefault).
                frame = {"frame": result["frame"]} if result.get("frame") else {}
                dispatched = await session.handle_action(
                    "type" if value else "key",
                    ({"text": value, "route": "insert_text"} if value else {"key": "Backspace"}) | frame,
                )
                if dispatched.get("success") is False:
                    return {**dispatched, **fill_observation_receipt(value, None, observed=False, dispatched=None)}
                target_after = await self._resolve_target(session, request, focus=False)
                token = payload["element_token"]
                if target_after.get("element_token") != token:
                    raise RuntimeError("Editing host changed after input")
                observation = await self._run_target_script(
                    session, request, build_editable_observation_script(token),
                )
                views = observation.get("result") if observation.get("success") else None
                receipt = editable_observation_receipt(value, views)
                if receipt["verification"]["status"] == "unverified":
                    return {"success": False, "error": "Editing host could not be observed after input",
                            "error_code": "browser_fill_unverified", **receipt}
                actual = receipt["verification"]["actual"]
                target_after = {**target_after, "raw_value": actual}
            except Exception as exc:
                return {"success": False, "error": str(exc), "error_code": "browser_fill_unverified",
                        **fill_observation_receipt(value, None, observed=False, dispatched=None)}
        else:
            target_after = payload.get("target") if isinstance(payload.get("target"), dict) else {}
            actual = self._target_actual_value(target_after) if target_after else payload.get("value")
            receipt = fill_observation_receipt(
                value, actual,
                observed=bool(payload.get("ok")) and (any(k in target_after for k in ("raw_value", "value")) or "value" in payload),
                dispatched=payload.get("side_effect_started") if isinstance(payload.get("side_effect_started"), bool) else (True if payload.get("ok") else None),
            )
        verified = receipt["verification"]["verified"]
        success = bool(payload.get("ok")) and verified
        response: dict[str, Any] = {
            "success": success,
            "value": actual,
            "dispatch_method": "native_contenteditable_fill" if native_edit else "dom_semantic_fill",
            **receipt,
            "verification": {
                **receipt["verification"],
                "verified": verified,
                "expected": value,
                "actual": actual,
                "role": target_after.get("role") or target_payload.get("role"),
                "name": target_after.get("name") or target_payload.get("name"),
                "value": target_after.get("value", payload.get("value")),
                "checked": target_after.get("checked"),
                "error_code": None if verified else "browser_action_verification_failed",
            },
            "resolved_target": build_resolved_target(
                target_after or target_payload,
                source="snapshot_ref" if request.ref_hint is not None else "semantic",
            ).to_dict(),
        }
        if not success:
            response["error"] = str(
                payload.get("error")
                or result.get("error")
                or ("Field value verification failed" if not verified else "DOM fill failed")
            )
            response["error_code"] = (
                "browser_action_verification_failed"
                if not verified
                else "browser_dom_semantic_dispatch_failed"
            )
        return response


    async def _execute_fill_action(self, session: BaseViewportSession, request: BrowserActionRequest) -> dict[str, Any]:
        results: list[dict[str, Any]] = []

        def changed_after_fill(change: dict[str, Any], result: dict[str, Any] | None = None) -> dict[str, Any]:
            if result is not None or results:
                change.update(side_effect_started=(result or {}).get("side_effect_started"),
                              results=results, recovery={"safe_retry": False, "refresh_snapshot_before_retry": True,
                                                        "next_action": "observe_state_before_retry"})
                if result is not None:
                    change.update(dispatch=result.get("dispatch", {"status": "unknown"}),
                                  verification={"status": "unverified", "verified": False})
            return change

        single_text_field = len(request.fields) == 1 and str(request.fields[0].type or "text").strip().lower() not in {
            "checkbox",
            "radio",
            "switch",
            "select",
            "combobox",
            "listbox",
            "option",
        }
        compound_target_id: str | None = None
        single_target_id: str | None = None
        if single_text_field:
            single_target_id = await self._read_bridge_target_id(session)
        else:
            initial_probe = await self._read_action_probe(session)
            compound_target_id = _normalize_text((initial_probe or {}).get("target_id"))
        for field in request.fields:
            if not single_text_field:
                target_change = await self._assert_compound_action_target(session, compound_target_id)
                if target_change is not None:
                    return changed_after_fill(target_change)
            field_type = str(field.type or "text").strip().lower()
            expected_value = list(field.value) if isinstance(field.value, list) else self._expected_form_value(field_type, field.value)
            target_request = BrowserActionRequest(
                kind=BrowserActionKind.SCROLL_INTO_VIEW,
                ref=field.ref,
                target=field.target,
                ref_hint=field.ref_hint,
            )
            if not single_text_field:
                await self._execute_target_action(session, target_request)
            if field_type in {"checkbox", "radio", "switch"}:
                toggle_request = BrowserActionRequest(
                    kind=BrowserActionKind.CHECK if bool(expected_value) else BrowserActionKind.UNCHECK,
                    ref=field.ref,
                    target=field.target,
                    ref_hint=field.ref_hint,
                )
                result = await self._execute_boolean_target_action(session, toggle_request, desired_checked=bool(expected_value))
                verification = result.get("verification") if isinstance(result.get("verification"), dict) else await self._verify_target_value(
                    session,
                    toggle_request,
                    expected=bool(expected_value),
                )
            elif field_type in {"select", "combobox", "listbox", "option"}:
                select_request = BrowserActionRequest(
                    kind=BrowserActionKind.SELECT,
                    ref=field.ref,
                    target=field.target,
                    ref_hint=field.ref_hint,
                    values=tuple(expected_value) if isinstance(expected_value, list) else (str(expected_value),),
                )
                result = await self._execute_target_action(session, select_request)
                verification = result.get("verification") if isinstance(result.get("verification"), dict) else await self._verify_target_value(
                    session,
                    select_request,
                    expected=str(expected_value),
                )
            else:
                type_request = BrowserActionRequest(
                    kind=BrowserActionKind.TYPE,
                    ref=field.ref,
                    target=field.target,
                    ref_hint=field.ref_hint,
                    text=str(expected_value),
                )
                result = await self._set_target_value_dom_direct(session, type_request, value=str(expected_value))
                verification = result.get("verification") if isinstance(result.get("verification"), dict) else {
                    "verified": False,
                    "expected": expected_value,
                    "actual": result.get("value"),
                    "error_code": "browser_action_verification_failed",
                }
            if single_text_field:
                target_change = await self._assert_bridge_action_target(session, single_target_id)
                if target_change is not None:
                    return changed_after_fill(target_change, result)
            if not single_text_field:
                target_change = await self._assert_compound_action_target(session, compound_target_id)
                if target_change is not None:
                    return changed_after_fill(target_change, result)
            success = bool(result.get("success")) and bool(verification.get("verified"))
            item = {
                "ref": field.ref,
                "type": field.type,
                "success": success,
                "verified": bool(verification.get("verified")),
                "verification": verification,
                **{key: result[key] for key in ("dispatch", "side_effect_started", "recovery") if key in result},
            }
            if not success:
                item["error_code"] = "browser_action_verification_failed"
                item["error"] = result.get("error") or "Field value verification failed"
            results.append(item)
        success = all(item.get("success") for item in results)
        response = {"success": success, "results": results}
        if any(item.get("side_effect_started") is not False for item in results):
            response.update(side_effect_started=True if any(item.get("side_effect_started") is True for item in results) else None,
                            recovery={"safe_retry": False, "next_action": "observe_state_before_retry"})
        if not success:
            response["error"] = "One or more fill fields failed verification"
            response["error_code"] = "browser_action_verification_failed"
        return response

    @staticmethod
    def _build_action_coordinate_display_snapshot(probe: dict[str, Any] | None):
        if probe is None:
            return None
        # Public direct coordinates are DOM-client CSS pixels. Clamp against the
        # live DOM/source viewport reported by window.innerWidth/innerHeight, not
        # the outer Electron/display capture size; otherwise an out-of-DOM point
        # can survive until the desktop bridge later maps it into a wrong target.
        return build_display_snapshot(probe)

    @staticmethod
    def _requires_post_action_settle(request: BrowserActionRequest) -> bool:
        request_options = getattr(request, "options", {})
        wait_options = request_options.get("wait") if isinstance(request_options, dict) else None
        if isinstance(wait_options, dict) and wait_options.get("mode") == "none":
            return False
        return request.kind in {
            BrowserActionKind.MOUSE_MOVE,
            BrowserActionKind.MOUSE_DOWN,
            BrowserActionKind.MOUSE_UP,
            BrowserActionKind.MOUSE_WHEEL,
            BrowserActionKind.DRAG_AND_DROP,
            BrowserActionKind.GO_BACK,
            BrowserActionKind.GO_FORWARD,
            BrowserActionKind.KEY,
            BrowserActionKind.NAVIGATE,
            BrowserActionKind.PRESS,
            BrowserActionKind.RELOAD,
            BrowserActionKind.SCROLL,
        }

    async def _read_action_probe(self, session: BaseViewportSession) -> dict[str, Any] | None:
        state = await session.handle_action("get_state", {})
        if not state.get("success"):
            return None
        # Electron defers executeJavaScript until a pending main-frame load finishes.
        # A readiness probe must not wait on the very navigation it is meant to observe
        # (or prevent a requested navigation from replacing that pending load).
        loading = bool(state.get("is_loading", state.get("isLoading", False)))
        readiness = (
            {"success": False}
            if loading
            else await session.handle_action("execute", {"script": build_electron_dom_readiness_script()})
        )
        readiness_payload = readiness.get("result") if readiness.get("success") and isinstance(readiness.get("result"), dict) else {}
        input_viewport_width = int(state.get("width") or 0)
        input_viewport_height = int(state.get("height") or 0)
        # The outer window size is not the DOM viewport. An Electron window carries
        # chrome, and a device-metrics override makes the two differ outright, so
        # substituting the window size here hands a fabricated ceiling to coordinate
        # clamping: a valid point gets moved, the press lands on nothing, and the miss
        # is reported as a stale snapshot. Unknown stays unknown.
        dom_viewport_width = int(readiness_payload.get("viewportWidth") or 0)
        dom_viewport_height = int(readiness_payload.get("viewportHeight") or 0)
        dom_viewport_verified = dom_viewport_width > 0 and dom_viewport_height > 0
        source_viewport_width = dom_viewport_width
        source_viewport_height = dom_viewport_height
        active_element_value = readiness_payload.get("activeElementValue") if "activeElementValue" in readiness_payload else None
        # Read body and URL from the same document evaluation. The bridge may
        # already acknowledge a requested URL while the old body is still live.
        document_url = _normalize_text(readiness_payload.get("url"))
        bridge_url = _normalize_text(state.get("url"))
        transitioning = bool(document_url and bridge_url and document_url != bridge_url)
        return {
            "target_id": _normalize_text(state.get("target_id") or state.get("targetId")),
            "target_generation": _positive_int(state.get("target_generation") or state.get("targetGeneration")),
            "url": document_url or bridge_url,
            "document_observation": {"status": "transitioning" if transitioning else "coherent" if document_url else "unverified",
                                     "bridge_url": bridge_url, "document_url": document_url,
                                     "document_token": readiness_payload.get("documentToken")},
            "title": _normalize_text(readiness_payload.get("title")) if document_url else _normalize_text(state.get("title")),
            "is_loading": bool(state.get("is_loading", state.get("isLoading", False))),
            "viewport_width": input_viewport_width or source_viewport_width,
            "viewport_height": input_viewport_height or source_viewport_height,
            "input_viewport_width": input_viewport_width,
            "input_viewport_height": input_viewport_height,
            "source_viewport_width": source_viewport_width,
            "source_viewport_height": source_viewport_height,
            "dom_viewport_verified": dom_viewport_verified,
            "page_width": int(readiness_payload.get("pageWidth") or 0),
            "page_height": int(readiness_payload.get("pageHeight") or 0),
            "scroll_x": int(readiness_payload.get("scrollX") or 0),
            "scroll_y": int(readiness_payload.get("scrollY") or 0),
            "device_scale_factor": readiness_payload.get("devicePixelRatio"),
            "document_ready_state": readiness_payload.get("documentReadyState"),
            "text_length": int(readiness_payload.get("textLength") or 0),
            "interactive_count": int(readiness_payload.get("interactiveCount") or 0),
            "text_sample": readiness_payload.get("textSample"),
            "text_excerpt": readiness_payload.get("textExcerpt") or readiness_payload.get("textSample"),
            "active_element": _normalize_text(readiness_payload.get("activeElement")),
            "active_element_role": _normalize_text(readiness_payload.get("activeElementRole")),
            "active_element_value": None if active_element_value is None else str(active_element_value),
            "selection_start": int(readiness_payload.get("selectionStart") or 0) if readiness_payload.get("selectionStart") is not None else None,
            "selection_end": int(readiness_payload.get("selectionEnd") or 0) if readiness_payload.get("selectionEnd") is not None else None,
            "ready": bool(readiness_payload.get("ready")) and not transitioning,
            "observed": compact_browser_observed_state(
                self._state_table(session, OBSERVED_STATE_TABLE_KEY, empty_browser_observed_state())
            ),
        }

    @staticmethod
    def _probe_signature(probe: dict[str, Any] | None) -> tuple[Any, ...]:
        if probe is None:
            return ()
        return (
            probe.get("target_id"),
            probe.get("url"),
            probe.get("title"),
            probe.get("is_loading"),
            probe.get("document_ready_state"),
            probe.get("scroll_x"),
            probe.get("scroll_y"),
            probe.get("text_length"),
            probe.get("interactive_count"),
            probe.get("text_sample"),
            probe.get("active_element"),
            probe.get("active_element_role"),
            probe.get("active_element_value"),
            probe.get("selection_start"),
            probe.get("selection_end"),
        )

    @staticmethod
    def _apply_action_probe(session: BaseViewportSession, probe: dict[str, Any] | None) -> None:
        if probe is None or _session_bound_to_background_target(session):
            return
        state = dict(getattr(session, "state", {}) or {})
        state.update(
            {
                "connected": True,
                "current_target_id": probe.get("target_id"),
                "current_url": probe.get("url"),
                "current_title": probe.get("title"),
                "is_loading": bool(probe.get("is_loading")),
                "active_element": probe.get("active_element"),
                "active_element_role": probe.get("active_element_role"),
                "active_element_value": probe.get("active_element_value"),
                "selection_start": probe.get("selection_start"),
                "selection_end": probe.get("selection_end"),
            }
        )
        session.state = state

    @staticmethod
    def _scroll_boundary_axes(baseline: dict[str, Any], request: BrowserActionRequest) -> list[str]:
        """Name the scroll axes the request asks for that the baseline already sits on."""
        max_scroll_x = max(int(baseline.get("page_width") or 0) - int(baseline.get("source_viewport_width") or baseline.get("viewport_width") or 0), 0)
        max_scroll_y = max(int(baseline.get("page_height") or 0) - int(baseline.get("source_viewport_height") or baseline.get("viewport_height") or 0), 0)
        requested_delta_x = int(request.delta_x or 0)
        requested_delta_y = int(request.delta_y or 0)
        axes: list[str] = []
        if requested_delta_x < 0 and int(baseline.get("scroll_x") or 0) <= 0:
            axes.append("left")
        elif requested_delta_x > 0 and int(baseline.get("scroll_x") or 0) >= max_scroll_x:
            axes.append("right")
        if requested_delta_y < 0 and int(baseline.get("scroll_y") or 0) <= 0:
            axes.append("top")
        elif requested_delta_y > 0 and int(baseline.get("scroll_y") or 0) >= max_scroll_y:
            axes.append("bottom")
        return axes

    async def _wait_for_post_action_settle(
        self,
        session: BaseViewportSession,
        *,
        baseline: dict[str, Any],
        request: BrowserActionRequest,
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        scroll_family = request.kind in {BrowserActionKind.SCROLL, BrowserActionKind.MOUSE_WHEEL}
        deadline = loop.time() + (
            self._SCROLL_SETTLE_TIMEOUT_SECONDS if scroll_family else self._ACTION_SETTLE_TIMEOUT_SECONDS
        )
        baseline_boundary_axes = self._scroll_boundary_axes(baseline, request)
        requested_axis_count = int(int(request.delta_x or 0) != 0) + int(int(request.delta_y or 0) != 0)
        at_boundary = requested_axis_count > 0 and len(baseline_boundary_axes) == requested_axis_count
        observed_change = False
        stable_ready_reads = 0
        last_signature: tuple[Any, ...] | None = None
        current = baseline

        while True:
            current_probe = await self._read_action_probe(session)
            if current_probe is None:
                break
            current = current_probe
            current_signature = self._probe_signature(current_probe)
            if current_signature != self._probe_signature(baseline):
                observed_change = True
            if current_probe.get("ready") and not current_probe.get("is_loading"):
                stable_ready_reads = stable_ready_reads + 1 if current_signature == last_signature else 1
            else:
                stable_ready_reads = 0
            last_signature = current_signature

            if observed_change and current_probe.get("ready") and not current_probe.get("is_loading"):
                if request.kind not in {BrowserActionKind.SCROLL, BrowserActionKind.MOUSE_WHEEL} or stable_ready_reads >= 2:
                    break
            if not observed_change and stable_ready_reads >= 2:
                # A scroll that already sits on its boundary cannot move, so the page saying so
                # is the answer. Anywhere else the scroll may still be waiting on a throttled
                # frame, so keep reading until the deadline instead of calling it a failure.
                if not scroll_family or at_boundary:
                    break
            if loop.time() >= deadline:
                break
            await asyncio.sleep(self._ACTION_SETTLE_INTERVAL_SECONDS)

        bridge_state = await session.handle_action("get_state", {})
        if isinstance(bridge_state, dict) and bridge_state.get("success"):
            self._ingest_observed_state_from_bridge(session, bridge_state)
            observed = compact_browser_observed_state(
                self._state_table(session, OBSERVED_STATE_TABLE_KEY, empty_browser_observed_state())
            )
            if observed is not None:
                current["observed"] = observed
        self._apply_action_probe(session, current)
        verification = build_action_verification(
            before=baseline,
            after=current,
            changed=observed_change,
            settled=bool(current.get("ready")) and not bool(current.get("is_loading")),
        )
        scroll_delta_x = int(current.get("scroll_x") or 0) - int(baseline.get("scroll_x") or 0)
        scroll_delta_y = int(current.get("scroll_y") or 0) - int(baseline.get("scroll_y") or 0)
        requested_delta_x = int(request.delta_x or 0)
        requested_delta_y = int(request.delta_y or 0)
        boundary_axes = self._scroll_boundary_axes(baseline, request)
        requested_axis_count = int(requested_delta_x != 0) + int(requested_delta_y != 0)
        no_change_at_boundary = requested_axis_count > 0 and len(boundary_axes) == requested_axis_count
        payload = {
            "document_observation": current.get("document_observation"),
            # True only when the settle loop actually read the page after the action. A loop
            # that broke on the first failed probe leaves `current` at the pre-action baseline,
            # whose document is the *old* one; reporting that as the post-action document is
            # how a pre-navigation URL used to become "final".
            "post_action_document_observed": current is not baseline,
            "post_action_url": current.get("url"),
            "post_action_title": current.get("title"),
            "post_action_text_excerpt": current.get("text_excerpt") or current.get("text_sample"),
            "post_action_text_length": current.get("text_length"),
            "post_action_active_element": current.get("active_element"),
            "post_action_active_element_role": current.get("active_element_role"),
            "post_action_active_element_value": current.get("active_element_value"),
            "post_action_selection_start": current.get("selection_start"),
            "post_action_selection_end": current.get("selection_end"),
            "post_action_ready": bool(current.get("ready")),
            "post_action_loading": bool(current.get("is_loading")),
            "post_action_changed": observed_change,
            "post_action_scroll": {
                "before": {"x": int(baseline.get("scroll_x") or 0), "y": int(baseline.get("scroll_y") or 0)},
                "after": {"x": int(current.get("scroll_x") or 0), "y": int(current.get("scroll_y") or 0)},
                "delta": {"x": scroll_delta_x, "y": scroll_delta_y},
                "boundary_axes": boundary_axes,
                "no_change_at_boundary": no_change_at_boundary,
            },
            "post_action_settled": bool(current.get("ready")) and not bool(current.get("is_loading")),
            "post_action_observed": current.get("observed"),
            "post_action_hint": (
                "page state changed after action"
                if observed_change
                else "no probe-based page-state change observed; dispatch may still have succeeded, use screenshot or explicit verification for visual/canvas changes"
            ),
            "verification": verification.to_dict(),
        }
        display_snapshot = build_display_snapshot(current)
        if display_snapshot is not None:
            payload["display_snapshot"] = display_snapshot.to_dict()
        return payload

    async def _execute_wait_action(self, session: BaseViewportSession, request: BrowserActionRequest) -> dict[str, Any]:
        timeout_seconds = (request.timeout_ms or 5000) / 1000.0
        interval_seconds = 0.2
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds
        if request.time_ms is not None:
            await asyncio.sleep(max(request.time_ms, 0) / 1000.0)
            return {"success": True, "waited_ms": request.time_ms}

        while True:
            state = await session.handle_action("get_state", {})
            if not state.get("success"):
                return state
            current_url = state.get("url")
            current_title = state.get("title")

            if request.url and current_url == request.url:
                return {"success": True, "matched": "url", "url": current_url}

            script_checks = []
            if request.selector:
                script_checks.append(
                    f"selector: Boolean(document.querySelector({request.selector!r}))"
                )
            if request.text:
                script_checks.append(
                    f"text: document.body?.innerText?.includes({request.text!r}) ?? false"
                )
            if request.text_gone:
                script_checks.append(
                    f"textGone: !(document.body?.innerText?.includes({json.dumps(request.text_gone, ensure_ascii=False)}) ?? false)"
                )
            if script_checks:
                script = "(() => ({" + ", ".join(script_checks) + "}))();"
                check_result = await session.handle_action("execute", {"script": script})
                if not check_result.get("success"):
                    return check_result
                payload = check_result.get("result") if isinstance(check_result.get("result"), dict) else {}
                if request.selector and payload.get("selector"):
                    return {"success": True, "matched": "selector"}
                if request.text and payload.get("text"):
                    return {"success": True, "matched": "text"}
                if request.text_gone and payload.get("textGone"):
                    return {"success": True, "matched": "text_gone"}

            if request.target is not None:
                try:
                    target = await self._resolve_target(session, request, focus=False)
                    return {
                        "success": True,
                        "matched": "target",
                        "target": request.target.to_dict(),
                        "resolved": {
                            "role": target.get("role"),
                            "name": target.get("name"),
                            "x": target.get("x"),
                            "y": target.get("y"),
                        },
                    }
                except RuntimeError:
                    pass

            if loop.time() >= deadline:
                condition = request.describe_wait_condition()
                return {
                    "success": False,
                    "error": f"Wait timed out while waiting for {condition}",
                    "url": current_url,
                    "title": current_title,
                    "condition": condition,
                }
            await asyncio.sleep(interval_seconds)

    def _translate_request(self, request: BrowserActionRequest) -> tuple[str, dict[str, Any]]:
        params = dict(request.params)
        if request.kind is BrowserActionKind.NAVIGATE:
            params.setdefault("url", request.url)
            return "navigate", params
        if request.kind is BrowserActionKind.CLICK:
            params.setdefault("x", request.x)
            params.setdefault("y", request.y)
            params.setdefault("button", request.button or "left")
            # Public raw pointer coordinates are DOM-client viewport CSS pixels,
            # matching getBoundingClientRect()/document.elementFromPoint(). The
            # desktop bridge must not rescale them through the AI screenshot
            # viewport unless a private/internal caller explicitly asks for that
            # coordinate space.
            params.setdefault("coordinate_space", "dom_client")
            params.update(self._pointer_modifier_params(request))
            return "click", params
        if request.kind is BrowserActionKind.DOUBLE_CLICK:
            params.setdefault("x", request.x)
            params.setdefault("y", request.y)
            params.setdefault("button", request.button or "left")
            params.setdefault("coordinate_space", "dom_client")
            params.update(self._pointer_modifier_params(request))
            return "double_click", params
        if request.kind is BrowserActionKind.TYPE:
            params.setdefault("text", request.text)
            return "type", params
        if request.kind in {BrowserActionKind.KEY, BrowserActionKind.PRESS}:
            params.setdefault("key", request.key)
            if request.modifiers:
                params.setdefault("modifiers", list(request.modifiers))
            if request.repeat is not None:
                params.setdefault("repeat", request.repeat)
            return "key", params
        if request.kind is BrowserActionKind.SCROLL_INTO_VIEW:
            return "get_state", params
        if request.kind is BrowserActionKind.SCROLL:
            params.setdefault("deltaX", request.delta_x or 0)
            params.setdefault("deltaY", request.delta_y or 0)
            return "scroll", params
        if request.kind is BrowserActionKind.MOUSE_MOVE:
            params.setdefault("x", request.x)
            params.setdefault("y", request.y)
            params.update(self._pointer_modifier_params(request))
            return "mousemove", params
        if request.kind is BrowserActionKind.MOUSE_DOWN:
            params.setdefault("x", request.x)
            params.setdefault("y", request.y)
            params.setdefault("button", request.button or "left")
            params.update(self._pointer_modifier_params(request))
            return "mousedown", params
        if request.kind is BrowserActionKind.MOUSE_UP:
            params.setdefault("x", request.x)
            params.setdefault("y", request.y)
            params.setdefault("button", request.button or "left")
            params.update(self._pointer_modifier_params(request))
            return "mouseup", params
        if request.kind is BrowserActionKind.MOUSE_WHEEL:
            params.setdefault("deltaX", request.delta_x or 0)
            params.setdefault("deltaY", request.delta_y or 0)
            return "mousewheel", params
        if request.kind is BrowserActionKind.KEY_DOWN:
            params.setdefault("key", request.key)
            return "keydown", params
        if request.kind is BrowserActionKind.KEY_UP:
            params.setdefault("key", request.key)
            return "keyup", params
        if request.kind is BrowserActionKind.DRAG_AND_DROP:
            return "drag_and_drop", params
        if request.kind is BrowserActionKind.SCREENSHOT:
            return "screenshot", params

        if request.kind is BrowserActionKind.OVERVIEW:
            return "overview", params
        if request.kind is BrowserActionKind.GET_STATE:
            return "get_state", params
        if request.kind is BrowserActionKind.GO_BACK:
            return "go_back", params
        if request.kind is BrowserActionKind.GO_FORWARD:
            return "go_forward", params
        if request.kind is BrowserActionKind.RELOAD:
            return "reload", params
        if request.kind is BrowserActionKind.DIALOG_ACCEPT:
            prompt_text = request.params.get("prompt_text") or request.params.get("promptText") or request.text
            if prompt_text is not None:
                params.setdefault("prompt_text", prompt_text)
            return "dialog_accept", params
        if request.kind is BrowserActionKind.DIALOG_DISMISS:
            return "dialog_dismiss", params
        if request.kind in {BrowserActionKind.EXECUTE, BrowserActionKind.EVALUATE}:
            params.setdefault("script", request.script or request.fn)
            return "execute", params
        raise ValueError(f"Unsupported BrowserActionKind for Electron adapter: {request.kind.value}")
