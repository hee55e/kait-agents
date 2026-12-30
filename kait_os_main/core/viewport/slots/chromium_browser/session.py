import asyncio
import logging
from collections.abc import AsyncGenerator
from typing import Any
from contextvars import ContextVar

from kait_os_main.core.viewport.base import BaseViewportSession, ViewportSessionStatus
from kait_os_main.core.viewport.slots.chromium_browser.controller import ChromiumBrowserController, ChromiumBrowserControllerRegistry
from kait_os_main.core.viewport.slots.chromium_browser.identity import (
    _target_id_from_capture_source,
    build_chromium_browser_backend_session_id,
)
from kait_os_main.utils.text_coercion import coerce_optional_text

logger = logging.getLogger(__name__)

# Task-local binding: compound actions cannot follow a concurrently selected guest.
_chromium_action_target: ContextVar[dict[str, Any] | None] = ContextVar("chromium_action_target", default=None)


def _target_id_from_payload(payload: dict[str, Any]) -> str | None:
    target_id = coerce_optional_text(payload.get("target_id") or payload.get("targetId"))
    if target_id:
        return target_id
    capture_source = payload.get("capture_source") if isinstance(payload.get("capture_source"), dict) else payload.get("captureSource")
    return _target_id_from_capture_source(capture_source)


