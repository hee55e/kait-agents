"""
Viewport Router - Universal Viewport System REST + SSE API

모든 viewport slot 타입에 대한 통합 API를 제공합니다.
각 slot 타입(terminal, browser, code, preview 등)은 동일한 인터페이스로 접근됩니다.

Endpoints:
- GET  /viewport/slots                    - 사용 가능한 slot 타입 목록
- POST /viewport/sessions                 - 새 viewport 세션 생성
- GET  /viewport/sessions                 - 사용자 세션 목록
- GET  /viewport/sessions/{id}            - 세션 상태 조회
- DELETE /viewport/sessions/{id}          - 세션 종료
- POST /viewport/sessions/{id}/action     - 세션 액션 실행
- GET  /viewport/sessions/{id}/stream     - SSE 이벤트 스트림

이 라우터는 기존 서비스들과 통합됩니다:
- Terminal: services/terminal/TerminalRuntimeService 위임
- Browser: canonical Chromium-attached browser slot via browser authority/session bridge
"""

import asyncio
import inspect
import logging
import secrets
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from kait_os_main.core.config import Config
from kait_os_main.contracts.browser import (
    BrowserActionRequest,
    BrowserExtractKind,
    BrowserPolicyContract,
    BrowserSnapshotOptions,
    canonicalize_visible_browser_slot_type,
)
from kait_os_main.core.viewport import ViewportSessionManager, ViewportSlotRegistry
from kait_os_main.core.viewport.manager import (
    RemoteViewportOwnerRoutingError,
    VIEWPORT_OWNER_INSTANCE_HEADER,
    resolve_local_viewport_owner_routing_metadata,
    serialize_viewport_session_summary,
)
from kait_os_main.core.common.enums import SSEEventType
from kait_os_main.db_models.database import get_db
from kait_os_main.core.runtime.service_ports import load_filesystem_config
from kait_os_main.db_models.shell_command_state import ShellCommandState
from kait_os_main.services.system.authn import WebSocketAuthError, require_websocket_auth
from kait_os_main.utils.sse_helper import sse

logger = logging.getLogger(__name__)
_SYSTEM_USER_ID = UUID("00000000-0000-0000-0000-000000000000")
_SHELL_COMMAND_FINAL_STATUSES = {"done", "failed", "timeout", "terminated", "lost", "not_found"}

PayloadDict = dict[str, object]

router = APIRouter(prefix="/viewport")


def _coerce_aware_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _timestamp(value: datetime | None) -> float | None:
    normalized = _coerce_aware_utc(value)
    if normalized is None:
        return None
    return normalized.timestamp()


def _summarize_shell_command_status(row: ShellCommandState, now: datetime) -> tuple[str, bool]:
    raw_status = str(row.status or "pending").strip().lower() or "pending"
    if raw_status in _SHELL_COMMAND_FINAL_STATUSES:
        return raw_status, False
    lease_expires_at = _coerce_aware_utc(row.lease_expires_at)
    lease_stale = lease_expires_at is None or lease_expires_at <= now
    return ("stale" if lease_stale else raw_status), lease_stale


# ==================== Request/Response Models ====================


class SlotInfoResponse(BaseModel):
    """Slot 타입 정보"""

    slot_type: str
    title: str
    icon: str
    description: str
    capabilities: PayloadDict
    actions: PayloadDict


class SlotListResponse(BaseModel):
    """사용 가능한 slot 목록"""

    slots: list[SlotInfoResponse]
    count: int


class SessionCreateRequest(BaseModel):
    """세션 생성 요청"""

    slot_type: str = Field(..., description="Slot type (terminal, browser, chromium_browser, browser_use, code, preview)")
    config: PayloadDict = Field(default_factory=dict, description="Slot-specific configuration")
    session_id: str | None = Field(
        default=None,
        description="Explicit backend session ID. Required when the caller owns the canonical viewport identity.",
    )
    owner_profile_id: str | None = Field(
        default=None,
        description="Viewport owner profile (AI instance UUID or user UUID). When omitted, current user is used.",
    )
    owner_id: str | None = Field(
        default=None,
        description="Alias of owner_profile_id used by owner-scoped viewport routing.",
    )
    bound_ai_id: str | None = Field(
        default=None,
        description="Bound AI instance UUID for isolated viewport routing.",
    )


class SessionCreateResponse(BaseModel):
    """세션 생성 응답"""

    success: bool = True
    session_id: str
    slot_type: str
    status: str
    stream_url: str
    config: PayloadDict
    owner_id: str | None = None
    user_id: str | None = None
    owner_profile_id: str | None = None
    bound_ai_id: str | None = None
    browser_workspace_id: str | None = None
    created: bool = True
    creation_disposition: str = "created"
    creation_identity_version: int = 1
    spatial_mode: str | None = None
    authority_profile: str | None = None
    authority_owner_kind: str | None = None
    semantic_owner_id: str | None = None
    operator_ai_id: str | None = None
    handoff_policy: str | None = None
    interrupt_policy: str | None = None
    message: str = "Session created successfully"


class SessionInfoResponse(BaseModel):
    """세션 정보"""

    session_id: str
    slot_type: str
    status: str
    state: PayloadDict
    config: PayloadDict
    owner_id: str | None = None
    user_id: str | None = None
    owner_profile_id: str | None = None
    bound_ai_id: str | None = None
    browser_workspace_id: str | None = None
    spatial_mode: str | None = None
    authority_profile: str | None = None
    authority_owner_kind: str | None = None
    semantic_owner_id: str | None = None
    operator_ai_id: str | None = None
    handoff_policy: str | None = None
    interrupt_policy: str | None = None
    created_at: str | None = None


class SessionListResponse(BaseModel):
    """사용자 세션 목록"""

    sessions: list[SessionInfoResponse]
    count: int


class SessionActionRequest(BaseModel):
    """세션 액션 요청"""

    action: str = Field(..., description="Action name (slot-specific)")
    params: PayloadDict = Field(default_factory=dict, description="Action parameters")


class SessionActionResponse(BaseModel):
    """세션 액션 응답"""

    success: bool
    action: str
    result: PayloadDict = Field(default_factory=dict)
    error: str | None = None


