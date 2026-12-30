"""
Messenger Channel Management API

Messenger Bridge 채널 CRUD 엔드포인트.
"""

from __future__ import annotations

import logging
from copy import deepcopy
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.services.connector_handlers.messenger.registry import get_adapter_registry
from kait_os_main.services.connector_handlers.messenger_handler import (
    MessengerChannelCleanupError,
    get_messenger_handler,
)
from kait_os_main.services.system.authn import get_current_user
from kait_os_main.tools.handlers.admin.runtime_control import (
    emergency_stop_account_runtime,
    resume_account_messenger_ingress_runtime,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/connectors/messenger")


# ========================================
# Schemas
# ========================================

class CreateChannelRequest(BaseModel):
    """채널 생성 요청"""
    platform: str = Field(..., description="플랫폼 (telegram, slack, discord, kakao_channel, custom)")
    ai_instance_id: UUID = Field(..., description="연결할 AI Instance ID")
    credentials: dict[str, str] = Field(..., description="플랫폼별 인증 정보")
    channel_name: str | None = Field(None, description="채널 이름 (선택)")
    session_type: str = Field("personal", description="세션 타입")
    session_binding_mode: str = Field("auto", description="세션 바인딩 모드(auto/latest/session)")
    bound_session_id: UUID | None = Field(None, description="session 모드에서 사용할 고정 세션 ID")


class ChannelResponse(BaseModel):
    """채널 정보 응답"""
    channel_id: str
    platform: str | None
    ai_instance_id: str | None
    session_type: str | None
    connection_mode: str | None = None
    credential_mode: str | None = None
    session_binding_mode: str | None = None
    bound_session_id: str | None = None
    webhook_url: str | None
    webhook_registered: bool

    manual_setup_required: bool = False
    manual_setup_confirmed: bool = False
    required_header_name: str | None = None
    display_name: str | None
    status: str | None
    status_message: str | None
    created_at: str | None
    updated_at: str | None
    bot_info: dict[str, Any] | None = None


class ChannelListResponse(BaseModel):
    """채널 목록 응답"""
    channels: list[ChannelResponse]
    total: int


class UpdateChannelRoutingRequest(BaseModel):
    """채널 세션 라우팅 업데이트 요청"""

    session_binding_mode: str = Field(..., description="auto/latest/session")
    bound_session_id: UUID | None = Field(None, description="session 모드에서 사용할 고정 세션 ID")


class MessageActionTargetPayload(BaseModel):
    """메시지 액션 대상."""

    chat_id: str = Field(..., description="대상 채팅/채널 ID")
    message_id: str = Field(..., description="대상 메시지 ID")
    thread_id: str | None = Field(None, description="스레드 ID(플랫폼 지원 시)")


class PinMessageActionRequest(BaseModel):
    """메시지 pin/unpin 요청."""

    target: MessageActionTargetPayload
    pinned: bool = Field(True, description="true=pin, false=unpin")
    notify: bool | None = Field(None, description="pin 알림 여부(플랫폼 지원 시)")


class AddReactionActionRequest(BaseModel):
    """메시지 이모지 반응 추가 요청."""

    target: MessageActionTargetPayload
    emoji: str = Field(..., min_length=1, description="추가할 이모지/반응 식별자")


class MessageActionResponse(BaseModel):
    """메신저 메시지 액션 결과."""

    success: bool
    platform: str | None = None
    channel_id: str
    chat_id: str
    message_id: str
    thread_id: str | None = None
    pinned: bool | None = None
    emoji: str | None = None
    error: str | None = None


class MessengerRuntimeStateResponse(BaseModel):
    """메신저 런타임 상태 응답."""

    ingress: dict[str, Any]


class MessengerEmergencyStopRequest(BaseModel):
    """메신저 긴급 중단 요청."""

    pause_messenger_ingress: bool = Field(True, description="내 계정 메신저 인바운드 차단 여부")
    cancel_active_executions: bool = Field(True, description="활성 execution 일괄 취소 여부")
    terminate_computer_use: bool | None = Field(
        None,
        description=(
            "내 계정 Computer Use 세션 종료와 60초 새 시작 차단 여부. "
            "비우면 cancel_active_executions를 따른다(인바운드만 중단하면 건드리지 않음)."
        ),
    )
    reason: str | None = Field(None, description="중단 사유")


def _build_platform_interaction_capability_map() -> dict[str, dict[str, bool]]:
    capability_map: dict[str, dict[str, bool]] = {}
    registry = get_adapter_registry()
    for platform in ("telegram", "slack", "discord", "kakao_channel", "custom"):
        try:
            adapter = registry.get_adapter(platform)
            capabilities = adapter.interaction_capabilities()
        except Exception:
            capability_map[platform] = {"pin": False, "reaction_add": False}
            continue
        capability_map[platform] = {
            "pin": bool(getattr(capabilities, "pin", False)),
            "reaction_add": bool(getattr(capabilities, "reaction_add", False)),
        }
    return capability_map


def _attach_platform_capabilities(platforms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    capability_map = _build_platform_interaction_capability_map()
    enriched: list[dict[str, Any]] = []
    for platform in platforms:
        if not isinstance(platform, dict):
            continue
        item = deepcopy(platform)
        platform_id = str(item.get("id") or "").strip().lower()
        if platform_id:
            item["interaction_capabilities"] = capability_map.get(
                platform_id,
                {"pin": False, "reaction_add": False},
            )
        enriched.append(item)
    return enriched


# ========================================
# Endpoints
# ========================================

@router.get("/channels", response_model=ChannelListResponse)
async def list_messenger_channels(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    사용자의 모든 메신저 채널 조회
    """
    handler = get_messenger_handler()
    channels = await handler.list_channels(db, current_user.user_id)
    
    return ChannelListResponse(
        channels=[ChannelResponse(**c) for c in channels],
        total=len(channels),
    )


@router.post("/channels", response_model=ChannelResponse, status_code=status.HTTP_201_CREATED)
async def create_messenger_channel(
    request: CreateChannelRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    새 메신저 채널 생성
    
    1. 토큰 유효성 검사
    2. 웹훅 URL 생성
    3. 플랫폼에 웹훅 등록
    """
    handler = get_messenger_handler()
    
    try:
        channel = await handler.create_channel(
            db=db,
            user_id=current_user.user_id,
            platform=request.platform,
            ai_instance_id=request.ai_instance_id,
            credentials=request.credentials,
            channel_name=request.channel_name,
            session_type=request.session_type,
            session_binding_mode=request.session_binding_mode,
            bound_session_id=str(request.bound_session_id) if request.bound_session_id else None,
        )
        return ChannelResponse(**channel)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error(f"Failed to create messenger channel: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"채널 생성 실패: {str(e)}",
        )


@router.get("/channels/{channel_id}", response_model=ChannelResponse)
async def get_messenger_channel(
    channel_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    특정 메신저 채널 조회
    """
    handler = get_messenger_handler()
    channel = await handler.get_channel(db, current_user.user_id, channel_id)
    
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Channel not found")
    
    return ChannelResponse(**channel)


@router.post("/channels/{channel_id}/manual-setup-confirm", response_model=ChannelResponse)
async def confirm_messenger_channel_manual_setup(
    channel_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Owner attestation that provider-side manual webhook setup is complete."""
    handler = get_messenger_handler()
    try:
        updated = await handler.confirm_channel_manual_setup(
            db=db,
            user_id=current_user.user_id,
            channel_id=channel_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Channel not found")
    return ChannelResponse(**updated)


@router.put("/channels/{channel_id}/routing", response_model=ChannelResponse)
async def update_messenger_channel_routing(
    channel_id: UUID,
    request: UpdateChannelRoutingRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """메신저 채널의 세션 라우팅 모드/대상 세션을 변경한다."""
    handler = get_messenger_handler()

    try:
        updated = await handler.update_channel_routing(
            db=db,
            user_id=current_user.user_id,
            channel_id=channel_id,
            session_binding_mode=request.session_binding_mode,
            bound_session_id=str(request.bound_session_id) if request.bound_session_id else None,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error("Failed to update messenger channel routing: %s", e, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"채널 라우팅 업데이트 실패: {str(e)}",
        )

    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Channel not found")
    return ChannelResponse(**updated)


@router.post("/channels/{channel_id}/actions/pin", response_model=MessageActionResponse)
async def set_channel_message_pin(
    channel_id: UUID,
    request: PinMessageActionRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """채널 메시지 pin/unpin 액션 실행."""
    handler = get_messenger_handler()
    try:
        result = await handler.set_channel_message_pin(
            db=db,
            user_id=current_user.user_id,
            channel_id=channel_id,
            chat_id=request.target.chat_id,
            message_id=request.target.message_id,
            thread_id=request.target.thread_id,
            pinned=request.pinned,
            notify=request.notify,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error("Failed to set messenger message pin: %s", e, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"메시지 pin 처리 실패: {str(e)}",
        )
    return MessageActionResponse(**result)


@router.post("/channels/{channel_id}/actions/reaction", response_model=MessageActionResponse)
async def add_channel_message_reaction(
    channel_id: UUID,
    request: AddReactionActionRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """채널 메시지 이모지 반응 추가 액션 실행."""
    handler = get_messenger_handler()
    try:
        result = await handler.add_channel_message_reaction(
            db=db,
            user_id=current_user.user_id,
            channel_id=channel_id,
            chat_id=request.target.chat_id,
            message_id=request.target.message_id,
            thread_id=request.target.thread_id,
            emoji=request.emoji,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error("Failed to add messenger message reaction: %s", e, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"메시지 반응 처리 실패: {str(e)}",
        )
    return MessageActionResponse(**result)


@router.get("/runtime/state", response_model=MessengerRuntimeStateResponse)
async def get_messenger_runtime_state(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """메신저 인바운드 런타임 상태 조회."""
    handler = get_messenger_handler()
    ingress = await handler.get_account_effective_ingress_runtime_state(
        db=db,
        user_id=current_user.user_id,
    )
    return MessengerRuntimeStateResponse(ingress=ingress)


@router.post("/runtime/emergency-stop")
async def emergency_stop_messenger_runtime(
    request: MessengerEmergencyStopRequest,
    current_user: User = Depends(get_current_user),
):
    """내 계정 기준 메신저 인바운드/활성 실행을 긴급 중단한다."""
    params: dict[str, Any] = {
        "pause_messenger_ingress": bool(request.pause_messenger_ingress),
        "cancel_active_executions": bool(request.cancel_active_executions),
        "reason": request.reason,
        "source": "messenger_channels_api_account",
    }
    if request.terminate_computer_use is not None:
        params["terminate_computer_use"] = bool(request.terminate_computer_use)
    return await emergency_stop_account_runtime(
        user_id=current_user.user_id,
        params=params,
        context={"current_user": current_user, "user_id": str(current_user.user_id)},
    )


@router.post("/runtime/resume")
async def resume_messenger_runtime(
    current_user: User = Depends(get_current_user),
):
    """내 계정 기준 긴급 중단된 메신저 인바운드를 재개한다."""
    return await resume_account_messenger_ingress_runtime(
        user_id=current_user.user_id,
        params={
            "source": "messenger_channels_api_account",
        },
        context={"current_user": current_user, "user_id": str(current_user.user_id)},
    )


@router.delete("/channels/{channel_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_messenger_channel(
    channel_id: UUID,
    manual_cleanup_confirmed: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    메신저 채널 삭제
    
    1. 플랫폼에서 웹훅 해제
    2. DB에서 레코드 삭제
    """
    handler = get_messenger_handler()
    
    try:
        deleted = await handler.delete_channel(
            db,
            current_user.user_id,
            channel_id,
            manual_cleanup_confirmed=manual_cleanup_confirmed,
        )
    except MessengerChannelCleanupError as exc:
        raise HTTPException(
            status_code=(
                status.HTTP_409_CONFLICT
                if exc.manual_cleanup_required
                else status.HTTP_502_BAD_GATEWAY
            ),
            detail={
                "code": (
                    "messenger_channel_manual_cleanup_required"
                    if exc.manual_cleanup_required
                    else "messenger_channel_cleanup_failed"
                ),
                "platform": exc.platform,
                "stage": exc.stage,
                "message": (
                    "Complete the platform-side cleanup, then retry with manual_cleanup_confirmed=true."
                    if exc.manual_cleanup_required
                    else "Channel credentials were retained so cleanup can be retried safely."
                ),
            },
        ) from exc
    
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Channel not found")


@router.get("/platforms")
async def list_supported_platforms():
    """
    지원하는 플랫폼 목록 조회
    """
    from kait_os_main.connectors.base import MESSENGER_PLATFORMS
    
    # manifest에서 플랫폼 정보 로드
    import json
    from pathlib import Path
    
    # kait_os_main/connectors/native/native-messenger/manifest.json
    manifest_path = Path(__file__).parents[2] / "connectors" / "native" / "native-messenger" / "manifest.json"
    
    try:
        with open(manifest_path, encoding="utf-8") as f:
            manifest = json.load(f)
        platforms = manifest.get("supported_platforms", [])
    except Exception as e:
        logger.warning(f"Failed to load manifest, using fallback: {e}")
        platforms = [
            {
                "id": "telegram",
                "name": "Telegram",
                "auth_fields": [
                    {
                        "key": "credential_mode",
                        "label": "Credential Mode",
                        "type": "select",
                        "options": [
                            {"label": "Manual Input", "value": "manual"},
                            {"label": "Smart (Use Connected Connector Env)", "value": "smart"},
                        ],
                        "default": "manual",
                        "required": True,
                    },
                    {
                        "key": "connection_mode",
                        "label": "Connection Mode",
                        "type": "select",
                        "options": [
                            {"label": "Long Polling (No Public IP)", "value": "polling"},
                            {"label": "Webhook (Requires Public URL)", "value": "webhook"},
                        ],
                        "default": "polling",
                        "required": True,
                    },
                    {
                        "key": "bot_token",
                        "label": "Bot Token",
                        "type": "password",
                        "required": True,
                        "env_candidates": ["TELEGRAM_BOT_TOKEN"],
                    },
                    {
                        "key": "polling_timeout_seconds",
                        "label": "Polling Timeout (s)",
                        "type": "text",
                        "default": "10",
                        "required": False,
                    },
                    {
                        "key": "polling_error_backoff_seconds",
                        "label": "Polling Error Backoff (s)",
                        "type": "text",
                        "default": "1.0",
                        "required": False,
                    },
                    {
                        "key": "polling_conflict_backoff_seconds",
                        "label": "Polling Conflict Backoff (s)",
                        "type": "text",
                        "default": "3.0",
                        "required": False,
                    },
                ]
            },
            {
                "id": "slack",
                "name": "Slack",
                "auth_fields": [
                    {
                        "key": "credential_mode",
                        "label": "Credential Mode",
                        "type": "select",
                        "options": [
                            {"label": "Manual Input", "value": "manual"},
                            {"label": "Smart (Use Connected Connector Env)", "value": "smart"},
                        ],
                        "default": "manual",
                        "required": True,
                    },
                    {
                        "key": "connection_mode",
                        "label": "Connection Mode",
                        "type": "select",
                        "options": [
                            {"label": "Webhook (Events API)", "value": "webhook"},
                            {"label": "Socket Mode (No Public URL)", "value": "socket_mode"},
                        ],
                        "default": "webhook",
                        "required": True,
                    },
                    {
                        "key": "bot_token",
                        "label": "Bot Token",
                        "type": "password",
                        "required": True,
                        "env_candidates": ["SLACK_BOT_TOKEN", "SLACK_TOKEN"],
                    },
                    {
                        "key": "signing_secret",
                        "label": "Signing Secret",
                        "type": "password",
                        "required": False,
                        "env_candidates": ["SLACK_SIGNING_SECRET"],
                    },
                    {
                        "key": "app_token",
                        "label": "App Token",
                        "type": "password",
                        "required": False,
                        "env_candidates": ["SLACK_APP_TOKEN"],
                    },
                ]
            },
            {
                "id": "discord",
                "name": "Discord",
                "auth_fields": [
                    {
                        "key": "credential_mode",
                        "label": "Credential Mode",
                        "type": "select",
                        "options": [
                            {"label": "Manual Input", "value": "manual"},
                            {"label": "Smart (Use Connected Connector Env)", "value": "smart"},
                        ],
                        "default": "manual",
                        "required": True,
                    },
                    {
                        "key": "connection_mode",
                        "label": "Connection Mode",
                        "type": "select",
                        "options": [
                            {"label": "Webhook (Interactions Endpoint)", "value": "webhook"},
                            {"label": "Gateway (Bot Token Direct Receive)", "value": "gateway"},
                        ],
                        "default": "webhook",
                        "required": True,
                    },
                    {
                        "key": "bot_token",
                        "label": "Bot Token",
                        "type": "password",
                        "required": True,
                        "env_candidates": ["DISCORD_BOT_TOKEN", "DISCORD_TOKEN"],
                    },
                    {
                        "key": "public_key",
                        "label": "Public Key",
                        "type": "password",
                        "required": False,
                        "env_candidates": ["DISCORD_PUBLIC_KEY"],
                    },
                    {
                        "key": "application_id",
                        "label": "Application ID",
                        "type": "text",
                        "required": False,
                        "env_candidates": ["DISCORD_APPLICATION_ID"],
                    },
                ]
            },
            {
                "id": "kakao_channel",
                "name": "KakaoTalk Channel",
                "auth_fields": [
                    {
                        "key": "credential_mode",
                        "label": "Credential Mode",
                        "type": "select",
                        "options": [{"label": "Manual Input", "value": "manual"}],
                        "default": "manual",
                        "required": True,
                    },
                    {
                        "key": "connection_mode",
                        "label": "Connection Mode",
                        "type": "select",
                        "options": [{"label": "Webhook", "value": "webhook"}],
                        "default": "webhook",
                        "required": True,
                    },
                    {
                        "key": "webhook_secret",
                        "label": "Webhook Secret",
                        "type": "password",
                        "placeholder": "At least 32 characters",
                        "required": True,
                        "min_length": 32,
                    },
                ],
                "webhook_supported": True,
                "notes": "Requires a public HTTPS EXTERNAL_URL and manual setup in Kakao Chatbot Admin Center.",
            },
            {
                "id": "custom",
                "name": "Custom Webhook",
                "auth_fields": [
                    {
                        "key": "credential_mode",
                        "label": "Credential Mode",
                        "type": "select",
                        "options": [
                            {"label": "Manual Input", "value": "manual"},
                            {"label": "Smart (Use Connected Connector Env)", "value": "smart"},
                        ],
                        "default": "manual",
                        "required": True,
                    },
                    {
                        "key": "connection_mode",
                        "label": "Connection Mode",
                        "type": "select",
                        "options": [{"label": "Webhook", "value": "webhook"}],
                        "default": "webhook",
                        "required": True,
                    },
                    {
                        "key": "webhook_secret",
                        "label": "Webhook Secret",
                        "type": "password",
                        "required": False,
                        "env_candidates": ["CUSTOM_WEBHOOK_SECRET"],
                    }
                ]
            }
        ]
    
    normalized_platforms = [
        platform
        for platform in platforms
        if isinstance(platform, dict)
    ]
    return {"platforms": _attach_platform_capabilities(normalized_platforms)}
