"""
User Executor Config API Router
사용자별 실행기 설정 API
"""

import json
import logging
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

import uuid

from kait_os_main.core.common.attachment_parsing_policy import build_attachment_parser_schema
from kait_os_main.contracts.execution_limits import (
    TOOL_RECURSION_CONFIG_MAX_ITERATIONS,
    clamp_configured_tool_iteration_limit,
)
from kait_os_main.core.permissions.authorization_policy_document import (
    AUTHORIZATION_DOCUMENT_SCHEMA,
    AUTHORIZATION_DOCUMENT_VERSION,
    AuthorizationPolicyDocumentError,
    normalize_authorization_document,
)
from kait_os_main.core.permissions.session_authorization_policy_document import (
    resolve_effective_owner_authorization,
)
from kait_os_main.crud.user import (
    get_connector_by_instance_id,
    get_or_create_user_config,
    get_user_tool_by_name,
    update_user_config,
)
from kait_os_main.crud.user.crud_user_executor_config import (
    AuxiliaryIntelligenceDedicatedApiRequiredError,
    ToolAuthorizationRevisionRequiredError,
    _extract_tool_authorization_document,
    get_auxiliary_intelligence_settings,
    get_user_config,
    update_auxiliary_intelligence_settings,
    update_tool_authorization_document,
)
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.user_executor_config import (
    AttachmentSchemaResponse,
    AuxiliaryIntelligenceSettings,
    AuxiliaryIntelligenceSettingsResponse,
    AuxiliaryModelOption,
    AuxiliarySettingsValidationError,
    SegmentStyleUpdate,
    StylePresetCreate,
    StylePresetUpdate,
    ToolAuthorizationDocumentResponse,
    ToolAuthorizationEffectiveRequest,
    ToolAuthorizationEffectiveResponse,
    ToolAuthorizationUpdateRequest,
    UserExecutorConfigCreate,
    UserExecutorConfigResponse,
    UserExecutorConfigUpdate,
    UserExecutorConfigWithKeys,
    auxiliary_task_descriptors,
    validate_auxiliary_intelligence_settings,
)
from kait_os_main.services.system.authn import get_current_user
from kait_os_main.services.system.tool_authorization_validation import (
    tool_authorization_http_error,
    validate_authorization_document_scopes,
    validate_authorization_scope,
)
from kait_os_main.tools.tool_registry import get_utcp_manual
from kait_os_main.utils.datetime_utils import get_utc_now
from kait_os_main.utils.json_utils import clone_json_value

router = APIRouter()

_CANVAS_WORKSPACE_CUSTOM_SETTINGS_ROOT = "workspace"
_CANVAS_WORKSPACE_CUSTOM_SETTINGS_KEY = "canvas_state"
_CANVAS_WORKSPACE_MAX_BYTES = 2_000_000
_CANVAS_WORKSPACE_MAX_DOCUMENTS = 24
_CANVAS_WORKSPACE_MAX_NODES = 300
_CANVAS_WORKSPACE_MAX_EDGES = 600
_CANVAS_NODE_TYPES = {
    "chat",
    "explorer",
    "files",
    "search",
    "plugins",
    "viewport",
    "trigger",
    "debug",
    "mcp",
}
_CANVAS_NODE_TYPE_ALIASES = {
    "ai": "chat",
    "ai_chat": "chat",
    "assistant": "chat",
    "ai_explorer": "explorer",
    "open_explorer": "explorer",
    "trigger_panel": "trigger",
    "trigger-panel": "trigger",
    "triggerpanel": "trigger",
    "debug_panel": "debug",
    "debug-panel": "debug",
    "debugpanel": "debug",
}


async def _validate_authorization_scope(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    connector_instance_id: str | None,
    tool_name: str | None,
    action: str | None,
) -> None:
    await validate_authorization_scope(
        db,
        user_id=user_id,
        connector_instance_id=connector_instance_id,
        tool_name=tool_name,
        action=action,
        connector_loader=get_connector_by_instance_id,
        manual_resolver=get_utcp_manual,
        user_tool_loader=get_user_tool_by_name,
    )


async def _validate_authorization_document_scopes(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    document: dict[str, Any],
) -> None:
    await validate_authorization_document_scopes(
        db,
        user_id=user_id,
        document=document,
        connector_loader=get_connector_by_instance_id,
        manual_resolver=get_utcp_manual,
        user_tool_loader=get_user_tool_by_name,
    )


def _build_next_tool_authorization_document(
    request: ToolAuthorizationUpdateRequest,
    *,
    user_id: uuid.UUID,
) -> dict[str, Any]:
    raw = request.model_dump(mode="json", exclude_none=True)
    return normalize_authorization_document(
        {
            "schema": AUTHORIZATION_DOCUMENT_SCHEMA,
            "schema_version": AUTHORIZATION_DOCUMENT_VERSION,
            "revision": int(request.expected_revision) + 1,
            "baseline": raw["baseline"],
            "rules": raw.get("rules", []),
            "updated_at": get_utc_now().isoformat(),
            "updated_by_user_id": str(user_id),
        },
        require_digest=False,
    )


def _auxiliary_dedicated_api_error() -> HTTPException:
    """Generic settings PUT cannot carry auxiliary routing; point at its own endpoint."""

    return tool_authorization_http_error(
        status_code=status.HTTP_400_BAD_REQUEST,
        code="auxiliary_intelligence_requires_dedicated_api",
        message="Use PUT /users/me/executor-config/auxiliary-intelligence for auxiliary settings.",
    )


def _auxiliary_settings_http_error(exc: AuxiliarySettingsValidationError) -> HTTPException:
    return tool_authorization_http_error(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        code=exc.code,
        message=exc.message,
    )


