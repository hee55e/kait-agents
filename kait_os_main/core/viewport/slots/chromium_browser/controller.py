"""
Chromium Browser Controller

Desktop-attached Chromium webview를 WebSocket을 통해 제어하는 컨트롤러.
Chromium runtime을 browser-domain canonical owner로 유지하면서 desktop shell compat transport를 사용하여:
- 사용자의 로그인 상태를 그대로 활용
- 별도 창 없이 뷰포트 안에서 AI 작업 실행
- 네이티브 브라우저 성능
"""

import logging
from enum import Enum
from typing import Any, Optional

from kait_os_main.core.viewport.controller import (
    BaseViewportController,
    BaseViewportControllerRegistry,
)
from kait_os_main.core.viewport.slots.chromium_browser.identity import (
    _positive_int,
    _target_id_from_capture_source,
    _webcontents_surface_id,
    build_chromium_browser_backend_session_id,
)
from kait_os_main.utils.text_coercion import coerce_optional_text

logger = logging.getLogger(__name__)


class ViewportCommandType(str, Enum):
    """Viewport 제어 명령 타입 (Browser Specific)"""

    SCREENSHOT = "screenshot"

    OVERVIEW = "overview"
    CLICK = "click"
    DOUBLE_CLICK = "double_click"
    TYPE = "type"
    KEY = "key"
    SCROLL = "scroll"
    MOUSEMOVE = "mousemove"
    MOUSEDOWN = "mousedown"
    MOUSEUP = "mouseup"
    MOUSEWHEEL = "mousewheel"
    KEYDOWN = "keydown"
    KEYUP = "keyup"
    DRAG_AND_DROP = "drag_and_drop"
    STORAGE = "storage"
    NETWORK = "network"
    RECORD = "record"
    NAVIGATE = "navigate"
    GO_BACK = "go_back"
    GO_FORWARD = "go_forward"
    RELOAD = "reload"
    GET_STATE = "get_state"
    LIST_TARGETS = "list_targets"
    EXECUTE = "execute"
    DIALOG_ACCEPT = "dialog_accept"
    DIALOG_DISMISS = "dialog_dismiss"
    SET_VIEWPORT_PROFILE = "set_viewport_profile"


AI_BROWSER_DEFAULT_VIEWPORT_WIDTH = 1280
AI_BROWSER_DEFAULT_VIEWPORT_HEIGHT = 720
AI_BROWSER_DEFAULT_VIEWPORT_PRESET = "1280x720"
AI_BROWSER_VIEWPORT_PRESETS = (
    {"name": "1280x720", "width": 1280, "height": 720},
    {"name": "1024x768", "width": 1024, "height": 768},
    {"name": "1440x900", "width": 1440, "height": 900},
    {"name": "1920x1080", "width": 1920, "height": 1080},
)
AI_BROWSER_VIEWPORT_PROFILE_FIXED = "fixed"
AI_BROWSER_VIEWPORT_PROFILE_RESPONSIVE = "responsive"


def _response_payload(data: Any) -> dict[str, Any]:
    return dict(data or {}) if isinstance(data, dict) else {}


def _screenshot_timeout_ms_from_params(params: dict[str, Any] | None) -> int | None:
    payload = params if isinstance(params, dict) else {}
    for key in ("totalTimeoutMs", "total_timeout_ms", "timeout_ms", "timeoutMs"):
        value = _positive_int(payload.get(key))
        if value is not None:
            return value
    return None


def _screenshot_command_timeout_seconds(params: dict[str, Any] | None) -> float:
    timeout_ms = _screenshot_timeout_ms_from_params(params)
    if timeout_ms is None:
        return 30.0
    return max(1.0, (timeout_ms + 5000) / 1000.0)



def _overview_command_timeout_seconds(params: dict[str, Any] | None) -> float:
    timeout_ms = _screenshot_timeout_ms_from_params(params)
    if timeout_ms is None:
        return 35.0
    return max(1.0, (timeout_ms + 5000) / 1000.0)


def _raw_command_timeout_seconds(command_type: str, params: dict[str, Any] | None) -> float:
    """Give a raw command the transport budget its own inner deadline needs.

    ``send_command``'s generic 30 s default equalled the download collector's own
    30 s settle deadline, so a collection that ran to its own limit always lost the
    race: the socket expired first and the caller got a bare ``Command timeout``
    with no structured result to recover from. The download path therefore needs a
    budget that outlasts the deadline it delegates to, exactly like ``wait`` needed
    its declared sleep inside the whole-command budget.
    """
    if str(command_type or "").strip().lower() != "click_and_collect_download":
        return 30.0
    from kait_os_main.contracts.browser.limits import (
        BROWSER_DOWNLOAD_TRANSPORT_RESPONSE_MARGIN_MS,
        resolve_browser_download_timeout_ms,
    )

    download_timeout_ms = resolve_browser_download_timeout_ms(params)
    return max(1.0, (download_timeout_ms + BROWSER_DOWNLOAD_TRANSPORT_RESPONSE_MARGIN_MS) / 1000.0)