class ChromiumBrowserViewportSession(BaseViewportSession):
    """
    Session adapter for Desktop-attached Chromium browser (desktop shell compatibility bridge).
    Wraps an existing ChromiumBrowserController connection.
    This allows the generic Viewport System (and AI agents) to control
    the Chromium-attached viewport just like a Chromium browser runtime.
    """

    def __init__(self, session_id: str, config: dict[str, Any], **kwargs):
        super().__init__(session_id, config, **kwargs)
        # Use config['viewport_id'] if provided, otherwise default to session_id
        self.viewport_id = config.get("viewport_id", session_id)
        self._controller: ChromiumBrowserController | None = None
        self._registry = ChromiumBrowserControllerRegistry.get_instance()
        self._controller_lifecycle_token = object()

    def bind_action_target(self, request: Any):
        params = dict(getattr(request, "params", {}) or {})
        explicit_target = params.get("target_id") or params.get("targetId")
        target_id = explicit_target or self.state.get("current_target_id")
        generation = getattr(request, "target_generation", None) if explicit_target else self.state.get("target_generation")
        return _chromium_action_target.set({"session_id": self.session_id, "target_id": target_id, "target_generation": generation} if target_id else None)

    def bind_explicit_target(self, target_id: str, target_generation: int) -> Any:
        """Pin enclosed commands to an exact retained tab, including a background one."""
        return _chromium_action_target.set(
            {"session_id": self.session_id, "target_id": target_id, "target_generation": target_generation}
        )

    def reset_action_target(self, token: Any) -> None:
        _chromium_action_target.reset(token)

    def bound_target_is_background(self) -> bool:
        """True while an explicit binding names a tab other than the selected one."""
        bound = _chromium_action_target.get()
        if not bound or bound.get("session_id") != self.session_id:
            return False
        # Unknown selection is treated as background: never adopt an explicit tab as selected.
        return bool(bound.get("target_id")) and bound.get("target_id") != self.state.get("current_target_id")

    def _controller_key(self) -> str:
        return build_chromium_browser_backend_session_id(
            viewport_id=self.viewport_id,
            user_id=self.user_id,
            owner_profile_id=self.owner_profile_id,
            bound_ai_id=self.bound_ai_id,
        )

    @property
    def slot_type(self) -> str:
        return "chromium_browser"

    def _refresh_controller_reference(self) -> None:
        controller = self._controller
        if controller is not None and controller.is_connected:
            return
        refreshed = self._registry.get(
            self.viewport_id,
            controller_key=self._controller_key(),
            user_id=self.user_id,
            owner_profile_id=self.owner_profile_id,
            bound_ai_id=self.bound_ai_id,
        )
        if refreshed is not None:
            self._controller = refreshed

    def _sync_runtime_status(self) -> None:
        if self.status is ViewportSessionStatus.STOPPED:
            return  # A live shared host socket cannot revive a stopped managed session.
        self._refresh_controller_reference()
        if self._controller and self._controller.is_connected:
            self.status = ViewportSessionStatus.RUNNING
        elif self.status not in {ViewportSessionStatus.STOPPED, ViewportSessionStatus.ERROR}:
            self.status = ViewportSessionStatus.PENDING

    def _cache_runtime_state(self, payload: dict[str, Any]) -> None:
        state = dict(self.state)
        state["connected"] = bool(self._controller and self._controller.is_connected)
        observation = payload
        if "current_target_id" in payload:
            # Enumeration owns selection. Missing is unknown; explicit null means
            # no active target, even when other retained guests remain available.
            target_id = coerce_optional_text(payload["current_target_id"])
            targets = payload.get("targets")
            observation = {}
            if target_id and isinstance(targets, list):
                observation = next((
                    item for item in targets
                    if isinstance(item, dict) and _target_id_from_payload(item) == target_id
                ), {})
        else:
            target_id = _target_id_from_payload(payload)
        generation = observation.get("target_generation", observation.get("targetGeneration"))
        valid_generation = type(generation) is int and generation > 0
        no_active_target = "current_target_id" in payload and payload["current_target_id"] is None
        if no_active_target or (target_id and (
            target_id != state.get("current_target_id")
            or (valid_generation and generation != state.get("target_generation"))
        )):
            state.update(current_target_id=None, target_generation=None, current_url=None, current_title=None, is_loading=False)
        if target_id:
            state["current_target_id"] = target_id
        if valid_generation:
            state["target_generation"] = generation
        if isinstance(payload.get("target_control"), dict):
            state["target_control"] = dict(payload["target_control"])
        if observation.get("url") is not None:
            state["current_url"] = observation["url"]
        if observation.get("title") is not None:
            state["current_title"] = observation["title"]
        state["is_loading"] = bool(observation.get("is_loading", observation.get("isLoading", state.get("is_loading", False))))
        self.state = state

    async def start(self):
        """Start session (connect to controller)"""
        # We assume the controller handles the connection.
        # We just get a reference to it.
        self._controller = self._registry.get_or_create(
            self.viewport_id,
            controller_key=self._controller_key(),
            user_id=self.user_id,
            owner_profile_id=self.owner_profile_id,
            bound_ai_id=self.bound_ai_id,
        )
        self._controller_lifecycle_token = object()
        self._controller.note_session_started(self._controller_lifecycle_token)
        self.status = ViewportSessionStatus.PENDING
        self._sync_runtime_status()
        logger.info(f"[ChromiumSession] Started adapter for viewport {self.viewport_id}")

    async def stop(self):
        """Stop session"""
        from kait_os_main.services.browser.form_controls import close_session_upload_files
        from kait_os_main.services.browser.video_recording import close_session_video_recording

        await close_session_video_recording(self)
        close_session_upload_files(self)
        self.status = ViewportSessionStatus.STOPPED
        if self._controller is not None:
            self._controller.note_session_stopped(self._controller_lifecycle_token)
        # We do NOT disconnect the controller here, as it might be shared
        # or managed by the frontend lifecycle.
        self._controller = None

    def get_state_snapshot(self) -> dict[str, Any]:
        """Get current state snapshot"""
        # Note: BaseViewportSession might expect synchronous return or cached state
        # But this method is usually just for listing sessions.
        self._sync_runtime_status()
        state = dict(self.state)
        state["connected"] = bool(self._controller and self._controller.is_connected)
        if state["connected"] and self._controller.discovery_connection_metadata()["status"] in {"stopped", "no_browser_targets"}:
            state["connected"] = False

        return {
            "session_id": self.session_id,
            "slot_type": self.slot_type,
            "status": self.status.value,
            "user_id": str(self.user_id) if self.user_id else None,
            "owner_profile_id": self.owner_profile_id,
            "bound_ai_id": self.bound_ai_id,
            "state": state,
            "config": self.config,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    @staticmethod
    def _parse_key_combination(keys: Any) -> tuple[str, list[str]]:
        raw = str(keys or "").strip()
        if not raw:
            return "", []

        tokens = [token.strip() for token in raw.replace("-", "+").split("+") if token.strip()]
        if not tokens:
            return "", []

        if len(tokens) == 1:
            return tokens[0], []

        modifier_map = {
            "ctrl": "Control",
            "control": "Control",
            "cmd": "Meta",
            "command": "Meta",
            "meta": "Meta",
            "shift": "Shift",
            "alt": "Alt",
            "option": "Alt",
        }
        *raw_modifiers, key = tokens
        modifiers: list[str] = []
        for modifier in raw_modifiers:
            normalized = modifier_map.get(modifier.lower(), modifier)
            if normalized not in modifiers:
                modifiers.append(normalized)
        return key, modifiers


    async def _handle_storage_action(self, params: dict[str, Any]) -> dict[str, Any]:
        area = str(params.get("area") or params.get("storage") or params.get("type") or "localStorage")
        kind = str(params.get("kind") or "get").lower()
        if area in {"cookie", "cookies"}:
            if kind in {"get", "list"}:
                script = "document.cookie"
            elif kind == "set":
                name = str(params.get("name") or params.get("key") or "")
                value = str(params.get("value") or "")
                if not name:
                    return {"success": False, "error": "cookie set requires name/key"}
                script = f"document.cookie = {name + '=' + value!r}; true"
            elif kind in {"delete", "clear"}:
                name = params.get("name") or params.get("key")
                if name:
                    script = f"document.cookie = {str(name)!r} + '=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/'; true"
                else:
                    script = "document.cookie.split(';').forEach(c => document.cookie = c.replace(/^ +/, '').replace(/=.*/, '=;expires=' + new Date(0).toUTCString() + ';path=/')); true"
            else:
                return {"success": False, "error": "cookie storage kind must be get, set, delete, or clear"}
            return await self._controller.execute_script(script)
        storage_name = "sessionStorage" if area.lower() in {"session", "sessionstorage", "session_storage"} else "localStorage"
        key = params.get("key")
        value = params.get("value")
        import json as _json
        if kind in {"get", "list"}:
            script = f"(() => {{ const s = window[{_json.dumps(storage_name)}]; const k = {_json.dumps(key)}; return k == null ? Object.fromEntries(Object.entries(s)) : s.getItem(String(k)); }})()"
        elif kind == "set":
            if key is None:
                return {"success": False, "error": "storage set requires key"}
            script = f"(() => {{ window[{_json.dumps(storage_name)}].setItem({_json.dumps(str(key))}, {_json.dumps('' if value is None else str(value))}); return true; }})()"
        elif kind == "delete":
            if key is None:
                return {"success": False, "error": "storage delete requires key"}
            script = f"(() => {{ window[{_json.dumps(storage_name)}].removeItem({_json.dumps(str(key))}); return true; }})()"
        elif kind == "clear":
            script = f"(() => {{ window[{_json.dumps(storage_name)}].clear(); return true; }})()"
        else:
            return {"success": False, "error": "storage kind must be get, set, delete, or clear"}
        return await self._controller.execute_script(script)

    async def handle_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """Handle action by delegating to controller"""
        if self.status is ViewportSessionStatus.STOPPED:
            return {"success": False, "error": "Browser session not running"}
        # Refresh controller reference just in case
        if not self._controller:
            self._controller = self._registry.get(
                self.viewport_id,
                controller_key=self._controller_key(),
                user_id=self.user_id,
                owner_profile_id=self.owner_profile_id,
                bound_ai_id=self.bound_ai_id,
            )
        self._sync_runtime_status()

        if not self._controller or not self._controller.is_connected:
            self._controller = self._registry.get(
                self.viewport_id,
                controller_key=self._controller_key(),
                user_id=self.user_id,
                owner_profile_id=self.owner_profile_id,
                bound_ai_id=self.bound_ai_id,
            )
            self._sync_runtime_status()

        if not self._controller or not self._controller.is_connected:
            return {"success": False, "error": f"Viewport {self.viewport_id} is not connected"}

        # Retained targets use one exact session/controller; preserve the target envelope
        # for every sub-command instead of dropping it in positional compatibility methods.
        bound = _chromium_action_target.get()
        if bound and bound.get("session_id") != self.session_id:
            bound = None
        explicit_target = params.get("target_id") or params.get("targetId")
        if action in {"tab_new", "tab_select", "tab_close", "list_targets", "automation_features", "execute", "frame_execute"} or explicit_target or bound or self.state.get("target_generation"):
            target_params = dict(params)
            if bound and action not in {"tab_new", "tab_select", "tab_close", "list_targets"}:
                if not explicit_target:
                    target_params.setdefault("target_id", bound.get("target_id"))
                if not explicit_target or explicit_target == bound.get("target_id"):
                    target_params.setdefault("target_generation", bound.get("target_generation"))
            elif not explicit_target and action not in {"tab_new", "tab_select", "tab_close", "list_targets", "get_state"}:
                target_params.setdefault("target_id", self.state.get("current_target_id"))
                target_params.setdefault("target_generation", self.state.get("target_generation"))
            result = await self._controller.raw_browser_command(action, target_params)
            if result.get("success") and not result.get("discovery_observation_stale"):
                if action == "tab_close":
                    closed_target = result.get("target_id") or target_params.get("target_id")
                    closed_generation = target_params.get("target_generation")
                    if closed_target == self.state.get("current_target_id") and (
                        self.state.get("target_generation") in {None, closed_generation}
                    ):
                        self._cache_runtime_state({"current_target_id": None})
                elif not result.get("background_target"):
                    # Desktop reports a command on a non-selected (background) tab; that tab's
                    # page state must never become the selected tab's state.
                    self._cache_runtime_state(result)
            return result

        if params.get("frame") is not None:
            # Frame input needs the exact-target Desktop bridge; never let it land on the top document.
            return {
                "success": False,
                "error_code": "browser_frame_unsupported",
                "error": "This desktop build cannot route input into frames; update KAIT Desktop",
                "side_effect_started": False,
            }

        # Map generic actions to controller methods
        try:
            if action == "navigate":
                return await self._controller.navigate(params.get("url"))
            elif action == "click":
                expected_target = params.get("target") or params.get("expectedTarget")
                options = {key: value for key, value in dict(params or {}).items() if key not in {"x", "y", "button", "expectedTarget"}}
                if isinstance(expected_target, dict):
                    if options:
                        return await self._controller.click(params.get("x"), params.get("y"), params.get("button", "left"), expected_target, options)
                    return await self._controller.click(params.get("x"), params.get("y"), params.get("button", "left"), expected_target)
                if options:
                    return await self._controller.click(params.get("x"), params.get("y"), params.get("button", "left"), options=options)
                return await self._controller.click(params.get("x"), params.get("y"), params.get("button", "left"))
            elif action == "double_click":
                expected_target = params.get("target") or params.get("expectedTarget")
                options = {key: value for key, value in dict(params or {}).items() if key not in {"x", "y", "expectedTarget"}}
                if isinstance(expected_target, dict):
                    if options:
                        return await self._controller.double_click(params.get("x"), params.get("y"), expected_target, options)
                    return await self._controller.double_click(params.get("x"), params.get("y"), expected_target)
                if options:
                    return await self._controller.double_click(params.get("x"), params.get("y"), options=options)
                return await self._controller.double_click(params.get("x"), params.get("y"))
            elif action == "type":
                return await self._controller.type_text(params.get("text"))
            elif action == "key":
                key = params.get("key")
                modifiers = params.get("modifiers") or []
                repeat = params.get("repeat") or 1
                return await self._controller.press_key(key, modifiers, repeat)
            elif action == "key_combination":
                key, modifiers = self._parse_key_combination(params.get("keys"))
                if not key:
                    return {"success": False, "error": "Invalid key_combination: missing keys"}
                return await self._controller.press_key(key, modifiers, 1)
            elif action == "screenshot":
                result = await self._controller.screenshot(params)
                if result.get("success"):
                    self._cache_runtime_state(result)
                return result

            elif action == "overview":
                result = await self._controller.overview(params)
                if result.get("success"):
                    self._cache_runtime_state(result)
                return result
            elif action == "scroll":
                delta_x = params.get("deltaX", params.get("x", 0))
                delta_y = params.get("deltaY", params.get("y", 0))
                return await self._controller.scroll(delta_x, delta_y)
            elif action == "dialog_accept":
                return await self._controller.dialog_accept(params)
            elif action == "dialog_dismiss":
                return await self._controller.dialog_dismiss(params)
            elif action == "set_viewport_profile":
                return await self._controller.set_viewport_profile(params.get("viewport_profile") if isinstance(params.get("viewport_profile"), dict) else params)
            elif action in {"mousemove", "mousedown", "mouseup", "mousewheel", "keydown", "keyup", "drag_and_drop", "network", "record", "click_and_collect_download", "upload"}:
                result = await self._controller.raw_browser_command(action, params)
                if result.get("success") and action in {"mousemove", "mousedown", "mouseup"}:
                    state = dict(getattr(self, "state", {}) or {})
                    state["mouse_position"] = {"x": params.get("x", 0), "y": params.get("y", 0)}
                    self.state = state
                return result
            elif action == "storage":
                return await self._handle_storage_action(params)
            elif action in {"back", "go_back"}:
                return await self._controller.go_back()
            elif action in {"forward", "go_forward"}:
                return await self._controller.go_forward()
            elif action == "reload":
                return await self._controller.reload()
            elif action == "get_state":
                result = await self._controller.get_state()
                if result.get("success"):
                    self._cache_runtime_state(result)
                return result
            else:
                # Provide a generic execute command if needed
                if action == "execute":
                    return await self._controller.execute_script(params.get("script"))
                return {"success": False, "error": f"Unknown action: {action}"}

        except Exception as e:
            logger.error(f"[ChromiumSession] Action failed: {e}")
            return {"success": False, "error": str(e)}

    async def stream_updates(self) -> AsyncGenerator[dict[str, Any], None]:
        """Stream updates from controller"""
        if not self._controller:
            self._controller = self._registry.get_or_create(
                self.viewport_id,
                controller_key=self._controller_key(),
                user_id=self.user_id,
                owner_profile_id=self.owner_profile_id,
                bound_ai_id=self.bound_ai_id,
            )

        queue = asyncio.Queue()

        def listener(event):
            queue.put_nowait(event)

        listener_controller = self._controller
        listener_controller.add_event_listener(listener)

        try:
            while True:
                self._sync_runtime_status()
                if self.status in {ViewportSessionStatus.STOPPED, ViewportSessionStatus.ERROR}:
                    break
                if self.status != ViewportSessionStatus.RUNNING:
                    await asyncio.sleep(0.2)
                    continue
                try:
                    # Wait for event or check connection
                    event = await asyncio.wait_for(queue.get(), timeout=2.0)
                    yield event
                except TimeoutError:
                    if self._controller is None or not self._controller.is_connected:
                        self._sync_runtime_status()
                        yield {"type": "error", "message": "Disconnected"}
                        # Don't break immediately, maybe it reconnects?
                        # But session status should probably update.
                        pass
                    # Keep alive
                    yield {"type": "ping"}
        finally:
            listener_controller.remove_event_listener(listener)