def _auxiliary_response(
    settings: dict[str, Any],
    models: list[AuxiliaryModelOption],
) -> AuxiliaryIntelligenceSettingsResponse:
    """Single response assembly shared by GET and PUT."""

    return AuxiliaryIntelligenceSettingsResponse(
        settings=AuxiliaryIntelligenceSettings(**settings),
        models=models,
        tasks=auxiliary_task_descriptors(),
    )


async def _list_auxiliary_model_options(db: AsyncSession, user_id: uuid.UUID) -> list[AuxiliaryModelOption]:
    """Project candidate connections into the public option shape.

    ``services.execution.auxiliary_models`` owns the enumeration; this layer only
    forwards its four public fields, so an owner-side addition does not break this
    surface and one unreadable connection cannot fail the whole page.
    """

    from kait_os_main.services.execution.auxiliary_models import list_auxiliary_models

    entries = await list_auxiliary_models(db, user_id=user_id)
    options: list[AuxiliaryModelOption] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        projected = {key: entry.get(key) for key in ("id", "provider", "model", "label")}
        if not all(isinstance(value, str) and value for value in projected.values()):
            logger.warning("[AuxiliaryIntelligence] skipping malformed model enumeration entry")
            continue
        options.append(AuxiliaryModelOption(**projected))
    return options


class CanvasWorkspaceStateRequest(BaseModel):
    state: dict[str, Any] | None = None


class CanvasWorkspaceStateResponse(BaseModel):
    state: dict[str, Any] | None
    updated_at: str | None = None
    ignored_stale: bool = False


def _coerce_saved_at_millis(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float):
        as_int = int(value)
        return as_int if as_int > 0 else None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            parsed = int(stripped)
        except Exception:
            return None
        return parsed if parsed > 0 else None
    return None


