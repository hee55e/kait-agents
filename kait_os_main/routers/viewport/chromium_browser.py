"""
Chromium Browser Control Router

Desktop-attached Chromium surface와 Python 백엔드 간의 control bridge를 담당합니다.
Chromium runtime을 canonical browser owner로 유지하면서 desktop shell compat transport를 연결합니다.

Endpoints:
- WS /chromium-browser/{viewport_id}/control - 브라우저 제어 WebSocket
- GET /chromium-browser/viewports - 등록된 viewport 목록
"""

import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from kait_os_main.core.viewport.slots.chromium_browser.controller import (
    ChromiumBrowserControllerRegistry,
)
from kait_os_main.core.viewport.slots.chromium_browser.identity import (
    build_chromium_browser_backend_session_id,
)
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.db_models.user import User
from kait_os_main.routers.dependencies import require_admin
from kait_os_main.services.browser.live_view import (
    LIVE_FRAME_EVENT,
    build_live_frame_stream_event,
    normalize_live_frame,
)
from kait_os_main.services.system.authn import (
    WebSocketAuthError,
    get_current_active_user,
    require_websocket_auth,
)

logger = logging.getLogger(__name__)

router = APIRouter()


# ==================== Response Models ====================


class ViewportListResponse(BaseModel):
    """등록된 viewport 목록"""

    viewports: list[str]
    connected: list[str]


class CommandRequest(BaseModel):
    """브라우저 명령 요청 (HTTP용)"""

    command_type: str
    params: dict[str, Any] = {}


class CommandResponse(BaseModel):
    """브라우저 명령 응답"""

    success: bool
    data: dict[str, Any] = {}
    error: str | None = None


# ==================== WebSocket 연결 관리 ====================

# WebSocket 연결 저장소
_ws_connections: dict[str, WebSocket] = {}


def _controller_scope_key(
    *,
    viewport_id: str,
    user_id: str | UUID | None,
    owner_profile_id: str | None,
    bound_ai_id: str | None,
) -> str:
    return build_chromium_browser_backend_session_id(
        viewport_id=viewport_id,
        user_id=user_id,
        owner_profile_id=owner_profile_id,
        bound_ai_id=bound_ai_id,
    )


def _parse_scope_uuid(value: str | None, *, field_name: str) -> UUID | None:
    normalized = str(value or "").strip()
    if not normalized:
        return None
    try:
        return UUID(normalized)
    except ValueError as exc:
        raise ValueError(f"Invalid {field_name}") from exc


async def _resolve_authenticated_control_scope(
    *,
    user_id: UUID,
    owner_profile_id: str | None,
    bound_ai_id: str | None,
) -> tuple[str, str | None]:
    owner_id = _parse_scope_uuid(owner_profile_id, field_name="owner_profile_id") or user_id
    bound_id = _parse_scope_uuid(bound_ai_id, field_name="bound_ai_id")
    ai_ids = {
        candidate
        for candidate in (owner_id, bound_id)
        if candidate is not None and candidate != user_id
    }

    if ai_ids:
        async with AsyncSessionLocal() as db:
            for ai_id in ai_ids:
                owned_ai = await crud_cognitive_architecture.get_ai_instance(
                    db,
                    ai_instance_id=ai_id,
                    user_id=user_id,
                )
                if owned_ai is None:
                    raise PermissionError("Viewport AI scope is not owned by the authenticated user")

    return str(owner_id), str(bound_id) if bound_id is not None else None