def _normalize_viewport_profile_mode(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if normalized in {AI_BROWSER_VIEWPORT_PROFILE_RESPONSIVE, "auto", "dynamic"}:
        return AI_BROWSER_VIEWPORT_PROFILE_RESPONSIVE
    return AI_BROWSER_VIEWPORT_PROFILE_FIXED


def _viewport_size(width: Any, height: Any) -> dict[str, int] | None:
    resolved_width = _positive_int(width)
    resolved_height = _positive_int(height)
    if resolved_width is None or resolved_height is None:
        return None
    return {"width": resolved_width, "height": resolved_height}


def _viewport_preset_name(width: int, height: int) -> str:
    return f"{int(width)}x{int(height)}"


class ChromiumBrowserController(BaseViewportController):
    """
    Chromium Browser Controller

    WebSocket을 통해 desktop shell Chromium viewport와 통신하여
    브라우저(WebView)를 제어합니다.
    """

    def __init__(
        self,
        viewport_id: str = "default",
        width: int = AI_BROWSER_DEFAULT_VIEWPORT_WIDTH,
        height: int = AI_BROWSER_DEFAULT_VIEWPORT_HEIGHT,
        viewport_profile: dict[str, Any] | None = None,
    ):
        super().__init__(viewport_id)
        self.width = int(width or AI_BROWSER_DEFAULT_VIEWPORT_WIDTH)
        self.height = int(height or AI_BROWSER_DEFAULT_VIEWPORT_HEIGHT)
        self.viewport_profile = self._normalize_configured_viewport_profile(viewport_profile)
        # A host socket can outlive both its guests and its managed session.
        self._discovery_targets: dict[str, int | None] | None = None
        self._discovery_surface_ready: bool | None = None
        self._discovery_session_token: object | None = None
        self._discovery_session_stopped = False
        self._discovery_response_sequence = 0

    def set_send_callback(self, callback):
        self._discovery_targets = None
        self._discovery_surface_ready = None
        self._discovery_response_sequence = self._command_counter
        super().set_send_callback(callback)

    def note_session_started(self, token: object) -> None:
        self._discovery_session_token = token
        self._discovery_session_stopped = False
        self._discovery_response_sequence = self._command_counter

    def note_session_stopped(self, token: object) -> None:
        if token is self._discovery_session_token:
            self._discovery_session_stopped = True

    def discovery_connection_metadata(self) -> dict[str, Any]:
        if self._discovery_session_stopped:
            status = "stopped"
        elif self._discovery_surface_ready is False:
            status = "no_browser_targets"
        elif self._discovery_surface_ready is None:
            status = "unverified_surface"
        else:
            status = "connected"
        return {"status": status, "is_connected": self.is_connected and status == "connected", "transport_connected": self.is_connected}

    def _observe_discovery_response(self, command: str, params: dict[str, Any], payload: dict[str, Any], *, command_id: str | None = None) -> bool | None:
        if command_id is not None:
            # Native command ids carry the controller's monotonic issuance order.
            # A late pre-close read cannot erase a newer close receipt.
            try:
                sequence = int(command_id.rsplit("_", 1)[-1])
            except (ValueError, AttributeError):
                return False
            if sequence <= self._discovery_response_sequence:
                return False
            self._discovery_response_sequence = sequence
        if command == "list_targets":
            targets = payload.get("targets")
            if not isinstance(targets, list):
                return
            observed: dict[str, int | None] = {}
            for item in targets:
                if not isinstance(item, dict):
                    return
                target_id = coerce_optional_text(item.get("targetId") or item.get("target_id"))
                if not target_id or target_id in observed:
                    return  # Malformed/incomplete enumeration is not proof of absence.
                observed[target_id] = _positive_int(item.get("target_generation") or item.get("targetGeneration"))
            self._discovery_targets = observed
            self._discovery_surface_ready = bool(observed)
        elif command == "tab_close" and (payload.get("closed") is True or payload.get("visible_surface_closed") is True):
            target_id = coerce_optional_text(params.get("target_id") or params.get("targetId"))
            generation = _positive_int(params.get("target_generation"))
            if self._discovery_targets is not None and target_id in self._discovery_targets:
                if self._discovery_targets[target_id] == generation and generation is not None:
                    del self._discovery_targets[target_id]
                    self._discovery_surface_ready = bool(self._discovery_targets)
                elif generation is None or self._discovery_targets[target_id] is None:
                    self._discovery_targets = None
                    self._discovery_surface_ready = None
            else:
                # A single guest closure does not prove that every sibling closed.
                self._discovery_targets = None
                self._discovery_surface_ready = None
        elif command in {"get_state", "tab_new", "tab_select"}:
            target_id = coerce_optional_text(payload.get("target_id") or payload.get("targetId"))
            target_id = target_id or _webcontents_surface_id(payload.get("guestWebContentsId") or payload.get("guestId"))
            if target_id:
                generation = _positive_int(payload.get("target_generation") or payload.get("targetGeneration"))
                if self._discovery_targets is not None:
                    if command == "tab_new":
                        self._discovery_targets[target_id] = generation
                    elif target_id not in self._discovery_targets:
                        self._discovery_targets = None
                self._discovery_surface_ready = True

    def _normalize_configured_viewport_profile(self, profile: dict[str, Any] | None = None) -> dict[str, Any]:
        source = dict(profile or {}) if isinstance(profile, dict) else {}
        mode = _normalize_viewport_profile_mode(source.get("mode"))
        ai_source = source.get("ai_viewport_css_px") if isinstance(source.get("ai_viewport_css_px"), dict) else {}
        page_source = source.get("page_viewport_css_px") if isinstance(source.get("page_viewport_css_px"), dict) else {}
        configured_size = _viewport_size(
            ai_source.get("width") or source.get("width") or self.width,
            ai_source.get("height") or source.get("height") or self.height,
        ) or {"width": AI_BROWSER_DEFAULT_VIEWPORT_WIDTH, "height": AI_BROWSER_DEFAULT_VIEWPORT_HEIGHT}
        page_size = _viewport_size(page_source.get("width"), page_source.get("height")) or configured_size
        preset = str(source.get("preset") or ("responsive" if mode == AI_BROWSER_VIEWPORT_PROFILE_RESPONSIVE else _viewport_preset_name(configured_size["width"], configured_size["height"])))
        return {
            "mode": mode,
            "preset": preset,
            "ai_viewport_css_px": configured_size,
            "page_viewport_css_px": page_size,
            "coordinate_system": "ai_browser_viewport_css_px",
            "unit": "css_px",
            "origin": "top_left",
        }

    def _runtime_viewport_profile(self, payload: dict[str, Any]) -> dict[str, Any]:
        configured = self._normalize_configured_viewport_profile(self.viewport_profile)
        incoming = payload.get("viewport_profile") if isinstance(payload.get("viewport_profile"), dict) else payload.get("viewportProfile")
        if isinstance(incoming, dict):
            configured = self._normalize_configured_viewport_profile({**configured, **incoming})
        mode = configured["mode"]
        coordinate_space = payload.get("coordinateSpace") if isinstance(payload.get("coordinateSpace"), dict) else payload.get("coordinate_space")
        ai_viewport = payload.get("aiViewport") if isinstance(payload.get("aiViewport"), dict) else payload.get("ai_viewport")
        input_viewport = payload.get("inputViewport") if isinstance(payload.get("inputViewport"), dict) else payload.get("input_viewport")
        width = _positive_int(payload.get("width"))
        height = _positive_int(payload.get("height"))
        coordinate_width = _positive_int((coordinate_space or {}).get("viewport_width")) or _positive_int((coordinate_space or {}).get("width"))
        coordinate_height = _positive_int((coordinate_space or {}).get("viewport_height")) or _positive_int((coordinate_space or {}).get("height"))
        ai_width = _positive_int((ai_viewport or {}).get("width"))
        ai_height = _positive_int((ai_viewport or {}).get("height"))
        runtime_size = _viewport_size(
            coordinate_width or ai_width or width,
            coordinate_height or ai_height or height,
        )
        if mode == AI_BROWSER_VIEWPORT_PROFILE_RESPONSIVE and runtime_size is not None:
            ai_size = runtime_size
            page_size = runtime_size
            preset = "responsive"
        else:
            ai_size = dict(configured["ai_viewport_css_px"])
            page_size = dict(configured.get("page_viewport_css_px") or ai_size)
            preset = configured.get("preset") or _viewport_preset_name(ai_size["width"], ai_size["height"])
        input_size = _viewport_size(
            (input_viewport or {}).get("width") or width,
            (input_viewport or {}).get("height") or height,
        )
        profile = {
            "mode": mode,
            "preset": preset,
            "ai_viewport_css_px": ai_size,
            "page_viewport_css_px": page_size,
            "coordinate_system": "ai_browser_viewport_css_px",
            "unit": "css_px",
            "origin": "top_left",
            "available_modes": [AI_BROWSER_VIEWPORT_PROFILE_FIXED, AI_BROWSER_VIEWPORT_PROFILE_RESPONSIVE],
            "available_presets": [dict(preset) for preset in AI_BROWSER_VIEWPORT_PRESETS],
        }
        if isinstance(incoming, dict):
            if isinstance(incoming.get("available_modes"), list):
                profile["available_modes"] = list(incoming["available_modes"])
            if isinstance(incoming.get("available_presets"), list):
                profile["available_presets"] = list(incoming["available_presets"])
        input_matches_ai_viewport = input_size == ai_size if input_size is not None else True
        captured_size = _viewport_size(
            payload.get("capturedWidth") or payload.get("captured_width"),
            payload.get("capturedHeight") or payload.get("captured_height"),
        )
        image_matches_ai_viewport = captured_size == ai_size if captured_size is not None else (
            bool((coordinate_space or {}).get("image_is_1_to_1_with_ai_viewport"))
            if isinstance(coordinate_space, dict) and "image_is_1_to_1_with_ai_viewport" in coordinate_space
            else bool(incoming.get("image_is_1_to_1_with_ai_viewport"))
            if isinstance(incoming, dict) and "image_is_1_to_1_with_ai_viewport" in incoming
            else bool((coordinate_space or {}).get("is_1_to_1"))
            if isinstance(coordinate_space, dict) and "is_1_to_1" in coordinate_space
            else input_matches_ai_viewport
        )
        profile["is_1_to_1"] = bool(incoming.get("is_1_to_1")) if isinstance(incoming, dict) and "is_1_to_1" in incoming else input_matches_ai_viewport
        profile["image_is_1_to_1_with_ai_viewport"] = image_matches_ai_viewport
        if captured_size is not None:
            profile["captured_image_px"] = captured_size
        if input_size is not None:
            profile["input_viewport_css_px"] = input_size
            profile["input_matches_ai_viewport"] = input_matches_ai_viewport
            profile["image_to_input_scale_x"] = input_size["width"] / ai_size["width"] if ai_size.get("width") else 1
            profile["image_to_input_scale_y"] = input_size["height"] / ai_size["height"] if ai_size.get("height") else 1
        else:
            profile["input_matches_ai_viewport"] = True
        if payload.get("browserEnvironment") is not None:
            profile["browser_environment"] = payload.get("browserEnvironment")
        elif payload.get("browser_environment") is not None:
            profile["browser_environment"] = payload.get("browser_environment")
        return profile

    @staticmethod
    def _coordinate_space_from_profile(profile: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        existing = payload.get("coordinateSpace") if isinstance(payload.get("coordinateSpace"), dict) else payload.get("coordinate_space")
        ai_size = dict(profile.get("ai_viewport_css_px") or {})
        width = int(ai_size.get("width") or 0)
        height = int(ai_size.get("height") or 0)
        coordinate_space = dict(existing or {})
        image_matches_ai_viewport = bool(profile.get("image_is_1_to_1_with_ai_viewport"))
        captured_size = profile.get("captured_image_px") if isinstance(profile.get("captured_image_px"), dict) else None
        coordinate_space.update(
            {
                "coordinate_system": "ai_browser_viewport_css_px",
                "unit": "css_px",
                "origin": "top_left",
                "viewport_width": width,
                "viewport_height": height,
                "width": width,
                "height": height,
                "viewport_profile_mode": profile.get("mode"),
                "viewport_profile_preset": profile.get("preset"),
                "image_is_1_to_1_with_ai_viewport": image_matches_ai_viewport,
                "is_1_to_1": image_matches_ai_viewport,
            }
        )
        if captured_size is not None:
            coordinate_space["screenshot_width"] = int(captured_size.get("width") or 0)
            coordinate_space["screenshot_height"] = int(captured_size.get("height") or 0)
        return coordinate_space

    def _apply_viewport_profile_payload(self, result: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        profile = self._runtime_viewport_profile(payload)
        coordinate_space = self._coordinate_space_from_profile(profile, payload)
        ai_size = dict(profile.get("ai_viewport_css_px") or {})
        width = int(ai_size.get("width") or self.width)
        height = int(ai_size.get("height") or self.height)
        result.update(
            {
                "width": width,
                "height": height,
                "viewport_profile": profile,
                "coordinateSpace": coordinate_space,
                "coordinate_space": coordinate_space,
                "aiViewport": {
                    "mode": profile.get("mode"),
                    "preset": profile.get("preset"),
                    "width": width,
                    "height": height,
                },
            }
        )
        input_size = profile.get("input_viewport_css_px")
        if isinstance(input_size, dict):
            result.setdefault("inputViewport", dict(input_size))
        return result

    async def set_viewport_profile(self, profile: dict[str, Any]) -> dict[str, Any]:
        normalized = self._normalize_configured_viewport_profile(profile)
        self.viewport_profile = normalized
        ai_size = dict(normalized.get("ai_viewport_css_px") or {})
        if normalized.get("mode") == AI_BROWSER_VIEWPORT_PROFILE_FIXED:
            self.width = int(ai_size.get("width") or self.width)
            self.height = int(ai_size.get("height") or self.height)
        response = await self.send_command(ViewportCommandType.SET_VIEWPORT_PROFILE.value, {"viewport_profile": normalized})
        payload = _response_payload(response.data)
        result = {"success": response.success, **payload}
        error = response.error or payload.get("error")
        if error:
            result["error"] = error
        if response.success:
            return self._apply_viewport_profile_payload(result, payload)
        result.setdefault("viewport_profile", normalized)
        return result

    # ==================== 브라우저 제어 메서드 ====================

    async def screenshot(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """스크린샷 캡처 (AI 비전용)"""
        command_params = dict(params or {})
        response = await self.send_command(
            ViewportCommandType.SCREENSHOT.value,
            command_params,
            timeout=_screenshot_command_timeout_seconds(command_params),
        )
        payload = _response_payload(response.data)
        if response.success:
            title = payload.get("title", "")
            url = payload.get("url", "")
            screenshot_b64 = payload.get("screenshot") or payload.get("screenshot_b64")
            if not isinstance(screenshot_b64, str) or not screenshot_b64.strip():
                return {
                    "success": False,
                    **payload,
                    "error": "Electron browser screenshot payload is missing image data",
                }
            mime_type = payload.get("mimeType") if isinstance(payload.get("mimeType"), str) else payload.get("mime_type")
            if not isinstance(mime_type, str) or not mime_type.strip():
                mime_type = "image/png"

            capture_source = payload.get("captureSource") if isinstance(payload.get("captureSource"), dict) else payload.get("capture_source")
            target_id = coerce_optional_text(payload.get("targetId") or payload.get("target_id")) or _target_id_from_capture_source(capture_source)
            result = {
                "success": True,
                **payload,
                "screenshot": screenshot_b64,  # base64
                "screenshot_b64": screenshot_b64,  # Alias for compatibility
                "target_id": target_id,
                "url": url,
                "title": title,
                "mimeType": mime_type,
                "content": [
                    {"type": "inline_data", "mime_type": mime_type, "data": screenshot_b64},
                    {"type": "text", "text": f"Captured screenshot of '{title}' at {url}"},
                ],
            }
            return self._apply_viewport_profile_payload(result, payload)
        return {"success": False, **payload, "error": response.error or payload.get("error")}


    async def overview(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Capture a focus-safe full-document image for page-overview materialization."""
        command_params = dict(params or {})
        response = await self.send_command(
            ViewportCommandType.OVERVIEW.value,
            command_params,
            timeout=_overview_command_timeout_seconds(command_params),
        )
        payload = _response_payload(response.data)
        if not response.success:
            return {"success": False, **payload, "error": response.error or payload.get("error")}
        screenshot_b64 = payload.get("screenshot") or payload.get("screenshot_b64")
        if not isinstance(screenshot_b64, str) or not screenshot_b64.strip():
            return {
                "success": False,
                **payload,
                "error": "Electron browser overview payload is missing image data",
            }
        mime_type = payload.get("mimeType") if isinstance(payload.get("mimeType"), str) else payload.get("mime_type")
        if not isinstance(mime_type, str) or not mime_type.strip():
            mime_type = "image/png"
        capture_source = payload.get("captureSource") if isinstance(payload.get("captureSource"), dict) else payload.get("capture_source")
        target_id = coerce_optional_text(payload.get("targetId") or payload.get("target_id")) or _target_id_from_capture_source(capture_source)
        return {
            "success": True,
            **payload,
            "screenshot": screenshot_b64,
            "screenshot_b64": screenshot_b64,
            "target_id": target_id,
            "mimeType": mime_type,
            "url": payload.get("url", ""),
            "title": payload.get("title", ""),
        }

    async def click(
        self,
        x: int,
        y: int,
        button: str = "left",
        expected_target: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """좌표 클릭"""
        payload = dict(options or {}) if isinstance(options, dict) else {}
        payload.update({"x": x, "y": y, "button": button})
        if isinstance(expected_target, dict):
            payload["target"] = expected_target
        response = await self.send_command(
            ViewportCommandType.CLICK.value,
            payload,
        )
        payload = dict(response.data or {})
        return {"success": response.success, **payload, "error": response.error}

    async def double_click(
        self,
        x: int,
        y: int,
        expected_target: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """더블 클릭"""
        payload = dict(options or {}) if isinstance(options, dict) else {}
        payload.update({"x": x, "y": y})
        if isinstance(expected_target, dict):
            payload["target"] = expected_target
        response = await self.send_command(
            ViewportCommandType.DOUBLE_CLICK.value,
            payload,
        )
        payload = dict(response.data or {})
        return {"success": response.success, **payload, "error": response.error}

    async def type_text(self, text: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
        """텍스트 입력. ``options`` carries the route the typing-route owner chose."""
        payload: dict[str, Any] = {"text": text, **dict(options or {})}
        response = await self.send_command(
            ViewportCommandType.TYPE.value,
            payload,
        )
        return {"success": response.success, "error": response.error}

    @staticmethod
    def normalize_key_code(key: Any) -> str:
        """Normalize DOM/Playwright-style key aliases to Electron accelerator key codes."""
        normalized_key = str(key or "").strip()
        aliases = {
            "arrowleft": "Left",
            "left": "Left",
            "arrowright": "Right",
            "right": "Right",
            "arrowup": "Up",
            "up": "Up",
            "arrowdown": "Down",
            "down": "Down",
            "escape": "Escape",
            "esc": "Escape",
            "enter": "Enter",
            "return": "Enter",
            "space": "Space",
            "spacebar": "Space",
            " ": "Space",
            "backspace": "Backspace",
            "delete": "Delete",
            "del": "Delete",
            "tab": "Tab",
            "home": "Home",
            "end": "End",
            "pageup": "PageUp",
            "pagedown": "PageDown",
        }
        return aliases.get(normalized_key.lower(), normalized_key)

    async def press_key(self, key: str, modifiers: list[str] = None, repeat: int = 1) -> dict[str, Any]:
        """키 입력 (Enter, Backspace 등)"""
        requested_key = str(key or "")
        normalized_key = self.normalize_key_code(requested_key)
        normalized_repeat = max(1, int(repeat or 1))
        response = await self.send_command(
            ViewportCommandType.KEY.value,
            {"key": normalized_key, "modifiers": modifiers or [], "repeat": normalized_repeat},
        )
        payload = dict(response.data or {})
        return {
            "success": response.success,
            **payload,
            "key": payload.get("key", normalized_key),
            "requested_key": requested_key,
            "error": response.error,
        }

    async def scroll(self, delta_x: int = 0, delta_y: int = 0) -> dict[str, Any]:
        """스크롤"""
        response = await self.send_command(
            ViewportCommandType.SCROLL.value,
            {"deltaX": delta_x, "deltaY": delta_y},
        )
        return {"success": response.success, "error": response.error}

    async def raw_browser_command(self, command_type: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Forward advanced raw browser commands to the attached Chromium frontend runtime."""
        callback = self._send_callback
        response = await self.send_command(
            command_type,
            params or {},
            timeout=_raw_command_timeout_seconds(command_type, params),
        )
        payload = dict(response.data or {})
        if response.success and payload.get("success") is not False:
            if callback is not self._send_callback or self._observe_discovery_response(
                command_type, params or {}, payload, command_id=response.command_id
            ) is False:
                payload["discovery_observation_stale"] = True
        return {"success": response.success, **payload, "error": response.error}

    async def dialog_accept(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Arm/accept the next browser dialog in the attached Chromium frontend runtime."""
        response = await self.send_command(ViewportCommandType.DIALOG_ACCEPT.value, params or {})
        payload = dict(response.data or {})
        return {"success": response.success, **payload, "error": response.error or payload.get("error")}

    async def dialog_dismiss(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Arm/dismiss the next browser dialog in the attached Chromium frontend runtime."""
        response = await self.send_command(ViewportCommandType.DIALOG_DISMISS.value, params or {})
        payload = dict(response.data or {})
        return {"success": response.success, **payload, "error": response.error or payload.get("error")}

    async def navigate(self, url: str) -> dict[str, Any]:
        """URL 이동"""
        response = await self.send_command(
            ViewportCommandType.NAVIGATE.value,
            {"url": url},
        )
        return {"success": response.success, "error": response.error}

    async def go_back(self) -> dict[str, Any]:
        """뒤로 가기"""
        response = await self.send_command(ViewportCommandType.GO_BACK.value)
        return {"success": response.success, "error": response.error}

    async def go_forward(self) -> dict[str, Any]:
        """앞으로 가기"""
        response = await self.send_command(ViewportCommandType.GO_FORWARD.value)
        return {"success": response.success, "error": response.error}

    async def reload(self) -> dict[str, Any]:
        """새로고침"""
        response = await self.send_command(ViewportCommandType.RELOAD.value)
        return {"success": response.success, "error": response.error}

    async def get_state(self) -> dict[str, Any]:
        """현재 상태 조회"""
        callback = self._send_callback
        response = await self.send_command(ViewportCommandType.GET_STATE.value)
        payload = _response_payload(response.data)
        if response.success:
            if callback is self._send_callback:
                self._observe_discovery_response("get_state", {}, payload, command_id=response.command_id)
            title = payload.get("title", "")
            url = payload.get("url", "")
            result = {
                "success": True,
                **payload,
                "target_id": payload.get("targetId") or payload.get("target_id") or _webcontents_surface_id(payload.get("guestWebContentsId") or payload.get("guestId")),
                "url": url,
                "title": title,
                "can_go_back": payload.get("canGoBack", payload.get("can_go_back", False)),
                "can_go_forward": payload.get("canGoForward", payload.get("can_go_forward", False)),
                "is_loading": payload.get("isLoading", payload.get("is_loading", False)),
                "content": f"Browser State: '{title}'\nURL: {url}",
            }
            return self._apply_viewport_profile_payload(result, payload)
        return {"success": False, **payload, "error": response.error or payload.get("error")}

    async def list_targets(self) -> dict[str, Any]:
        """현재 런타임 target 목록 조회 (현재는 singleton projection)"""
        callback = self._send_callback
        response = await self.send_command(ViewportCommandType.LIST_TARGETS.value)
        if response.success:
            if callback is self._send_callback:
                self._observe_discovery_response("list_targets", {}, _response_payload(response.data), command_id=response.command_id)
            return {
                "success": True,
                "targets": response.data.get("targets", []),
            }
        return {"success": False, **dict(response.data or {}), "error": response.error}

    async def execute_script(self, script: str) -> dict[str, Any]:
        """JavaScript 실행"""
        response = await self.send_command(
            ViewportCommandType.EXECUTE.value,
            {"script": script},
        )

        script_result = response.data
        if isinstance(script_result, dict) and "result" in script_result and len(script_result) == 1:
            script_result = script_result["result"]

        return {
            "success": response.success,
            "result": script_result,
            "error": response.error,
        }

    # ==================== 정규화 좌표 변환 ====================

    def normalize_coordinates(self, x: int, y: int) -> tuple[int, int]:
        """0-999 정규화 좌표를 실제 픽셀로 변환"""
        pixel_x = int(x * self.width / 1000)
        pixel_y = int(y * self.height / 1000)
        return pixel_x, pixel_y

    async def click_normalized(self, x: int, y: int, button: str = "left") -> dict[str, Any]:
        """정규화 좌표로 클릭"""
        pixel_x, pixel_y = self.normalize_coordinates(x, y)
        return await self.click(pixel_x, pixel_y, button)

    async def scroll_normalized(self, start_x: int, start_y: int, end_x: int, end_y: int) -> dict[str, Any]:
        """정규화 좌표로 스크롤"""
        delta_x = (end_x - start_x) * self.width // 1000
        delta_y = (end_y - start_y) * self.height // 1000
        return await self.scroll(delta_x, delta_y)


# ==================== 컨트롤러 레지스트리 ====================


class ChromiumBrowserControllerRegistry(BaseViewportControllerRegistry):
    """Chromium Browser 컨트롤러 레지스트리"""

    _instance: Optional["ChromiumBrowserControllerRegistry"] = None
    _controllers: dict[str, ChromiumBrowserController]  # Type override
    _controller_scopes: dict[str, dict[str, str | None]]

    @staticmethod
    def build_controller_key(
        *,
        viewport_id: str,
        user_id: Any = None,
        owner_profile_id: Any = None,
        bound_ai_id: Any = None,
    ) -> str:
        return build_chromium_browser_backend_session_id(
            viewport_id=viewport_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(BaseViewportControllerRegistry, cls).__new__(cls)
            cls._instance._controllers = {}
            cls._instance._controller_scopes = {}
        return cls._instance

    @classmethod
    def get_instance(cls) -> "ChromiumBrowserControllerRegistry":
        if cls._instance is None:
            cls()  # Trigger __new__
        return cls._instance

    def get_or_create(
        self,
        viewport_id: str,
        width: int = AI_BROWSER_DEFAULT_VIEWPORT_WIDTH,
        height: int = AI_BROWSER_DEFAULT_VIEWPORT_HEIGHT,
        *,
        controller_key: str | None = None,
        user_id: Any = None,
        owner_profile_id: Any = None,
        bound_ai_id: Any = None,
    ) -> ChromiumBrowserController:
        """컨트롤러 가져오기 또는 생성"""
        resolved_key = controller_key or self.build_controller_key(
            viewport_id=viewport_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if resolved_key not in self._controllers:
            self._controllers[resolved_key] = ChromiumBrowserController(
                viewport_id=viewport_id,
                width=width,
                height=height,
            )
        self._controller_scopes[resolved_key] = {
            "user_id": str(user_id).strip() if user_id is not None and str(user_id).strip() else None,
            "owner_profile_id": (
                str(owner_profile_id).strip()
                if owner_profile_id is not None and str(owner_profile_id).strip()
                else None
            ),
            "bound_ai_id": str(bound_ai_id).strip() if bound_ai_id is not None and str(bound_ai_id).strip() else None,
        }
        return self._controllers[resolved_key]

    def get(
        self,
        viewport_id: str,
        *,
        controller_key: str | None = None,
        user_id: Any = None,
        owner_profile_id: Any = None,
        bound_ai_id: Any = None,
    ) -> ChromiumBrowserController | None:
        """컨트롤러 가져오기.

        Controller lookup is a browser-session authority boundary.  A scoped
        browser session must never silently bind to a raw/global ``viewport_id``
        controller when its scoped key is absent; doing so lets one browser
        session capture/control another visible tab surface.  Raw ``viewport_id``
        lookup is kept only for explicit legacy/unscoped callers such as the
        HTTP fallback endpoints.
        """
        if controller_key:
            return self._controllers.get(controller_key)

        scoped_key = self.build_controller_key(
            viewport_id=viewport_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        controller = self._controllers.get(scoped_key)
        if controller is not None:
            return controller

        has_scope = any(value is not None for value in (user_id, owner_profile_id, bound_ai_id))
        if has_scope:
            return None
        return self._controllers.get(viewport_id)

    def list_viewports(self) -> list[str]:
        """등록된 raw viewport 목록"""
        seen: set[str] = set()
        ordered: list[str] = []
        for controller in self._controllers.values():
            viewport_id = str(getattr(controller, "viewport_id", "")).strip()
            if not viewport_id or viewport_id in seen:
                continue
            seen.add(viewport_id)
            ordered.append(viewport_id)
        return ordered

    def get_connected_viewports(self) -> list[str]:
        """연결된 raw viewport 목록"""
        seen: set[str] = set()
        ordered: list[str] = []
        for controller in self._controllers.values():
            if not controller.is_connected:
                continue
            viewport_id = str(getattr(controller, "viewport_id", "")).strip()
            if not viewport_id or viewport_id in seen:
                continue
            seen.add(viewport_id)
            ordered.append(viewport_id)
        return ordered


    def get_connected_viewport_metadata(self) -> list[dict[str, Any]]:
        """Project host transport separately from observed guest/session availability."""
        rows: list[dict[str, Any]] = []
        for controller_key, controller in self._controllers.items():
            if not controller.is_connected:
                continue
            viewport_id = str(getattr(controller, "viewport_id", "")).strip()
            if not viewport_id:
                continue
            scope = self._controller_scopes.get(controller_key)
            if not isinstance(scope, dict):
                # Legacy/global controllers have no trustworthy scoped identity.
                scope = {}
            rows.append(
                {
                    "viewport_id": viewport_id,
                    **controller.discovery_connection_metadata(),
                    "user_id": scope.get("user_id"),
                    "owner_profile_id": scope.get("owner_profile_id"),
                    "bound_ai_id": scope.get("bound_ai_id"),
                }
            )
        return rows