class SessionBrowserOperationRequest(BaseModel):
    """Internal exact-owner browser authority operation request."""

    operation: str
    payload: PayloadDict = Field(default_factory=dict)
    policy: PayloadDict = Field(default_factory=dict)
    operator_ai_id: str | None = None


class TerminalSessionSummary(BaseModel):
    """Viewport terminal 세션 요약"""

    session_id: str
    owner_profile_id: str | None = None
    bound_ai_id: str | None = None
    terminal_id: str | None = None
    viewport_status: str
    runtime_status: str | None = None
    is_alive: bool | None = None
    connected_clients: int | None = None
    shell: str | None = None
    cwd: str | None = None
    cols: int | None = None
    rows: int | None = None
    exit_code: int | None = None
    created_at: str | None = None
    updated_at: str | None = None
    last_activity: float | None = None


class RuntimeOrphanSummary(BaseModel):
    """Viewport 연결이 없는 runtime 터미널 요약"""

    terminal_id: str
    runtime_status: str | None = None
    is_alive: bool | None = None
    connected_clients: int | None = None
    shell: str | None = None
    cwd: str | None = None
    cols: int | None = None
    rows: int | None = None
    exit_code: int | None = None
    last_activity: float | None = None


class ShellCommandSummary(BaseModel):
    """Background shell command runner 요약"""

    command_id: str
    status: str
    effective_status: str
    command_text: str | None = None
    cwd: str | None = None
    exit_code: int | None = None
    command_success: bool | None = None
    owner_instance_id: str | None = None
    lease_expires_at: float | None = None
    lease_stale: bool = False
    started_at: float | None = None
    finished_at: float | None = None
    updated_at: float | None = None
    last_activity: float | None = None


class TerminalSessionListResponse(BaseModel):
    """사용자별 터미널 세션 카운트/목록"""

    sessions: list[TerminalSessionSummary]
    viewport_total: int
    viewport_running: int
    runtime_total: int
    runtime_alive: int
    linked_runtime_total: int
    orphan_runtime_total: int
    runtime_orphans: list[RuntimeOrphanSummary] = Field(default_factory=list)
    shell_commands: list[ShellCommandSummary] = Field(default_factory=list)
    shell_command_total: int = 0
    shell_command_running: int = 0
    shell_command_stale: int = 0


# ==================== Singletons ====================

_slot_registry: ViewportSlotRegistry | None = None
_session_manager: ViewportSessionManager | None = None


def get_slot_registry() -> ViewportSlotRegistry:
    """Get or create slot registry singleton."""
    global _slot_registry
    if _slot_registry is None:
        _slot_registry = ViewportSlotRegistry.get_instance()
    return _slot_registry


from kait_os_main.core.viewport.manager import get_viewport_manager as get_core_manager


def get_session_manager() -> ViewportSessionManager:
    """Get global session manager singleton."""
    return get_core_manager()



def get_browser_authority_service():
    from kait_os_main.services.browser import get_browser_authority_service as get_service

    return get_service()


def _resolve_owner_profile_scope(owner_profile_id: str | None, owner_id: str | None) -> str | None:
    for candidate in (owner_id, owner_profile_id):
        if not isinstance(candidate, str):
            continue
        normalized = candidate.strip()
        if normalized:
            return normalized
    return None


def _normalize_optional_query_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _is_internal_viewport_proxy_hop(request: Request) -> bool:
    return request.headers.get("X-KAIT-Viewport-Proxy-Hop") == "1"


def _assert_exact_internal_viewport_owner(request: Request) -> None:
    """Reject internal proxy hops that reached a different API process."""

    if not _is_internal_viewport_proxy_hop(request):
        return
    requested_owner_instance_id = _normalize_optional_query_text(
        request.headers.get(VIEWPORT_OWNER_INSTANCE_HEADER)
    )
    if requested_owner_instance_id is None:
        raise HTTPException(
            status_code=421,
            detail={
                "error_code": "viewport_owner_instance_header_missing",
                "message": "Exact viewport owner instance header is required",
            },
        )
    try:
        local_owner_route = resolve_local_viewport_owner_routing_metadata()
    except RemoteViewportOwnerRoutingError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": exc.error_code,
                "message": "Local viewport owner routing is not configured",
            },
        ) from exc
    if not secrets.compare_digest(
        requested_owner_instance_id,
        local_owner_route.runtime_instance_id,
    ):
        raise HTTPException(
            status_code=421,
            detail={
                "error_code": "viewport_owner_instance_mismatch",
                "message": "Request reached a different viewport owner instance",
                # Advertise who we actually are: a worker that kept a pre-restart
                # launch env can retarget instead of failing on every call.
                "owner_runtime_instance_id": local_owner_route.runtime_instance_id,
            },
        )


def _filesystem_config_snapshot_payload(fs_config: object) -> PayloadDict:
    """Serialize runtime filesystem connector config for long-lived viewport sessions.

    Viewport sessions can outlive the request DB session, so we must snapshot the
    connector policy instead of storing an AsyncSession in session config.
    """
    return {
        "allowed_paths": list(getattr(fs_config, "allowed_paths", []) or []),
        "read_only": bool(getattr(fs_config, "read_only", False)),
        "unrestricted": bool(getattr(fs_config, "unrestricted", False)),
        "dangerous_actions": dict(getattr(fs_config, "dangerous_actions", {}) or {}),
    }


async def _attach_viewport_runtime_config_snapshot(
    *,
    slot_type: str,
    config: PayloadDict,
    db: AsyncSession,
    user_id: UUID,
) -> PayloadDict:
    """Attach request-scoped runtime connector snapshots required by slots.

    Git Diff Review repository discovery is intentionally bounded by the
    filesystem connector allowed directories. The session itself is long-lived,
    so DB-backed user-env connector config must be resolved during the create
    request and persisted as a plain config snapshot.
    """
    if slot_type != "git_diff_review":
        return config
    if "filesystem_config" in config or "filesystem_config_json" in config:
        return config

    fs_config = await load_filesystem_config({"db": db, "user_id": user_id})
    config["filesystem_config"] = _filesystem_config_snapshot_payload(fs_config)
    return config