async def _get_authenticated_controller(
    *,
    viewport_id: str,
    current_user: User,
    owner_profile_id: str | None,
    bound_ai_id: str | None,
):
    try:
        resolved_owner_id, resolved_bound_ai_id = await _resolve_authenticated_control_scope(
            user_id=current_user.user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
    except (ValueError, PermissionError) as exc:
        raise HTTPException(status_code=403, detail="Viewport scope is not authorized") from exc

    controller_key = _controller_scope_key(
        viewport_id=viewport_id,
        user_id=current_user.user_id,
        owner_profile_id=resolved_owner_id,
        bound_ai_id=resolved_bound_ai_id,
    )
    controller = ChromiumBrowserControllerRegistry.get_instance().get(
        viewport_id,
        controller_key=controller_key,
    )
    if not controller or not controller.is_connected:
        raise HTTPException(status_code=404, detail=f"Viewport not connected: {viewport_id}")
    return controller


async def _relay_live_frame(
    *,
    viewport_id: str,
    session_id: str,
    payload: Any,
    user_id: str | UUID | None,
    owner_profile_id: str | None,
    bound_ai_id: str | None,
) -> None:
    """Publish one owner-visible browser frame onto the viewport session stream.

    Best-effort by design: a dropped frame must never break browser control, because the
    control socket is what the owner's taps depend on.
    """

    frame = normalize_live_frame(payload)
    if frame is None:
        return
    try:
        from kait_os_main.routers.viewport.session import get_session_manager

        manager = get_session_manager()
        await manager.push_session_events(
            session_id=session_id,
            events=[build_live_frame_stream_event(viewport_id=viewport_id, frame=frame)],
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
    except Exception as exc:
        logger.debug("[ViewportController WS] Live frame relay failed(viewport_id=%s): %s", viewport_id, exc)


# ==================== Endpoints ====================


@router.get("/chromium-browser/viewports", response_model=ViewportListResponse)
async def list_viewports(current_user: User = Depends(require_admin)):
    """관리자용 Chromium viewport 진단 목록."""
    _ = current_user
    registry = ChromiumBrowserControllerRegistry.get_instance()
    return ViewportListResponse(
        viewports=registry.list_viewports(),
        connected=registry.get_connected_viewports(),
    )


@router.websocket("/chromium-browser/{viewport_id}/control")
async def browser_control_websocket(websocket: WebSocket, viewport_id: str):
    """
    브라우저 제어 WebSocket

    Desktop shell renderer가 연결하면:
    1. 컨트롤러에 연결 등록
    2. AI 명령을 프론트엔드로 전달
    3. 프론트엔드 응답을 컨트롤러로 전달
    """
    await websocket.accept()

    try:
        current_user = await require_websocket_auth(websocket)
    except WebSocketDisconnect:
        return
    except WebSocketAuthError:
        await websocket.close(code=4401, reason="authentication_failed")
        return

    requested_owner_profile_id = websocket.query_params.get("owner_id") or websocket.query_params.get(
        "owner_profile_id"
    )
    requested_bound_ai_id = websocket.query_params.get("bound_ai_id")
    try:
        owner_profile_id, bound_ai_id = await _resolve_authenticated_control_scope(
            user_id=current_user.user_id,
            owner_profile_id=requested_owner_profile_id,
            bound_ai_id=requested_bound_ai_id,
        )
    except (ValueError, PermissionError) as exc:
        await websocket.send_json(
            {
                "type": "error",
                "viewport_id": viewport_id,
                "error": "viewport_scope_forbidden",
            }
        )
        await websocket.close(code=4403, reason="viewport_scope_forbidden")
        logger.warning("[ViewportController WS] Rejected scope(viewport_id=%s): %s", viewport_id, exc)
        return

    target_user_id = current_user.user_id
    controller_key = _controller_scope_key(
        viewport_id=viewport_id,
        user_id=target_user_id,
        owner_profile_id=owner_profile_id,
        bound_ai_id=bound_ai_id,
    )
    if controller_key in _ws_connections:
        await websocket.send_json(
            {
                "type": "error",
                "viewport_id": viewport_id,
                "error": "viewport_control_already_connected",
            }
        )
        await websocket.close(code=4409, reason="viewport_control_already_connected")
        return

    logger.info("[ViewportController WS] Authenticated connection: %s", viewport_id)
    logger.info(
        "[ViewportController WS] Scope registration request(viewport_id=%s, user_id=%s, owner_profile_id=%s, bound_ai_id=%s, controller_key=%s)",
        viewport_id,
        str(target_user_id) if target_user_id else None,
        owner_profile_id,
        bound_ai_id,
        controller_key,
    )

    # 레지스트리에서 컨트롤러 가져오기/생성
    registry = ChromiumBrowserControllerRegistry.get_instance()
    controller = registry.get_or_create(
        viewport_id,
        controller_key=controller_key,
        user_id=target_user_id,
        owner_profile_id=owner_profile_id,
        bound_ai_id=bound_ai_id,
    )

    # WebSocket 연결 저장
    _ws_connections[controller_key] = websocket

    # 전송 콜백 설정
    async def send_callback(command: dict[str, Any]):
        await websocket.send_json(command)

    controller.set_send_callback(send_callback)

    # AUTO-REGISTER SESSION via Core Manager
    try:
        from kait_os_main.routers.viewport.session import get_session_manager

        manager = get_session_manager()

        await manager.ensure_active_session(
            viewport_id=viewport_id,
            slot_type="chromium_browser",
            user_id=target_user_id,
            session_id=None,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
    except Exception as e:
        logger.error(
            "[ViewportController] Failed to ensure session(viewport_id=%s, user_id=%s, owner_profile_id=%s, bound_ai_id=%s, controller_key=%s): %s",
            viewport_id,
            str(target_user_id) if target_user_id else None,
            owner_profile_id,
            bound_ai_id,
            controller_key,
            e,
            exc_info=True,
        )
        await websocket.send_json(
            {
                "type": "error",
                "viewport_id": viewport_id,
                "error": "viewport_session_registration_failed",
            }
        )
        await websocket.close(code=1011, reason="viewport_session_registration_failed")
        controller.disconnect()
        _ws_connections.pop(controller_key, None)
        return

    try:
        # 연결 성공 알림
        await websocket.send_json(
            {
                "type": "connected",
                "viewport_id": viewport_id,
                "message": "Chromium browser control connected",
            }
        )

        # 메시지 수신 루프
        while True:
            data = await websocket.receive_json()
            message_type = data.get("type", "response")

            if message_type == "response":
                # AI 명령에 대한 응답
                controller.handle_response(data)

            elif message_type == "event":
                # 프론트엔드에서 발생한 이벤트 (네비게이션 등)
                event_name = data.get("event")
                event_data = data.get("data", {})
                logger.debug(f"[ViewportController WS] Event: {event_name} - {event_data}")

                # Notify controller (for listeners)
                controller.handle_event(data)

                # A live screen frame is relayed to the session stream so another surface
                # (a phone) can watch and act on the same browser. The socket's own scope
                # check already decided who may speak here; this adds no new authority.
                if event_name == LIVE_FRAME_EVENT:
                    await _relay_live_frame(
                        viewport_id=viewport_id,
                        session_id=controller_key,
                        payload=event_data,
                        user_id=target_user_id,
                        owner_profile_id=owner_profile_id,
                        bound_ai_id=bound_ai_id,
                    )

            elif message_type == "ping":
                # Keep-alive
                await websocket.send_json({"type": "pong"})

    except WebSocketDisconnect:
        logger.info(f"[ViewportController WS] Disconnected: {viewport_id}")
    except Exception as e:
        logger.error(f"[ViewportController WS] Error: {e}")
    finally:
        # Only the registered socket may tear down this scoped controller channel.
        if _ws_connections.get(controller_key) is websocket:
            controller.disconnect()
            _ws_connections.pop(controller_key, None)


# ==================== HTTP Endpoints (대체 방식) ====================


@router.post("/chromium-browser/{viewport_id}/screenshot", response_model=CommandResponse)
async def take_screenshot(
    viewport_id: str,
    owner_profile_id: str | None = None,
    bound_ai_id: str | None = None,
    current_user: User = Depends(get_current_active_user),
):
    """인증된 scope의 스크린샷 캡처 HTTP 폴백."""
    controller = await _get_authenticated_controller(
        viewport_id=viewport_id,
        current_user=current_user,
        owner_profile_id=owner_profile_id,
        bound_ai_id=bound_ai_id,
    )

    result = await controller.screenshot()
    return CommandResponse(
        success=result.get("success", False),
        data=result,
        error=result.get("error"),
    )


@router.post("/chromium-browser/{viewport_id}/click", response_model=CommandResponse)
async def click(
    viewport_id: str,
    x: int,
    y: int,
    button: str = "left",
    owner_profile_id: str | None = None,
    bound_ai_id: str | None = None,
    current_user: User = Depends(get_current_active_user),
):
    """인증된 scope의 클릭 HTTP 폴백."""
    controller = await _get_authenticated_controller(
        viewport_id=viewport_id,
        current_user=current_user,
        owner_profile_id=owner_profile_id,
        bound_ai_id=bound_ai_id,
    )

    result = await controller.click(x, y, button)
    return CommandResponse(
        success=result.get("success", False),
        error=result.get("error"),
    )


@router.post("/chromium-browser/{viewport_id}/type", response_model=CommandResponse)
async def type_text(
    viewport_id: str,
    text: str,
    owner_profile_id: str | None = None,
    bound_ai_id: str | None = None,
    current_user: User = Depends(get_current_active_user),
):
    """인증된 scope의 텍스트 입력 HTTP 폴백."""
    controller = await _get_authenticated_controller(
        viewport_id=viewport_id,
        current_user=current_user,
        owner_profile_id=owner_profile_id,
        bound_ai_id=bound_ai_id,
    )

    result = await controller.type_text(text)
    return CommandResponse(
        success=result.get("success", False),
        error=result.get("error"),
    )


@router.post("/chromium-browser/{viewport_id}/navigate", response_model=CommandResponse)
async def navigate(
    viewport_id: str,
    url: str,
    owner_profile_id: str | None = None,
    bound_ai_id: str | None = None,
    current_user: User = Depends(get_current_active_user),
):
    """인증된 scope의 URL 이동 HTTP 폴백."""
    controller = await _get_authenticated_controller(
        viewport_id=viewport_id,
        current_user=current_user,
        owner_profile_id=owner_profile_id,
        bound_ai_id=bound_ai_id,
    )

    result = await controller.navigate(url)
    return CommandResponse(
        success=result.get("success", False),
        error=result.get("error"),
    )


@router.post("/chromium-browser/{viewport_id}/live-view", response_model=CommandResponse)
async def set_live_view(
    viewport_id: str,
    enabled: bool = True,
    owner_profile_id: str | None = None,
    bound_ai_id: str | None = None,
    current_user: User = Depends(get_current_active_user),
):
    """Ask the owner's browser to share (or stop sharing) its screen with another surface.

    This is the switch a phone flips before it can watch. It carries no new authority: it
    resolves the same authenticated controller as every other command here, and the
    renderer it reaches only captures a screen the owner already owns.
    """
    controller = await _get_authenticated_controller(
        viewport_id=viewport_id,
        current_user=current_user,
        owner_profile_id=owner_profile_id,
        bound_ai_id=bound_ai_id,
    )

    result = await controller.raw_browser_command("live_view_set", {"enabled": bool(enabled)})
    return CommandResponse(
        success=result.get("success", False),
        data=result,
        error=result.get("error"),
    )


@router.get("/chromium-browser/{viewport_id}/state", response_model=CommandResponse)
async def get_state(
    viewport_id: str,
    owner_profile_id: str | None = None,
    bound_ai_id: str | None = None,
    current_user: User = Depends(get_current_active_user),
):
    """인증된 scope의 현재 상태 조회 HTTP 폴백."""
    controller = await _get_authenticated_controller(
        viewport_id=viewport_id,
        current_user=current_user,
        owner_profile_id=owner_profile_id,
        bound_ai_id=bound_ai_id,
    )

    result = await controller.get_state()
    return CommandResponse(
        success=result.get("success", False),
        data=result,
        error=result.get("error"),
    )