def _extract_canvas_workspace_state(custom_settings: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(custom_settings, dict):
        return None
    workspace_settings = custom_settings.get(_CANVAS_WORKSPACE_CUSTOM_SETTINGS_ROOT)
    if isinstance(workspace_settings, dict):
        scoped_state = workspace_settings.get(_CANVAS_WORKSPACE_CUSTOM_SETTINGS_KEY)
        if isinstance(scoped_state, dict):
            return scoped_state
    legacy_state = custom_settings.get("canvas_workspace_state")
    if isinstance(legacy_state, dict):
        return legacy_state
    return None


def _coerce_canvas_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _normalize_canvas_data_dict(data: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(data)
    bind_mode = _coerce_canvas_text(data.get("bindMode")) or _coerce_canvas_text(data.get("bind_mode"))
    if bind_mode:
        normalized["bindMode"] = bind_mode

    target_ai_id = (
        _coerce_canvas_text(data.get("targetAiId"))
        or _coerce_canvas_text(data.get("target_ai_id"))
        or _coerce_canvas_text(data.get("aiInstanceId"))
        or _coerce_canvas_text(data.get("ai_instance_id"))
    )
    if target_ai_id:
        normalized["targetAiId"] = target_ai_id
        normalized["aiInstanceId"] = target_ai_id

    ai_name = _coerce_canvas_text(data.get("aiName")) or _coerce_canvas_text(data.get("ai_name"))
    if ai_name:
        normalized["aiName"] = ai_name

    bound_ai_id = _coerce_canvas_text(data.get("boundAiId")) or _coerce_canvas_text(data.get("bound_ai_id"))
    if bound_ai_id:
        normalized["boundAiId"] = bound_ai_id

    bound_ai_name = _coerce_canvas_text(data.get("boundAiName")) or _coerce_canvas_text(data.get("bound_ai_name"))
    if bound_ai_name:
        normalized["boundAiName"] = bound_ai_name

    session_id = _coerce_canvas_text(data.get("sessionId")) or _coerce_canvas_text(data.get("session_id"))
    if session_id:
        normalized["sessionId"] = session_id

    session_key = _coerce_canvas_text(data.get("sessionKey")) or _coerce_canvas_text(data.get("session_key"))
    if session_key:
        normalized["sessionKey"] = session_key

    return normalized


def _normalize_canvas_node_item(raw_node: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(raw_node)

    node_type_raw = _coerce_canvas_text(raw_node.get("type"))
    if node_type_raw:
        canonical_type = _CANVAS_NODE_TYPE_ALIASES.get(node_type_raw.lower(), node_type_raw.lower())
        if canonical_type in _CANVAS_NODE_TYPES:
            normalized["type"] = canonical_type

    data = raw_node.get("data")
    if isinstance(data, dict):
        normalized["data"] = _normalize_canvas_data_dict(data)

    return normalized


def _normalize_canvas_edge_item(raw_edge: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(raw_edge)

    source_id = (
        _coerce_canvas_text(raw_edge.get("sourceId"))
        or _coerce_canvas_text(raw_edge.get("source_id"))
        or _coerce_canvas_text(raw_edge.get("source"))
    )
    if source_id:
        normalized["sourceId"] = source_id

    target_id = (
        _coerce_canvas_text(raw_edge.get("targetId"))
        or _coerce_canvas_text(raw_edge.get("target_id"))
        or _coerce_canvas_text(raw_edge.get("target"))
    )
    if target_id:
        normalized["targetId"] = target_id

    bound_ai_id = _coerce_canvas_text(raw_edge.get("boundAiId")) or _coerce_canvas_text(raw_edge.get("bound_ai_id"))
    if bound_ai_id:
        normalized["boundAiId"] = bound_ai_id

    bound_ai_name = _coerce_canvas_text(raw_edge.get("boundAiName")) or _coerce_canvas_text(raw_edge.get("bound_ai_name"))
    if bound_ai_name:
        normalized["boundAiName"] = bound_ai_name

    bound_bind_mode = _coerce_canvas_text(raw_edge.get("boundBindMode")) or _coerce_canvas_text(
        raw_edge.get("bound_bind_mode")
    )
    if bound_bind_mode:
        normalized["boundBindMode"] = bound_bind_mode

    return normalized


def _normalize_canvas_workspace_document(
    raw_document: dict[str, Any],
    *,
    fallback_id: str,
    fallback_name: str,
    fallback_saved_at: int,
) -> dict[str, Any]:
    view = raw_document.get("view")
    nodes = raw_document.get("nodes")
    edges = raw_document.get("edges")
    if not isinstance(view, dict) or not isinstance(nodes, list) or not isinstance(edges, list):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid workspace canvas document payload",
        )

    normalized_nodes = [_normalize_canvas_node_item(item) for item in nodes if isinstance(item, dict)][
        : _CANVAS_WORKSPACE_MAX_NODES
    ]
    normalized_edges = [_normalize_canvas_edge_item(item) for item in edges if isinstance(item, dict)][
        : _CANVAS_WORKSPACE_MAX_EDGES
    ]

    document_id = _coerce_canvas_text(raw_document.get("id")) or fallback_id
    document_name = _coerce_canvas_text(raw_document.get("name")) or fallback_name
    document_saved_at = _coerce_saved_at_millis(raw_document.get("savedAt")) or fallback_saved_at

    return {
        "id": document_id,
        "name": document_name,
        "savedAt": document_saved_at,
        "view": dict(view),
        "nodes": normalized_nodes,
        "edges": normalized_edges,
    }


def _normalize_canvas_workspace_state(raw_state: dict[str, Any]) -> dict[str, Any]:
    version_value = raw_state.get("version")
    incoming_saved_at = _coerce_saved_at_millis(raw_state.get("savedAt")) or int(time.time() * 1000)
    normalized_documents: list[dict[str, Any]] = []

    documents = raw_state.get("documents")
    if isinstance(documents, list):
        for index, item in enumerate(documents[:_CANVAS_WORKSPACE_MAX_DOCUMENTS]):
            if not isinstance(item, dict):
                continue
            normalized_documents.append(
                _normalize_canvas_workspace_document(
                    item,
                    fallback_id=f"canvas-doc-{index + 1}",
                    fallback_name=f"Canvas {index + 1}",
                    fallback_saved_at=incoming_saved_at,
                )
            )
        if not normalized_documents:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid workspace canvas state payload",
            )
        requested_active_id = _coerce_canvas_text(raw_state.get("activeDocumentId"))
    else:
        normalized_documents.append(
            _normalize_canvas_workspace_document(
                raw_state,
                fallback_id=_coerce_canvas_text(raw_state.get("activeDocumentId")) or "canvas-doc-1",
                fallback_name="Canvas 1",
                fallback_saved_at=incoming_saved_at,
            )
        )
        requested_active_id = normalized_documents[0]["id"]

    active_document_id = (
        requested_active_id
        if requested_active_id and any(document.get("id") == requested_active_id for document in normalized_documents)
        else normalized_documents[0]["id"]
    )
    active_document = next(
        document for document in normalized_documents if document.get("id") == active_document_id
    )
    default_version = 2 if isinstance(documents, list) else 1
    version = version_value if isinstance(version_value, int) and version_value > 0 else default_version

    normalized_state = {
        "version": version,
        "savedAt": incoming_saved_at,
        "activeDocumentId": active_document_id,
        "documents": normalized_documents,
        # Legacy compatibility bridge for older single-document readers.
        "view": clone_json_value(active_document.get("view", {})),
        "nodes": clone_json_value(active_document.get("nodes", [])),
        "edges": clone_json_value(active_document.get("edges", [])),
    }

    serialized = json.dumps(normalized_state, ensure_ascii=False)
    if len(serialized.encode("utf-8")) > _CANVAS_WORKSPACE_MAX_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Workspace canvas state payload is too large",
        )

    return normalized_state


def _build_canvas_workspace_custom_settings_patch(state: dict[str, Any] | None) -> dict[str, Any]:
    return {
        _CANVAS_WORKSPACE_CUSTOM_SETTINGS_ROOT: {
            _CANVAS_WORKSPACE_CUSTOM_SETTINGS_KEY: state,
        }
    }


@router.get("/", response_model=UserExecutorConfigResponse)
async def get_my_config(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """현재 사용자의 실행기 설정 조회"""
    config = await get_or_create_user_config(db, current_user.user_id)
    # get_db() does not auto-commit; persist first-run creation/patches.
    try:
        await db.commit()
        await db.refresh(config)
    except Exception:
        await db.rollback()
        raise
    return config


@router.get("/with-keys", response_model=UserExecutorConfigWithKeys, deprecated=True)
async def get_my_config_with_keys(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """
    DEPRECATED: 이 엔드포인트는 더 이상 API 키를 포함하지 않습니다.

    대신 사용하세요:
    - GET /api/v1/users/me/executor-config (동일한 응답)
    - GET /api/v1/user-env (암호화된 시크릿 관리)

    이 엔드포인트는 향후 버전에서 제거될 예정입니다.
    """
    logger.warning(
        f"[DEPRECATED] /with-keys endpoint called by user {current_user.user_id}. "
        f"Use /api/v1/users/me/executor-config or /api/v1/user-env instead."
    )
    config = await get_or_create_user_config(db, current_user.user_id)
    return config


@router.put("/", response_model=UserExecutorConfigResponse)
async def update_my_config(
    config_update: UserExecutorConfigUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """현재 사용자의 실행기 설정 업데이트"""
    try:
        await get_or_create_user_config(db, current_user.user_id)
        updated_config = await update_user_config(db, current_user.user_id, config_update)

        if not updated_config:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Configuration not found")

        await db.commit()
        await db.refresh(updated_config)
    except ToolAuthorizationRevisionRequiredError as exc:
        await db.rollback()
        raise tool_authorization_http_error(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="tool_authorization_requires_revisioned_api",
            message="Use PUT /users/me/executor-config/tool-authorization with expected_revision.",
        ) from exc
    except AuxiliaryIntelligenceDedicatedApiRequiredError as exc:
        await db.rollback()
        raise _auxiliary_dedicated_api_error() from exc
    except Exception:
        await db.rollback()
        raise

    return updated_config


@router.get("/auxiliary-intelligence", response_model=AuxiliaryIntelligenceSettingsResponse)
async def get_auxiliary_intelligence(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Return the Owner's auxiliary routing settings plus the selectable models.

    Read-only projection: an absent config row or a corrupt stored value answers
    OFF/null instead of creating or repairing a row.
    """

    settings = await get_auxiliary_intelligence_settings(db, current_user.user_id)
    models = await _list_auxiliary_model_options(db, current_user.user_id)
    return _auxiliary_response(settings, models)


@router.put("/auxiliary-intelligence", response_model=AuxiliaryIntelligenceSettingsResponse)
async def update_auxiliary_intelligence(
    settings: AuxiliaryIntelligenceSettings,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Replace the Owner's auxiliary routing settings.

    The request body is the settings object itself. Enabling a task requires a model
    the Owner can use right now; a model that is no longer enumerated may be kept or
    switched off, but never newly selected.
    """

    try:
        # Create the row inside the caller-owned transaction before locking it.
        await get_or_create_user_config(db, current_user.user_id)
        models = await _list_auxiliary_model_options(db, current_user.user_id)
        allowed_ids = [option.id for option in models]
        payload = settings.model_dump(mode="json")

        def _validate(stored: dict[str, Any]) -> None:
            validate_auxiliary_intelligence_settings(
                payload,
                stored=stored,
                allowed_model_ids=allowed_ids,
            )

        mutation = await update_auxiliary_intelligence_settings(
            db,
            user_id=current_user.user_id,
            settings=payload,
            validate=_validate,
        )
        if mutation.status == "not_found":
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Configuration not found",
            )
        await db.commit()
    except HTTPException:
        await db.rollback()
        raise
    except AuxiliarySettingsValidationError as exc:
        await db.rollback()
        raise _auxiliary_settings_http_error(exc) from exc
    except Exception:
        await db.rollback()
        raise

    return _auxiliary_response(mutation.settings, models)


@router.get("/tool-authorization", response_model=ToolAuthorizationDocumentResponse)
async def get_tool_authorization_document(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Return the authenticated Owner's active tool-authorization revision."""

    config = await get_or_create_user_config(db, current_user.user_id)
    try:
        document = _extract_tool_authorization_document(config.custom_settings)
        await db.commit()
        await db.refresh(config)
    except AuthorizationPolicyDocumentError as exc:
        await db.rollback()
        raise tool_authorization_http_error(
            status_code=status.HTTP_409_CONFLICT,
            code="tool_authorization_stored_document_invalid",
            message="The stored authorization document failed integrity validation.",
            reason=exc.code,
        ) from exc
    except Exception:
        await db.rollback()
        raise
    return ToolAuthorizationDocumentResponse(document=document)


@router.put("/tool-authorization", response_model=ToolAuthorizationDocumentResponse)
async def update_tool_authorization(
    request: ToolAuthorizationUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """CAS-replace one complete Owner policy revision."""

    try:
        # Create the user row inside the same caller-owned transaction before
        # acquiring the mutation row lock. Concurrent first writes still close
        # at the database's unique user_id constraint/transaction boundary.
        await get_or_create_user_config(db, current_user.user_id)
        next_document = _build_next_tool_authorization_document(
            request,
            user_id=current_user.user_id,
        )
        await _validate_authorization_document_scopes(
            db,
            user_id=current_user.user_id,
            document=next_document,
        )
        mutation = await update_tool_authorization_document(
            db,
            user_id=current_user.user_id,
            expected_revision=request.expected_revision,
            document=next_document,
        )
        if mutation.status == "revision_conflict":
            await db.rollback()
            raise tool_authorization_http_error(
                status_code=status.HTTP_409_CONFLICT,
                code="tool_authorization_revision_conflict",
                message="The active policy revision changed; reload before saving.",
                expected_revision=request.expected_revision,
                current_revision=mutation.current_revision,
                current_document=mutation.document,
            )
        if mutation.status == "not_found":
            await db.rollback()
            raise tool_authorization_http_error(
                status_code=status.HTTP_404_NOT_FOUND,
                code="tool_authorization_config_not_found",
                message="The user executor configuration does not exist.",
            )
        await db.commit()
    except HTTPException:
        await db.rollback()
        raise
    except AuthorizationPolicyDocumentError as exc:
        await db.rollback()
        raise tool_authorization_http_error(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="tool_authorization_document_invalid",
            message="The authorization policy document is invalid.",
            reason=exc.code,
        ) from exc
    except ValueError as exc:
        await db.rollback()
        raise tool_authorization_http_error(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="tool_authorization_update_invalid",
            message="The authorization policy update is invalid.",
            reason=str(exc),
        ) from exc
    except Exception:
        await db.rollback()
        raise

    return ToolAuthorizationDocumentResponse(document=mutation.document)


@router.post("/tool-authorization/effective", response_model=ToolAuthorizationEffectiveResponse)
async def resolve_effective_tool_authorization(
    request: ToolAuthorizationEffectiveRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Preview the active Owner decision for one verified execution target."""

    canonical_tool = request.tool_name.strip().lower()
    canonical_action = request.action.strip().lower() if request.action is not None else None
    connector_instance_id = str(request.connector_instance_id) if request.connector_instance_id else None
    config = await get_or_create_user_config(db, current_user.user_id)
    try:
        document = _extract_tool_authorization_document(config.custom_settings)
        await _validate_authorization_scope(
            db,
            user_id=current_user.user_id,
            connector_instance_id=connector_instance_id,
            tool_name=canonical_tool,
            action=canonical_action,
        )
        # Same composition owner as the execution snapshot (equivalent names of
        # one capability included), so the preview never disagrees with the gate.
        resolved = resolve_effective_owner_authorization(
            document,
            None,
            tool_name=canonical_tool,
            action=canonical_action,
            connector_instance_id=connector_instance_id,
        )
        await db.commit()
    except HTTPException:
        await db.rollback()
        raise
    except AuthorizationPolicyDocumentError as exc:
        await db.rollback()
        raise tool_authorization_http_error(
            status_code=status.HTTP_409_CONFLICT,
            code="tool_authorization_stored_document_invalid",
            message="The stored authorization document failed integrity validation.",
            reason=exc.code,
        ) from exc
    except Exception:
        await db.rollback()
        raise
    return ToolAuthorizationEffectiveResponse(**resolved)


@router.post("/reset", response_model=UserExecutorConfigResponse)
async def reset_my_config(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """현재 사용자의 실행기 설정을 기본값으로 초기화"""
    # 기본값으로 업데이트
    default_config = UserExecutorConfigCreate()

    updated_config = await update_user_config(
        db, current_user.user_id, UserExecutorConfigUpdate(**default_config.model_dump())
    )

    if not updated_config:
        # 설정이 없으면 생성
        updated_config = await get_or_create_user_config(db, current_user.user_id)

    try:
        await db.commit()
        await db.refresh(updated_config)
    except Exception:
        await db.rollback()
        raise

    return updated_config


@router.get("/defaults", response_model=dict[str, Any])
async def get_default_config():
    """기본 설정값 조회"""
    from kait_os_main.core.execution.config import DEFAULT_CONFIG
    from kait_os_main.core.execution.long_input_policy import (
        DEFAULT_LONG_INPUT_EXTERNALIZATION_ENABLED,
        DEFAULT_LONG_INPUT_THRESHOLD_BYTES,
        LONG_INPUT_HARD_CAP_BYTES,
        LONG_INPUT_PROJECTION_HEAD_CHARS,
        LONG_INPUT_PROJECTION_TAIL_CHARS,
        MIN_LONG_INPUT_THRESHOLD_BYTES,
    )

    return {
        "max_iterations": clamp_configured_tool_iteration_limit(DEFAULT_CONFIG.MAX_ITERATIONS),
        "max_recursive_iterations": DEFAULT_CONFIG.MAX_RECURSIVE_ITERATIONS,
        "max_self_invokes": DEFAULT_CONFIG.MAX_SELF_INVOKES,
        "max_message_preview_length": DEFAULT_CONFIG.MAX_MESSAGE_PREVIEW_LENGTH,
        "max_log_summary_length": DEFAULT_CONFIG.MAX_LOG_SUMMARY_LENGTH,
        "max_tool_result_length": DEFAULT_CONFIG.MAX_TOOL_RESULT_LENGTH,
        "tool_execution_timeout": DEFAULT_CONFIG.TOOL_EXECUTION_TIMEOUT,
        "llm_request_timeout": DEFAULT_CONFIG.LLM_REQUEST_TIMEOUT,
        "streaming_chunk_size": DEFAULT_CONFIG.STREAMING_CHUNK_SIZE,
        "streaming_enabled": DEFAULT_CONFIG.STREAMING_ENABLED,
        "debug_messages": DEFAULT_CONFIG.DEBUG_MESSAGES,
        "debug_tool_calls": DEFAULT_CONFIG.DEBUG_TOOL_CALLS,
        "debug_execution_logs": DEFAULT_CONFIG.DEBUG_EXECUTION_LOGS,
        "limits": {
            "max_iterations": {
                "min": 0,
                "max": TOOL_RECURSION_CONFIG_MAX_ITERATIONS,
                "effective_cap": None,
                "zero_behavior": "unlimited_sentinel",
            },
            "max_recursive_iterations": {"min": 0, "max": 10000},  # 0 = 무제한
            "max_self_invokes": {"min": 1, "max": 1000},
            "max_message_preview_length": {"min": 50, "max": 1000},
            "max_log_summary_length": {"min": 100, "max": 500000},
            "max_tool_result_length": {"min": 100, "max": 10000000},
            "tool_execution_timeout": {"min": 0, "max": None, "unlimited_value": 0},
            "llm_request_timeout": {"min": 0, "max": None, "unlimited_value": 0},
            "streaming_chunk_size": {"min": 10, "max": 1000},
        },
        "custom_settings_schema": {
            "hitl": {
                "timeout_seconds": {
                    "type": "integer|null",
                    "default": None,
                    "description": "HITL 대기 타임아웃(초). null 또는 0이면 무제한 대기.",
                    "path": "custom_settings.hitl.timeout_seconds",
                }
            },
            "long_input_externalization": {
                "enabled": {
                    "type": "boolean",
                    "default": DEFAULT_LONG_INPUT_EXTERNALIZATION_ENABLED,
                    "editable": True,
                    "path": "custom_settings.long_input_externalization.enabled",
                    "description": (
                        "일반 사용자 장문 입력을 최초 모델 실행 전에 durable text asset으로 "
                        "외부화합니다. Studio는 이 값을 저장만 하며 admission 판정은 backend가 수행합니다."
                    ),
                },
                "threshold_bytes": {
                    "type": "integer",
                    "default": DEFAULT_LONG_INPUT_THRESHOLD_BYTES,
                    "min": MIN_LONG_INPUT_THRESHOLD_BYTES,
                    "max": LONG_INPUT_HARD_CAP_BYTES,
                    "unit": "utf8_bytes",
                    "editable": True,
                    "path": "custom_settings.long_input_externalization.threshold_bytes",
                    "description": "외부화를 시작하는 UTF-8 byte threshold입니다.",
                },
                "hard_cap_bytes": {
                    "type": "integer",
                    "default": LONG_INPUT_HARD_CAP_BYTES,
                    "unit": "utf8_bytes",
                    "editable": False,
                    "read_only": True,
                    "description": (
                        "enabled와 무관하게 적용되는 backend hard cap입니다. 초과 입력은 모델 실행 없이 거부됩니다."
                    ),
                },
                "projection_head_chars": {
                    "type": "integer",
                    "default": LONG_INPUT_PROJECTION_HEAD_CHARS,
                    "unit": "unicode_code_points",
                    "editable": False,
                    "read_only": True,
                    "description": "history/model projection에 보존되는 선두 Unicode 문자 수입니다.",
                },
                "projection_tail_chars": {
                    "type": "integer",
                    "default": LONG_INPUT_PROJECTION_TAIL_CHARS,
                    "unit": "unicode_code_points",
                    "editable": False,
                    "read_only": True,
                    "description": "history/model projection에 보존되는 말미 Unicode 문자 수입니다.",
                },
            },
        },
    }


@router.get("/attachment-schema", response_model=AttachmentSchemaResponse)
async def get_attachment_schema() -> AttachmentSchemaResponse:
    """첨부파일 파싱 설정(UI용) 스키마 조회"""
    return AttachmentSchemaResponse.model_validate(build_attachment_parser_schema())


@router.get("/workspace-canvas-state", response_model=CanvasWorkspaceStateResponse)
async def get_workspace_canvas_state(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    현재 사용자의 캔버스 워크스페이스 스냅샷 조회.

    SSOT storage: user_executor_config.custom_settings.workspace.canvas_state
    """
    config = await get_or_create_user_config(db, current_user.user_id)
    try:
        await db.commit()
        await db.refresh(config)
    except Exception:
        await db.rollback()
        raise

    canvas_state = _extract_canvas_workspace_state(config.custom_settings)
    return CanvasWorkspaceStateResponse(
        state=canvas_state,
        updated_at=config.updated_at.isoformat() if config.updated_at else None,
    )


@router.put("/workspace-canvas-state", response_model=CanvasWorkspaceStateResponse)
async def update_workspace_canvas_state(
    request: CanvasWorkspaceStateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    현재 사용자의 캔버스 워크스페이스 스냅샷 업데이트.

    - stale 방지: incoming.savedAt < stored.savedAt 이면 업데이트 무시
    - payload 안전장치: 최대 크기/노드/엣지 제한
    """
    current_config = await get_or_create_user_config(db, current_user.user_id)
    existing_state = _extract_canvas_workspace_state(current_config.custom_settings)

    normalized_state: dict[str, Any] | None
    if request.state is None:
        normalized_state = None
    else:
        normalized_state = _normalize_canvas_workspace_state(request.state)

    if normalized_state is not None and isinstance(existing_state, dict):
        existing_saved_at = _coerce_saved_at_millis(existing_state.get("savedAt"))
        incoming_saved_at = _coerce_saved_at_millis(normalized_state.get("savedAt"))
        if existing_saved_at is not None and incoming_saved_at is not None and incoming_saved_at < existing_saved_at:
            return CanvasWorkspaceStateResponse(
                state=existing_state,
                updated_at=current_config.updated_at.isoformat() if current_config.updated_at else None,
                ignored_stale=True,
            )

    updated_config = await update_user_config(
        db,
        current_user.user_id,
        UserExecutorConfigUpdate(
            custom_settings=_build_canvas_workspace_custom_settings_patch(normalized_state),
        ),
    )

    if not updated_config:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Configuration not found")

    try:
        await db.commit()
        await db.refresh(updated_config)
    except Exception:
        await db.rollback()
        raise

    persisted_state = _extract_canvas_workspace_state(updated_config.custom_settings)
    return CanvasWorkspaceStateResponse(
        state=persisted_state,
        updated_at=updated_config.updated_at.isoformat() if updated_config.updated_at else None,
        ignored_stale=False,
    )


@router.get("/segment-templates", response_model=dict[str, Any])
async def get_segment_templates():
    """
    세그먼트 템플릿 스키마 조회 (UI용)

    Returns available segment types and their templates for user customization.
    Used by Studio Settings to display template selection options.
    """
    from kait_os_main.core.common.segment_registry import segment_registry

    types_data = {}
    for type_name in segment_registry.list_types():
        templates = segment_registry.get_frontend_templates(type_name)
        if len(templates) > 1:  # Only include types with multiple templates
            default_template = segment_registry.get_default_template(type_name)
            template_hints = segment_registry.get_template_hints(type_name)
            category = segment_registry.get_category(type_name)

            types_data[type_name] = {
                "type_name": type_name,
                "category": category,
                "templates": templates,
                "default_template": default_template,
                "template_hints": template_hints,
                "path": f"custom_settings.segment_templates.{type_name}",
            }

    return {
        "version": 1,
        "group": "segment_templates",
        "types": types_data,
    }


@router.get("/segment-templates/current", response_model=dict[str, Any])
async def get_current_segment_templates(
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """
    현재 사용자의 세그먼트 템플릿 설정 조회

    Returns the user's current template preferences.
    """
    config = await get_user_config(db, current_user.user_id)

    custom_settings = (config.custom_settings or {}) if config is not None else {}
    segment_templates = custom_settings.get("segment_templates", {})

    return {
        "segment_templates": segment_templates,
    }


@router.put("/segment-templates", response_model=dict[str, Any])
async def update_segment_templates(
    templates: dict[str, str], current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """
    사용자의 세그먼트 템플릿 설정 업데이트

    Args:
        templates: Dict mapping segment type to template name
                   e.g., {"thinking": "minimal", "error": "detailed"}

    Returns updated segment_templates.
    """
    from kait_os_main.core.common.segment_registry import segment_registry

    # Validate template names
    for type_name, template_name in templates.items():
        if not segment_registry.has_type(type_name):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown segment type: {type_name}")
        available = segment_registry.get_frontend_templates(type_name)
        if template_name not in available:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid template '{template_name}' for type '{type_name}'. Available: {available}",
            )

    # Get current config
    config = await get_or_create_user_config(db, current_user.user_id)

    # Merge with existing custom_settings
    custom_settings = clone_json_value(config.custom_settings or {})
    existing_templates = custom_settings.get("segment_templates", {})
    existing_templates.update(templates)
    custom_settings["segment_templates"] = existing_templates

    # Update config
    updated_config = await update_user_config(
        db, current_user.user_id, UserExecutorConfigUpdate(custom_settings=custom_settings)
    )

    try:
        await db.commit()
        await db.refresh(updated_config)
    except Exception:
        await db.rollback()
        raise

    persisted_templates = (updated_config.custom_settings or {}).get("segment_templates", {})
    return {"segment_templates": persisted_templates}


@router.delete("/segment-templates/{type_name}", response_model=dict[str, Any])
async def reset_segment_template(
    type_name: str, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """
    특정 세그먼트 타입의 템플릿 설정을 기본값으로 초기화

    Args:
        type_name: Segment type to reset (e.g., "thinking", "error")

    Returns updated segment_templates.
    """
    from kait_os_main.core.common.segment_registry import segment_registry

    if not segment_registry.has_type(type_name):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown segment type: {type_name}")

    # Get current config
    config = await get_or_create_user_config(db, current_user.user_id)

    # Remove the specific type from segment_templates
    custom_settings = clone_json_value(config.custom_settings or {})
    segment_templates = custom_settings.get("segment_templates", {})

    updated_config = None
    if type_name in segment_templates:
        del segment_templates[type_name]
        custom_settings["segment_templates"] = segment_templates

        # Update config
        updated_config = await update_user_config(
            db, current_user.user_id, UserExecutorConfigUpdate(custom_settings=custom_settings)
        )

        try:
            await db.commit()
            await db.refresh(updated_config)
        except Exception:
            await db.rollback()
            raise

    persisted_templates = (updated_config.custom_settings or {}).get("segment_templates", {}) if updated_config else segment_templates
    return {"segment_templates": persisted_templates}


# ============================================================================
# Segment Styles API
# ============================================================================


@router.get("/segment-styles/schema", response_model=dict[str, Any])
async def get_segment_style_schema():
    """
    세그먼트 스타일 스키마 조회 (UI용)

    Returns CSS variable schema for customizable segment types.
    """
    from kait_os_main.core.common.segment_registry import segment_registry

    styleable_types = segment_registry.list_styleable_types()
    types_data = {}

    for type_name in styleable_types:
        schema = segment_registry.get_style_schema(type_name)
        if schema:
            types_data[type_name] = {
                "type": type_name,
                "variable_groups": schema.get("variable_groups", []),
                "presets": schema.get("presets", []),
                "css_template": schema.get("css_template", ""),
            }

    return {
        "version": 1,
        "group": "segment_styles",
        "types": types_data,
    }


@router.get("/segment-styles/current", response_model=dict[str, Any])
async def get_current_segment_styles(
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """
    현재 사용자의 세그먼트 스타일 설정 조회

    Returns the user's current style settings for all segment types.
    """
    config = await get_user_config(db, current_user.user_id)

    custom_settings = (config.custom_settings or {}) if config is not None else {}
    segment_styles = custom_settings.get("segment_styles", {})

    return {
        "segment_styles": segment_styles,
    }


@router.put("/segment-styles/{type_name}", response_model=dict[str, Any])
async def update_segment_style(
    type_name: str,
    style_update: SegmentStyleUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    사용자의 세그먼트 스타일 설정 업데이트

    Args:
        type_name: Segment type to update (e.g., "tool_call")
        style_update: Style variables and/or custom CSS

    Returns updated segment_styles.
    """
    from kait_os_main.core.common.segment_registry import segment_registry

    if not segment_registry.has_style_schema(type_name):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Segment type '{type_name}' does not support style customization",
        )

    # Get current config
    config = await get_or_create_user_config(db, current_user.user_id)

    # Merge with existing custom_settings
    custom_settings = clone_json_value(config.custom_settings or {})
    segment_styles = custom_settings.get("segment_styles", {})

    # Get or create style for this type
    current_style = clone_json_value(segment_styles.get(type_name, {"variables": {}, "customCss": ""}))

    # Update only provided fields
    if style_update.variables is not None:
        current_style["variables"] = clone_json_value(style_update.variables)
    if style_update.customCss is not None:
        current_style["customCss"] = style_update.customCss

    segment_styles[type_name] = current_style
    custom_settings["segment_styles"] = segment_styles

    # Update config
    updated_config = await update_user_config(
        db, current_user.user_id, UserExecutorConfigUpdate(custom_settings=custom_settings)
    )

    try:
        await db.commit()
        await db.refresh(updated_config)
    except Exception:
        await db.rollback()
        raise

    persisted_styles = (updated_config.custom_settings or {}).get("segment_styles", {})
    return {"segment_styles": persisted_styles}


@router.delete("/segment-styles/{type_name}", response_model=dict[str, Any])
async def reset_segment_style(
    type_name: str, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """
    특정 세그먼트 타입의 스타일 설정을 기본값으로 초기화

    Args:
        type_name: Segment type to reset (e.g., "tool_call")

    Returns updated segment_styles.
    """
    from kait_os_main.core.common.segment_registry import segment_registry

    if not segment_registry.has_style_schema(type_name):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Segment type '{type_name}' does not support style customization",
        )

    # Get current config
    config = await get_or_create_user_config(db, current_user.user_id)

    # Remove the specific type from segment_styles
    custom_settings = clone_json_value(config.custom_settings or {})
    segment_styles = custom_settings.get("segment_styles", {})

    updated_config = None
    if type_name in segment_styles:
        del segment_styles[type_name]
        custom_settings["segment_styles"] = segment_styles

        # Update config
        updated_config = await update_user_config(
            db, current_user.user_id, UserExecutorConfigUpdate(custom_settings=custom_settings)
        )

        try:
            await db.commit()
            await db.refresh(updated_config)
        except Exception:
            await db.rollback()
            raise

    persisted_styles = (updated_config.custom_settings or {}).get("segment_styles", {}) if updated_config else segment_styles
    return {"segment_styles": persisted_styles}


# ============================================================================
# Style Presets API
# ============================================================================


@router.get("/style-presets", response_model=dict[str, Any])
async def get_style_presets(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """
    사용자의 스타일 프리셋 목록 조회

    Returns both built-in and user-defined presets.
    """
    from kait_os_main.core.common.segment_registry import segment_registry

    # Get built-in presets for all styleable types
    builtin_presets = {}
    for type_name in segment_registry.list_styleable_types():
        presets = segment_registry.get_style_presets(type_name)
        if presets:
            builtin_presets[type_name] = presets

    # Read-only projection: absent settings do not require creating a config row.
    config = await get_user_config(db, current_user.user_id)
    custom_settings = (config.custom_settings or {}) if config is not None else {}
    user_presets = custom_settings.get("style_presets", [])

    return {
        "builtin": builtin_presets,
        "user": user_presets,
    }


@router.post("/style-presets", response_model=dict[str, Any])
async def create_style_preset(
    preset: StylePresetCreate, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """
    새 스타일 프리셋 생성

    Args:
        preset: Preset data to create

    Returns the created preset with generated ID.
    """
    from kait_os_main.core.common.segment_registry import segment_registry

    if not segment_registry.has_style_schema(preset.segmentType):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Segment type '{preset.segmentType}' does not support style customization",
        )

    # Get current config
    config = await get_or_create_user_config(db, current_user.user_id)

    custom_settings = clone_json_value(config.custom_settings or {})
    user_presets = custom_settings.get("style_presets", [])

    # Create new preset with ID
    new_preset = {
        "id": str(uuid.uuid4()),
        "name": preset.name,
        "segmentType": preset.segmentType,
        "variables": clone_json_value(preset.variables),
        "customCss": preset.customCss,
    }

    user_presets.append(new_preset)
    custom_settings["style_presets"] = user_presets

    # Update config
    updated_config = await update_user_config(
        db, current_user.user_id, UserExecutorConfigUpdate(custom_settings=custom_settings)
    )

    try:
        await db.commit()
        await db.refresh(updated_config)
    except Exception:
        await db.rollback()
        raise

    persisted_presets = (updated_config.custom_settings or {}).get("style_presets", [])
    persisted_preset = next((item for item in persisted_presets if item.get("id") == new_preset["id"]), new_preset)
    return {"preset": persisted_preset, "presets": persisted_presets}


@router.put("/style-presets/{preset_id}", response_model=dict[str, Any])
async def update_style_preset(
    preset_id: str,
    preset_update: StylePresetUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    스타일 프리셋 업데이트

    Args:
        preset_id: Preset ID to update
        preset_update: Fields to update

    Returns the updated preset.
    """
    # Get current config
    config = await get_or_create_user_config(db, current_user.user_id)

    custom_settings = clone_json_value(config.custom_settings or {})
    user_presets = custom_settings.get("style_presets", [])

    # Find and update preset
    preset_found = False
    for preset in user_presets:
        if preset.get("id") == preset_id:
            if preset_update.name is not None:
                preset["name"] = preset_update.name
            if preset_update.variables is not None:
                preset["variables"] = clone_json_value(preset_update.variables)
            if preset_update.customCss is not None:
                preset["customCss"] = preset_update.customCss
            preset_found = True
            updated_preset = preset
            break

    if not preset_found:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Preset not found: {preset_id}")

    custom_settings["style_presets"] = user_presets

    # Update config
    updated_config = await update_user_config(
        db, current_user.user_id, UserExecutorConfigUpdate(custom_settings=custom_settings)
    )

    try:
        await db.commit()
        await db.refresh(updated_config)
    except Exception:
        await db.rollback()
        raise

    persisted_presets = (updated_config.custom_settings or {}).get("style_presets", [])
    persisted_preset = next((item for item in persisted_presets if item.get("id") == preset_id), updated_preset)
    return {"preset": persisted_preset, "presets": persisted_presets}


@router.delete("/style-presets/{preset_id}", response_model=dict[str, Any])
async def delete_style_preset(
    preset_id: str, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """
    스타일 프리셋 삭제

    Args:
        preset_id: Preset ID to delete

    Returns remaining presets.
    """
    # Get current config
    config = await get_or_create_user_config(db, current_user.user_id)

    custom_settings = clone_json_value(config.custom_settings or {})
    user_presets = custom_settings.get("style_presets", [])

    # Find and remove preset
    original_length = len(user_presets)
    user_presets = [p for p in user_presets if p.get("id") != preset_id]

    if len(user_presets) == original_length:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Preset not found: {preset_id}")

    custom_settings["style_presets"] = user_presets

    # Update config
    updated_config = await update_user_config(
        db, current_user.user_id, UserExecutorConfigUpdate(custom_settings=custom_settings)
    )

    try:
        await db.commit()
        await db.refresh(updated_config)
    except Exception:
        await db.rollback()
        raise

    persisted_presets = (updated_config.custom_settings or {}).get("style_presets", [])
    return {"presets": persisted_presets}