# Internal/System Auth Bypass
async def get_current_user_id(
    request: Request, user_id: UUID | None = Query(None)
) -> UUID:
    """Get current user ID from auth or internal bypass."""
    # 1. Internal System Bypass (e.g. from Worker)
    internal_key = request.headers.get("X-KAIT-Internal-Key")
    if internal_key and secrets.compare_digest(str(internal_key), str(Config.SECRET_KEY)):
        _assert_exact_internal_viewport_owner(request)
        if user_id:
            return user_id
        logger.warning("[Viewport API] Internal request without user_id. Using system scope user.")
        return _SYSTEM_USER_ID

    # 2. Standard Auth Fallback
    # Since Depends() only works at the top level of a route,
    # we have to manually call the dependency logic or use a combined dependency.
    # For simplicity, we will look for the token and call get_current_user.

    from kait_os_main.services.system.authn import get_current_user_sse

    user = await get_current_user_sse(request=request)
    if user and user.is_active:
        return user.user_id
    raise HTTPException(status_code=401, detail="Not authenticated")




def _normalize_slot_actions_for_response(actions: object) -> PayloadDict:
    """Normalize slot manifest actions to the public /viewport/slots object shape.

    Some newer slot manifests keep actions as an ordered list of action descriptors
    because order is useful in docs/tests.  The REST response model, however, has
    historically exposed actions as a mapping.  Keep the external API stable and
    avoid failing the whole slot inventory when one manifest uses the list form.
    """
    if isinstance(actions, dict):
        return dict(actions)
    if not isinstance(actions, list):
        return {}

    normalized: PayloadDict = {}
    for index, item in enumerate(actions):
        if isinstance(item, dict):
            name = item.get("name")
            action_name = str(name).strip() if name is not None else ""
            if action_name:
                normalized[action_name] = {key: value for key, value in item.items() if key != "name"}
                continue
        normalized[f"action_{index}"] = item
    return normalized

# ==================== Endpoints ====================


@router.get("/slots", response_model=SlotListResponse)
async def list_available_slots(
    registry: ViewportSlotRegistry = Depends(get_slot_registry),
):
    """
    사용 가능한 viewport slot 타입 목록.

    각 slot의 capabilities, actions, config schema 정보를 반환합니다.
    """
    slots = []
    for slot_type in registry.get_available_slot_types():
        manifest = registry.get_slot_manifest(slot_type)
        if manifest:
            slots.append(
                SlotInfoResponse(
                    slot_type=manifest.get("slot_type", slot_type),
                    title=manifest.get("title", slot_type.title()),
                    icon=manifest.get("icon", "Box"),
                    description=manifest.get("description", ""),
                    capabilities=manifest.get("capabilities", {}),
                    actions=_normalize_slot_actions_for_response(manifest.get("actions")),
                )
            )

    return SlotListResponse(slots=slots, count=len(slots))


@router.post("/sessions", response_model=SessionCreateResponse)
async def create_session(
    request: SessionCreateRequest,
    manager: ViewportSessionManager = Depends(get_session_manager),
    user_id: UUID = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """
    새 viewport 세션 생성.

    slot_type에 따라 적절한 세션을 생성하고 시작합니다.
    Terminal의 경우 기존 TerminalRuntimeService를 위임합니다.
    """
    try:
        # user_id를 config에 추가 (세션에서 사용)
        config = request.config.copy()
        config["user_id"] = str(user_id)
        owner_profile_id = _resolve_owner_profile_scope(request.owner_profile_id, request.owner_id)
        bound_ai_id = (request.bound_ai_id or "").strip() or None
        if owner_profile_id:
            config["owner_profile_id"] = owner_profile_id
        if bound_ai_id:
            config["bound_ai_id"] = bound_ai_id

        requested_slot_type = canonicalize_visible_browser_slot_type(request.slot_type) or request.slot_type
        config = await _attach_viewport_runtime_config_snapshot(
            slot_type=requested_slot_type,
            config=config,
            db=db,
            user_id=user_id,
        )

        create_with_receipt = getattr(manager, "create_session_with_receipt", None)
        if callable(create_with_receipt):
            creation = await create_with_receipt(
                slot_type=requested_slot_type,
                config=config,
                session_id=request.session_id,
                user_id=user_id,
            )
            session = creation.session
            created = bool(creation.created)
            creation_disposition = str(creation.creation_disposition)
            creation_identity_version = int(creation.creation_identity_version)
        else:
            session = await manager.create_session(
                slot_type=requested_slot_type,
                config=config,
                session_id=request.session_id,
                user_id=user_id,
            )
            created = True
            creation_disposition = "created"
            creation_identity_version = 1

        return SessionCreateResponse(
            success=True,
            session_id=session.session_id,
            slot_type=session.slot_type,
            status=session.status.value,
            stream_url=f"/api/v1/viewport/sessions/{session.session_id}/stream",
            config=session.config,
            user_id=str(session.user_id) if getattr(session, "user_id", None) else str(user_id),
            owner_id=session.owner_profile_id,
            owner_profile_id=session.owner_profile_id,
            bound_ai_id=session.bound_ai_id,
            browser_workspace_id=getattr(session, "browser_workspace_id", None),
            created=created,
            creation_disposition=creation_disposition,
            creation_identity_version=creation_identity_version,
            spatial_mode=getattr(session, "spatial_mode", None),
            authority_profile=getattr(session, "authority_profile", None),
            authority_owner_kind=getattr(session, "authority_owner_kind", None),
            semantic_owner_id=getattr(session, "semantic_owner_id", None),
            operator_ai_id=getattr(session, "operator_ai_id", None),
            handoff_policy=getattr(session, "handoff_policy", None),
            interrupt_policy=getattr(session, "interrupt_policy", None),
        )

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        from kait_os_main.services.browser.user_chrome import UserChromeConnectError

        if isinstance(e, UserChromeConnectError):
            # The owner's action is needed (install, approve, browser closed, stopped): not a server
            # fault. side_effect_started says whether anything already happened in the owner's
            # browser (a KAIT window opened) before the failure.
            raise HTTPException(
                status_code=424,
                detail={
                    "error_code": e.error_code,
                    "message": str(e),
                    "recovery": e.recovery,
                    "side_effect_started": e.side_effect_started,
                },
            )
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/sessions", response_model=SessionListResponse)
async def list_sessions(
    slot_type: str | None = Query(None, description="Filter by slot type"),
    owner_profile_id: str | None = Query(None, description="Filter by owner profile id"),
    owner_id: str | None = Query(None, description="Owner profile alias for scoped session filter"),
    bound_ai_id: str | None = Query(None, description="Optional bound AI filter"),
    manager: ViewportSessionManager = Depends(get_session_manager),
    user_id: UUID = Depends(get_current_user_id),
):
    """
    사용자의 viewport 세션 목록.

    slot_type으로 필터링할 수 있습니다.
    """
    resolved_owner_scope = _resolve_owner_profile_scope(owner_profile_id, owner_id)
    requested_slot_type = canonicalize_visible_browser_slot_type(slot_type) or slot_type
    sessions = await manager.list_sessions(
        user_id=user_id,
        slot_type=requested_slot_type,
        owner_profile_id=resolved_owner_scope,
        bound_ai_id=_normalize_optional_query_text(bound_ai_id),
        refresh_remote=True,
        allow_same_user_session_sharing=False,
    )

    return SessionListResponse(
        sessions=[
            SessionInfoResponse(
                session_id=summary["session_id"],
                slot_type=summary["slot_type"],
                status=summary["status"],
                state=summary["state"],
                config=summary["config"],
                user_id=summary.get("user_id"),
                owner_id=summary["owner_profile_id"],
                owner_profile_id=summary["owner_profile_id"],
                bound_ai_id=summary["bound_ai_id"],
                browser_workspace_id=summary.get("browser_workspace_id"),
                spatial_mode=summary.get("spatial_mode"),
                authority_profile=summary.get("authority_profile"),
                authority_owner_kind=summary.get("authority_owner_kind"),
                semantic_owner_id=summary.get("semantic_owner_id"),
                operator_ai_id=summary.get("operator_ai_id"),
                handoff_policy=summary.get("handoff_policy"),
                interrupt_policy=summary.get("interrupt_policy"),
                created_at=summary["created_at"],
            )
            for summary in (serialize_viewport_session_summary(s) for s in sessions)
        ],
        count=len(sessions),
    )


@router.get("/sessions/{session_id}", response_model=SessionInfoResponse)
async def get_session(
    request: Request,
    session_id: str,
    owner_profile_id: str | None = Query(None, description="Optional owner profile guard"),
    owner_id: str | None = Query(None, description="Owner profile alias for scoped guard"),
    bound_ai_id: str | None = Query(None, description="Optional bound AI guard"),
    manager: ViewportSessionManager = Depends(get_session_manager),
    user_id: UUID = Depends(get_current_user_id),
):
    """세션 상태 조회."""
    # Debug log
    # logger.info(f"[Router] GET /sessions/{session_id} - User: {user_id}")

    resolved_owner_scope = _resolve_owner_profile_scope(owner_profile_id, owner_id)
    get_session_kwargs: dict[str, object] = {
        "user_id": user_id,
        "owner_profile_id": resolved_owner_scope,
        "bound_ai_id": _normalize_optional_query_text(bound_ai_id),
        "resolve_remote": not _is_internal_viewport_proxy_hop(request),
    }
    try:
        get_session_parameters = tuple(inspect.signature(manager.get_session).parameters.values())
    except (TypeError, ValueError):
        get_session_parameters = ()
    if any(
        parameter.name == "allow_same_user_session_sharing"
        or parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in get_session_parameters
    ):
        get_session_kwargs["allow_same_user_session_sharing"] = False
    session = await manager.get_session(session_id, **get_session_kwargs)

    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    snapshot = session.get_state_snapshot()

    return SessionInfoResponse(
        session_id=session.session_id,
        slot_type=session.slot_type,
        status=session.status.value,
        state=snapshot.get("state", {}),
        config=snapshot.get("config", {}),
        user_id=(
            snapshot.get("user_id")
            or (str(session.user_id) if getattr(session, "user_id", None) else None)
            or (snapshot.get("config", {}).get("user_id") if isinstance(snapshot.get("config"), dict) else None)
            or str(user_id)
        ),
        owner_id=snapshot.get("owner_profile_id"),
        owner_profile_id=snapshot.get("owner_profile_id"),
        bound_ai_id=snapshot.get("bound_ai_id"),
        browser_workspace_id=snapshot.get("browser_workspace_id"),
        spatial_mode=snapshot.get("spatial_mode"),
        authority_profile=snapshot.get("authority_profile"),
        authority_owner_kind=snapshot.get("authority_owner_kind"),
        semantic_owner_id=snapshot.get("semantic_owner_id"),
        operator_ai_id=snapshot.get("operator_ai_id"),
        handoff_policy=snapshot.get("handoff_policy"),
        interrupt_policy=snapshot.get("interrupt_policy"),
        created_at=snapshot.get("created_at"),
    )


@router.delete("/sessions/{session_id}")
async def close_session(
    request: Request,
    session_id: str,
    owner_profile_id: str | None = Query(None, description="Optional owner profile guard"),
    owner_id: str | None = Query(None, description="Owner profile alias for scoped guard"),
    bound_ai_id: str | None = Query(None, description="Optional bound AI guard"),
    manager: ViewportSessionManager = Depends(get_session_manager),
    user_id: UUID = Depends(get_current_user_id),
):
    """세션 종료."""
    resolved_owner_scope = _resolve_owner_profile_scope(owner_profile_id, owner_id)
    success = await manager.close_session(
        session_id,
        user_id=user_id,
        owner_profile_id=resolved_owner_scope,
        bound_ai_id=_normalize_optional_query_text(bound_ai_id),
        resolve_remote=not _is_internal_viewport_proxy_hop(request),
    )

    if not success:
        raise HTTPException(status_code=404, detail="Session not found")

    return {"message": "Session closed", "session_id": session_id}


@router.post("/sessions/{session_id}/action", response_model=SessionActionResponse)
async def execute_action(
    http_request: Request,
    session_id: str,
    request: SessionActionRequest,
    owner_profile_id: str | None = Query(None, description="Optional owner profile guard"),
    owner_id: str | None = Query(None, description="Owner profile alias for scoped guard"),
    bound_ai_id: str | None = Query(None, description="Optional bound AI guard"),
    manager: ViewportSessionManager = Depends(get_session_manager),
    user_id: UUID = Depends(get_current_user_id),
):
    """
    세션 액션 실행.

    액션은 slot 타입에 따라 다릅니다:
    - terminal: write, resize, signal, get_info, read_buffer
    - browser: navigate, click, type, scroll, screenshot, back, forward, reload
    """
    resolved_owner_scope = _resolve_owner_profile_scope(owner_profile_id, owner_id)
    result = await manager.handle_action(
        session_id=session_id,
        action=request.action,
        params=request.params,
        user_id=user_id,
        owner_profile_id=resolved_owner_scope,
        bound_ai_id=_normalize_optional_query_text(bound_ai_id),
        resolve_remote=not _is_internal_viewport_proxy_hop(http_request),
    )

    if result is None:
        raise HTTPException(status_code=404, detail="Session not found")

    return SessionActionResponse(
        success=result.get("success", False),
        action=request.action,
        result=result,
        error=result.get("error"),
    )



@router.post("/sessions/{session_id}/browser-operation", include_in_schema=False)
async def execute_browser_operation(
    http_request: Request,
    session_id: str,
    request: SessionBrowserOperationRequest,
    owner_profile_id: str | None = Query(None, description="Optional owner profile guard"),
    owner_id: str | None = Query(None, description="Owner profile alias for scoped guard"),
    bound_ai_id: str | None = Query(None, description="Optional bound AI guard"),
    manager: ViewportSessionManager = Depends(get_session_manager),
    user_id: UUID = Depends(get_current_user_id),
):
    """Run one high-level BrowserAuthority operation on the exact local owner."""
    if not _is_internal_viewport_proxy_hop(http_request):
        raise HTTPException(status_code=404, detail="Not found")

    resolved_owner_scope = _resolve_owner_profile_scope(owner_profile_id, owner_id)
    resolved_bound_ai_id = _normalize_optional_query_text(bound_ai_id)
    get_session_kwargs: dict[str, object] = {
        "user_id": user_id,
        "owner_profile_id": resolved_owner_scope,
        "bound_ai_id": resolved_bound_ai_id,
        "resolve_remote": False,
    }
    try:
        get_session_parameters = tuple(inspect.signature(manager.get_session).parameters.values())
    except (TypeError, ValueError):
        get_session_parameters = ()
    if any(
        parameter.name == "allow_same_user_session_sharing"
        or parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in get_session_parameters
    ):
        get_session_kwargs["allow_same_user_session_sharing"] = False
    session = await manager.get_session(session_id, **get_session_kwargs)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")

    authority = get_browser_authority_service()
    browser_session_id = authority.browser_session_id_for_runtime_session(session_id)
    try:
        policy = BrowserPolicyContract.from_payload(request.policy)
        operation = str(request.operation or "").strip().lower()
        target_kwargs = {}
        if operation in {"snapshot_targeted", "extract_targeted"}:
            target_id = request.payload.get("target_id")
            generation = request.payload.get("target_generation")
            if not isinstance(target_id, str) or not target_id.strip():
                raise ValueError("targeted read requires target_id")
            if isinstance(generation, bool) or not isinstance(generation, int) or generation <= 0:
                raise ValueError("targeted read requires positive target_generation")
            target_kwargs = {"target_id": target_id, "target_generation": generation}
        if operation in {"snapshot", "snapshot_targeted"}:
            snapshot = await authority.snapshot(
                browser_session_id,
                user_id=str(user_id),
                owner_profile_id=resolved_owner_scope,
                bound_ai_id=resolved_bound_ai_id,
                operator_ai_id=_normalize_optional_query_text(request.operator_ai_id),
                policy=policy,
                options=BrowserSnapshotOptions.from_payload(request.payload.get("options")),
                **target_kwargs,
            )
            return {"success": True, "operation": operation, "result": snapshot.to_runtime_payload()}
        if operation in {"extract", "extract_targeted"}:
            kind = BrowserExtractKind(str(request.payload.get("kind") or "").strip().lower())
            result = await authority.extract(
                browser_session_id,
                kind,
                limit=int(request.payload.get("limit") or 8),
                max_chars=int(request.payload.get("max_chars") or 12000),
                user_id=str(user_id),
                owner_profile_id=resolved_owner_scope,
                bound_ai_id=resolved_bound_ai_id,
                operator_ai_id=_normalize_optional_query_text(request.operator_ai_id),
                policy=policy,
                **target_kwargs,
            )
            return {"success": True, "operation": operation, "result": result}
        if operation == "action":
            action_request = BrowserActionRequest.from_runtime_payload(request.payload.get("request"))
            result = await authority.execute_action(
                browser_session_id,
                action_request,
                user_id=str(user_id),
                owner_profile_id=resolved_owner_scope,
                bound_ai_id=resolved_bound_ai_id,
                operator_ai_id=_normalize_optional_query_text(request.operator_ai_id),
                policy=policy,
            )
            return {"success": result.success, "operation": operation, "result": result.to_dict(), "error": result.error}
        if operation == "asset_capture":
            kind = str(request.payload.get("kind") or "").strip().lower()
            params = request.payload.get("params")
            if not kind:
                raise ValueError("asset_capture kind is required")
            if params is not None and not isinstance(params, dict):
                raise ValueError("asset_capture params must be an object")
            context = request.payload.get("context")
            if context is not None and not isinstance(context, dict):
                raise ValueError("asset_capture context must be an object")
            result = await authority.capture_asset(
                browser_session_id,
                kind,
                dict(params or {}),
                user_id=str(user_id),
                owner_profile_id=resolved_owner_scope,
                bound_ai_id=resolved_bound_ai_id,
                operator_ai_id=_normalize_optional_query_text(request.operator_ai_id),
                policy=policy,
                context=dict(context or {}),
            )
            success = result.get("success") is not False and result.get("ok") is not False
            return {
                "success": bool(success),
                "operation": operation,
                "result": result,
                "error": result.get("error") if isinstance(result, dict) else None,
            }
    except (LookupError, PermissionError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        return {
            "success": False,
            "operation": operation,
            "error": str(exc),
            "error_code": "browser_runtime_error",
        }

    raise HTTPException(status_code=400, detail=f"Unsupported browser operation: {operation}")


def _build_viewport_ws_payload(
    *,
    session_id: str,
    slot_type: str,
    event: PayloadDict,
) -> PayloadDict:
    """Viewport 내부 이벤트를 WebSocket envelope 형태로 변환."""
    event_type = event.get("type", "state_update")

    if isinstance(event_type, str) and event_type.startswith("terminal_"):
        if event_type == "terminal_output":
            return {
                "event": "terminal_output",
                "data": {
                    "terminal_id": session_id,
                    "data": event.get("output", ""),
                    "offset": event.get("offset", 0),
                    "is_stderr": event.get("is_stderr", False),
                    "ansi_mode": event.get("ansi_mode", "interpreted"),
                },
            }
        if event_type == "terminal_exit":
            return {
                "event": "terminal_exit",
                "data": {
                    "terminal_id": session_id,
                    "exit_code": event.get("exit_code", -1),
                    "status": event.get("status", "exited"),
                },
            }
        if event_type == "terminal_reconnect":
            return {
                "event": "terminal_reconnect",
                "data": {
                    "terminal_id": session_id,
                    "data": event.get("output", ""),
                    "offset": event.get("offset", 0),
                    "ansi_mode": event.get("ansi_mode", "interpreted"),
                },
            }
        if event_type == "terminal_keepalive":
            return {
                "event": "terminal_keepalive",
                "data": {"terminal_id": session_id},
            }

    if event_type in {"visual_block", "app"}:
        payload = event.get("data")
        if payload is None:
            payload = event
        return {
            "event": event_type,
            "data": payload,
        }

    if isinstance(event_type, str) and event_type.startswith("browser_"):
        return {
            "event": "viewport_state_update",
            "data": {
                "session_id": session_id,
                "slot_type": "browser",
                "state": event,
            },
        }

    if event_type == SSEEventType.ERROR.value:
        return {
            "event": "viewport_error",
            "data": {
                "session_id": session_id,
                "message": event.get("message", "Unknown error"),
            },
        }

    return {
        "event": "viewport_state_update",
        "data": {
            "session_id": session_id,
            "slot_type": slot_type,
            "state": event,
        },
    }


@router.get("/sessions/{session_id}/stream")
async def stream_session(
    session_id: str,
    owner_profile_id: str | None = Query(None, description="Optional owner profile guard"),
    owner_id: str | None = Query(None, description="Owner profile alias for scoped guard"),
    bound_ai_id: str | None = Query(None, description="Optional bound AI guard"),
    manager: ViewportSessionManager = Depends(get_session_manager),
    user_id: UUID = Depends(get_current_user_id),
):
    """
    세션 SSE 이벤트 스트림.

    Slot 타입에 따라 다양한 이벤트를 스트리밍합니다:
    - terminal: terminal_output, terminal_exit, terminal_reconnect
    - browser: browser_state, navigation, error

    모든 이벤트는 Viewport 통합 형식으로 래핑됩니다.
    """
    resolved_owner_scope = _resolve_owner_profile_scope(owner_profile_id, owner_id)
    session = await manager.get_session(
        session_id,
        user_id=user_id,
        owner_profile_id=resolved_owner_scope,
        bound_ai_id=_normalize_optional_query_text(bound_ai_id),
    )

    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    async def event_generator():
        """Generate SSE events from session stream."""
        try:
            async for event in manager.stream_session(
                session_id,
                user_id=user_id,
                owner_profile_id=resolved_owner_scope,
                bound_ai_id=_normalize_optional_query_text(bound_ai_id),
            ):
                event_type = event.get("type", "state_update")

                # Slot-specific 이벤트를 그대로 전달하되, viewport 메타데이터 추가
                if event_type.startswith("terminal_"):
                    # 터미널 이벤트는 기존 SSE 헬퍼 사용
                    if event_type == "terminal_output":
                        yield sse.terminal_output(
                            terminal_id=session_id,
                            data=event.get("output", ""),
                            offset=event.get("offset", 0),
                            is_stderr=event.get("is_stderr", False),
                            ansi_mode=event.get("ansi_mode", "interpreted"),
                        )
                    elif event_type == "terminal_exit":
                        yield sse.terminal_exit(
                            terminal_id=session_id,
                            exit_code=event.get("exit_code", -1),
                            status=event.get("status", "exited"),
                        )
                    elif event_type == "terminal_reconnect":
                        yield sse.terminal_reconnect(
                            terminal_id=session_id,
                            data=event.get("output", ""),
                            offset=event.get("offset", 0),
                            ansi_mode=event.get("ansi_mode", "interpreted"),
                        )
                    elif event_type == "terminal_keepalive":
                        yield sse.terminal_keepalive(session_id)

                elif event_type.startswith("browser_"):
                    # 브라우저 이벤트는 viewport state update로 래핑
                    yield sse.viewport_state_update(
                        session_id=session_id,
                        slot_type="browser",
                        state=event,
                    )

                elif event_type == SSEEventType.ERROR.value:
                    yield sse.viewport_error(
                        session_id=session_id,
                        message=event.get("message", "Unknown error"),
                    )

                elif event_type in {"visual_block", "app"}:
                    payload = event.get("data")
                    if payload is None:
                        payload = event
                    yield sse.create_event(event_type, payload)

                else:
                    # 일반 상태 업데이트
                    yield sse.viewport_state_update(
                        session_id=session_id,
                        slot_type=session.slot_type,
                        state=event,
                    )

        except Exception as e:
            logger.error(f"Stream error for session {session_id}: {e}")
            yield sse.viewport_error(
                session_id=session_id,
                message=str(e),
            )

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # Disable nginx buffering
        },
    )


@router.websocket("/sessions/{session_id}/ws")
async def stream_session_ws(
    websocket: WebSocket,
    session_id: str,
    owner_profile_id: str | None = Query(None, description="Optional owner profile guard"),
    owner_id: str | None = Query(None, description="Owner profile alias for scoped guard"),
    bound_ai_id: str | None = Query(None, description="Optional bound AI guard"),
    manager: ViewportSessionManager = Depends(get_session_manager),
):
    """
    Viewport session WebSocket (bidirectional).

    Auth protocol:
      Client -> Server: { "type": "auth", "token": "<JWT>" }

    Client action protocol:
      Client -> Server: { "type": "action", "request_id": "...", "action": "write", "params": {...} }
      Server -> Client: { "event": "action_result", "data": {...} }
    """
    await websocket.accept()

    try:
        current_user = await require_websocket_auth(websocket)
    except WebSocketDisconnect:
        return
    except WebSocketAuthError:
        await websocket.close()
        return

    resolved_owner_scope = _resolve_owner_profile_scope(owner_profile_id, owner_id)

    session = await manager.get_session(
        session_id,
        user_id=current_user.user_id,
        owner_profile_id=resolved_owner_scope,
        bound_ai_id=_normalize_optional_query_text(bound_ai_id),
    )
    if not session:
        await websocket.send_json({"event": "error", "data": {"message": "Session not found"}})
        await websocket.close()
        return

    send_lock = asyncio.Lock()
    closed = asyncio.Event()

    async def ws_send(payload: PayloadDict) -> bool:
        if closed.is_set():
            return False
        async with send_lock:
            try:
                await websocket.send_json(payload)
                return True
            except WebSocketDisconnect:
                closed.set()
                return False
            except Exception as exc:
                logger.debug("[Viewport WS] send failed(session=%s): %s", session_id, exc)
                closed.set()
                return False

    snapshot = session.get_state_snapshot()
    await ws_send(
        {
            "event": "connected",
            "data": {
                "session_id": session.session_id,
                "slot_type": session.slot_type,
                "status": session.status.value,
            },
        }
    )
    if isinstance(snapshot, dict):
        await ws_send(
            {
                "event": "viewport_state_update",
                "data": {
                    "session_id": session.session_id,
                    "slot_type": session.slot_type,
                    "state": snapshot.get("state", {}),
                },
            }
        )

    async def receive_loop() -> None:
        while not closed.is_set():
            try:
                message = await websocket.receive_json()
            except WebSocketDisconnect:
                closed.set()
                break
            except Exception as exc:
                await ws_send({"event": "error", "data": {"message": f"Invalid JSON: {exc}"}})
                continue

            msg_type = str(message.get("type") or "").strip().lower()
            if msg_type == "ping":
                await ws_send({"event": "pong", "data": {}})
                continue

            if msg_type in {"close", "disconnect"}:
                closed.set()
                break

            if msg_type != "action":
                await ws_send({"event": "error", "data": {"message": f"Unknown message type: {msg_type or 'empty'}"}})
                continue

            request_id = message.get("request_id")
            action = str(message.get("action") or "").strip()
            params = message.get("params")
            normalized_params = params if isinstance(params, dict) else {}

            if not action:
                await ws_send(
                    {
                        "event": "action_result",
                        "data": {
                            "request_id": request_id,
                            "action": "",
                            "result": {"success": False, "error": "Action is required"},
                            "success": False,
                            "error": "Action is required",
                        },
                    }
                )
                continue

            result = await manager.handle_action(
                session_id=session_id,
                action=action,
                params=normalized_params,
                user_id=current_user.user_id,
                owner_profile_id=resolved_owner_scope,
                bound_ai_id=_normalize_optional_query_text(bound_ai_id),
            )
            if result is None:
                result = {"success": False, "error": "Session not found"}

            await ws_send(
                {
                    "event": "action_result",
                    "data": {
                        "request_id": request_id,
                        "action": action,
                        "result": result,
                        "success": bool(result.get("success")),
                        "error": result.get("error"),
                    },
                }
            )

    async def stream_loop() -> None:
        try:
            async for event in manager.stream_session(
                session_id,
                user_id=current_user.user_id,
                owner_profile_id=resolved_owner_scope,
                bound_ai_id=_normalize_optional_query_text(bound_ai_id),
            ):
                if closed.is_set():
                    break
                payload = _build_viewport_ws_payload(
                    session_id=session_id,
                    slot_type=session.slot_type,
                    event=event,
                )
                sent = await ws_send(payload)
                if not sent:
                    break
                if payload.get("event") == "terminal_exit":
                    break
        except Exception as exc:
            logger.error("[Viewport WS] stream error(session=%s): %s", session_id, exc)
            await ws_send(
                {
                    "event": "viewport_error",
                    "data": {
                        "session_id": session_id,
                        "message": str(exc),
                    },
                }
            )
        finally:
            closed.set()

    recv_task = asyncio.create_task(receive_loop())
    stream_task = asyncio.create_task(stream_loop())

    try:
        done, pending = await asyncio.wait(
            {recv_task, stream_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        _ = done
        closed.set()
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    finally:
        for task in (recv_task, stream_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(recv_task, stream_task, return_exceptions=True)
        try:
            await websocket.close()
        except Exception:
            pass


@router.get("/terminal-sessions", response_model=TerminalSessionListResponse)
async def list_terminal_sessions(
    include_runtime: bool = Query(True, description="Include runtime terminal pool details"),
    manager: ViewportSessionManager = Depends(get_session_manager),
    db: AsyncSession = Depends(get_db),
    user_id: UUID = Depends(get_current_user_id),
):
    """
    현재 사용자 기준 터미널 세션 목록/카운트 조회.

    - viewport_total: Viewport terminal session 수
    - runtime_total: 실제 TerminalRuntimeService pool 수
    - orphan_runtime_total: Viewport와 연결되지 않은 runtime terminal 수
    """
    sessions = await manager.list_sessions(user_id=user_id, slot_type="terminal")

    runtime_by_id: dict[str, PayloadDict] = {}
    runtime_total = 0
    runtime_alive = 0
    if include_runtime:
        try:
            from kait_os_main.services.terminal import get_terminal_runtime

            runtime = get_terminal_runtime()
            runtime_sessions = await runtime.list_terminals(user_id=user_id)
            runtime_total = len(runtime_sessions)
            runtime_alive = sum(1 for item in runtime_sessions if item.get("is_alive"))
            runtime_by_id = {
                str(item["terminal_id"]): item
                for item in runtime_sessions
                if isinstance(item, dict) and item.get("terminal_id")
            }
        except Exception as e:
            logger.warning(f"[Viewport API] Failed to load runtime terminal list: {e}")

    summaries: list[TerminalSessionSummary] = []
    linked_runtime_ids: set[str] = set()

    for session in sessions:
        snapshot = session.get_state_snapshot()
        state = snapshot.get("state", {}) if isinstance(snapshot, dict) else {}
        if not isinstance(state, dict):
            state = {}

        terminal_id = state.get("terminal_id")
        terminal_id_str = str(terminal_id) if terminal_id else None
        runtime_info = runtime_by_id.get(terminal_id_str) if terminal_id_str else None
        if runtime_info and terminal_id_str:
            linked_runtime_ids.add(terminal_id_str)

        summaries.append(
            TerminalSessionSummary(
                session_id=session.session_id,
                owner_profile_id=getattr(session, "owner_profile_id", None),
                bound_ai_id=getattr(session, "bound_ai_id", None),
                terminal_id=terminal_id_str,
                viewport_status=session.status.value,
                runtime_status=runtime_info.get("status") if runtime_info else state.get("status"),
                is_alive=runtime_info.get("is_alive") if runtime_info is not None else None,
                connected_clients=runtime_info.get("connected_clients") if runtime_info is not None else None,
                shell=(runtime_info.get("shell") if runtime_info else None) or state.get("shell"),
                cwd=(runtime_info.get("working_dir") if runtime_info else None) or state.get("cwd"),
                cols=(runtime_info.get("cols") if runtime_info else None) or state.get("cols"),
                rows=(runtime_info.get("rows") if runtime_info else None) or state.get("rows"),
                exit_code=runtime_info.get("exit_code") if runtime_info is not None else None,
                created_at=snapshot.get("created_at") if isinstance(snapshot, dict) else None,
                updated_at=snapshot.get("updated_at") if isinstance(snapshot, dict) else None,
                last_activity=runtime_info.get("last_activity") if runtime_info is not None else None,
            )
        )

    viewport_total = len(summaries)
    viewport_running = sum(1 for item in summaries if item.viewport_status == "running")
    linked_runtime_total = len(linked_runtime_ids)
    orphan_runtime_total = max(0, runtime_total - linked_runtime_total)
    runtime_orphans: list[RuntimeOrphanSummary] = []
    if include_runtime and runtime_by_id:
        for terminal_id, runtime_info in runtime_by_id.items():
            if terminal_id in linked_runtime_ids:
                continue
            runtime_orphans.append(
                RuntimeOrphanSummary(
                    terminal_id=terminal_id,
                    runtime_status=runtime_info.get("status"),
                    is_alive=runtime_info.get("is_alive"),
                    connected_clients=runtime_info.get("connected_clients"),
                    shell=runtime_info.get("shell"),
                    cwd=runtime_info.get("working_dir"),
                    cols=runtime_info.get("cols"),
                    rows=runtime_info.get("rows"),
                    exit_code=runtime_info.get("exit_code"),
                    last_activity=runtime_info.get("last_activity"),
                )
            )
        runtime_orphans.sort(
            key=lambda item: item.last_activity or 0,
            reverse=True,
        )

    shell_commands: list[ShellCommandSummary] = []
    shell_command_total = 0
    shell_command_running = 0
    shell_command_stale = 0
    if include_runtime:
        try:
            now = datetime.now(timezone.utc)
            command_filters = [
                ShellCommandState.user_id == str(user_id),
                ShellCommandState.status.notin_(tuple(_SHELL_COMMAND_FINAL_STATUSES)),
            ]
            command_rows = (
                await db.execute(
                    select(ShellCommandState)
                    .where(*command_filters)
                    .order_by(ShellCommandState.updated_at.desc(), ShellCommandState.started_at.desc())
                )
            ).scalars().all()
            shell_command_total = len(command_rows)
            for index, row in enumerate(command_rows):
                effective_status, lease_stale = _summarize_shell_command_status(row, now)
                if lease_stale:
                    shell_command_stale += 1
                else:
                    shell_command_running += 1
                if index >= 50:
                    continue
                shell_commands.append(
                    ShellCommandSummary(
                        command_id=row.command_id,
                        status=str(row.status or "pending"),
                        effective_status=effective_status,
                        command_text=row.command_text,
                        cwd=row.effective_cwd or row.cwd or row.requested_cwd,
                        exit_code=row.exit_code,
                        command_success=row.command_success,
                        owner_instance_id=row.owner_instance_id,
                        lease_expires_at=_timestamp(row.lease_expires_at),
                        lease_stale=lease_stale,
                        started_at=_timestamp(row.started_at),
                        finished_at=_timestamp(row.finished_at),
                        updated_at=_timestamp(row.updated_at),
                        last_activity=_timestamp(row.updated_at or row.started_at),
                    )
                )
        except Exception as e:
            logger.warning(f"[Viewport API] Failed to load shell command runner list: {e}")

    return TerminalSessionListResponse(
        sessions=summaries,
        viewport_total=viewport_total,
        viewport_running=viewport_running,
        runtime_total=runtime_total,
        runtime_alive=runtime_alive,
        linked_runtime_total=linked_runtime_total,
        orphan_runtime_total=orphan_runtime_total,
        runtime_orphans=runtime_orphans,
        shell_commands=shell_commands,
        shell_command_total=shell_command_total,
        shell_command_running=shell_command_running,
        shell_command_stale=shell_command_stale,
    )


@router.get("/stats")
async def get_viewport_stats(
    manager: ViewportSessionManager = Depends(get_session_manager),
    registry: ViewportSlotRegistry = Depends(get_slot_registry),
):
    """
    Viewport 시스템 통계 (admin only).

    등록된 slot 타입, 활성 세션 수 등을 반환합니다.
    """
    return {
        "available_slots": registry.get_available_slot_types(),
        "active_sessions": manager.get_active_session_count(),
        "sessions_by_type": manager.get_sessions_by_type(),
    }
