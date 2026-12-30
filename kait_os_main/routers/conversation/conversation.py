# 파일명: routers/conversation.py
"""
대화 API 라우터 - HTTP 입출력/권한/파라미터 검증만 담당.

오케스트레이션 책임:
- services/conversation/router/core/orchestration.py

영속/조회 책임:
- services/conversation/router/runtime/persistence.py
"""

from __future__ import annotations

import base64
import json
import logging
import time
from typing import Annotated
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    status,
)
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.background_task_activity_read_model import (
    MAX_BACKGROUND_TASK_ACTIVITY_IDS,
    get_session_background_task_activity,
)
from kait_os_main.core.common.factories.handler_factory import HandlerFactory
from kait_os_main.core.common.observability.voice import (
    emit_client_voice_observation,
    normalize_voice_correlation_id,
    voice_observation_scope,
)
from kait_os_main.core.common.session_observed_actor_read_model import (
    DEFAULT_SESSION_OBSERVED_ACTOR_SCAN_LIMIT,
    MAX_SESSION_OBSERVED_ACTOR_SCAN_LIMIT,
    build_session_observed_actor_projection,
)
from kait_os_main.core.execution.delegation_obligation import list_delegated_worker_activity_for_session
from kait_os_main.core.execution.hitl_binding import validate_hitl_resolve_binding
from kait_os_main.core.execution.executor_config_access import load_executor_authorization_document
from kait_os_main.core.permissions.authorization_policy_document import AuthorizationPolicyDocumentError
from kait_os_main.core.permissions.session_authorization_policy_document import (
    SESSION_AUTHORIZATION_DOCUMENT_SCHEMA,
    SESSION_AUTHORIZATION_DOCUMENT_VERSION,
    normalize_session_authorization_document,
    resolve_effective_owner_authorization,
)
from kait_os_main.core.llm_direct.utils import TokenCounter as PromptTokenCounter
from kait_os_main.core.sessions.personal import prompt_pins
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.crud.chat import crud_chat_session
from kait_os_main.crud.chat.crud_session_tool_authorization import (
    get_session_tool_authorization_document,
    update_session_tool_authorization_document,
)
from kait_os_main.core.sessions.personal.execution_override import (
    SESSION_APPROVAL_MODES,
    SESSION_EXECUTION_OVERRIDE_SCHEMA,
    SESSION_EXECUTION_OVERRIDE_VERSION,
    SessionExecutionOverrideDocumentError,
    normalize_session_execution_override_document,
    ordered_effort_options,
    resolve_processor_execution_defaults,
)
from kait_os_main.crud.chat.crud_session_execution_override import (
    get_session_execution_override_document,
    update_session_execution_override_document,
)
from kait_os_main.crud.user.crud_generate_tasks import get_session_generate_activity
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.chat_memory import (
    ChatMessageHistoryPageResponse,
    ChatMessageLongInputRangeResponse,
    ChatMessageResponse,
    ChatMessageResult,
    ChatMessageResultPublish,
    ChatMessageUpdate,
)
from kait_os_main.schemas.chat_session import ChatSession as ChatSessionMeta
from kait_os_main.schemas.chat_session import ChatSessionListResponse, ChatSessionUpdate
from kait_os_main.schemas.cognitive_architecture import AIInstance
from kait_os_main.schemas.conversation import (
    SessionExecutionDefaults,
    SessionExecutionEffortOption,
    SessionExecutionModelOption,
    SessionExecutionOptionsResponse,
    SessionExecutionOverrideDocumentResponse,
    SessionExecutionOverrideUpdateRequest,
    ConversationAttachmentUploadResponse,
    ConversationTokenPreviewRequest,
    ConversationTokenPreviewResponse,
    ConversationTurnRequest,
    HITLResolveRequest,
    ManualSessionCompactionRequest,
    ResumeFromCheckpointRequest,
    SaveInterruptedMessageRequest,
    SessionCollaborationResponse,
    SessionCompactionResponse,
    SessionGoalLifecycleRequest,
    SessionGoalLifecycleResponse,
    SessionObservedActorResponse,
    SessionPlanningProjectionResponse,
    SessionToolAuthorizationDocumentResponse,
    SessionToolAuthorizationEffectiveRequest,
    SessionToolAuthorizationEffectiveResponse,
    SessionToolAuthorizationUpdateRequest,
    SessionSeedResponse,
    SessionWorkerActivityResponse,
    VoiceObservationRequest,
    VoiceObservationResponse,
    VoicePlaybackAckRequest,
    VoicePlaybackAckResponse,
)
from kait_os_main.schemas.token_ledger import TokenLedgerHistoryResponse
from kait_os_main.services.conversation.flow import build_session_planning_projection
from kait_os_main.services.conversation.long_input_assets import (
    LONG_INPUT_READ_DEFAULT_CHARS,
    LONG_INPUT_READ_HARD_MAX_CHARS,
    ConversationLongInputIntegrityError,
    ConversationLongInputReadError,
    ConversationLongInputReadValidationError,
    ConversationLongInputUnavailableError,
    read_message_bound_long_input_asset,
)
from kait_os_main.services.conversation.public_ingress import (
    sanitize_public_request_metadata,
    sanitize_public_turn_request,
)
from kait_os_main.services.conversation.result_download_ticket import (
    ResultDownloadTicketError,
    TICKET_TTL_SECONDS,
    issue_result_download_ticket,
    verify_result_download_ticket,
)
from kait_os_main.services.conversation.results import (
    IMAGE_MEDIA,
    TEXT_MEDIA,
    ResultConflictError,
    ResultNotFoundError,
    publish_text_result,
    read_result,
)
from kait_os_main.services.conversation.router import (
    MAX_CONVERSATION_HISTORY_OPEN_LIMIT,
    ConversationRouterOrchestrationService,
    ConversationRouterPersistenceService,
    build_session_collaboration_projection,
    publish_session_sync_event,
)
from kait_os_main.services.conversation.session_seed_service import get_session_seed_service
from kait_os_main.services.conversation.voice import VoiceService
from kait_os_main.services.conversation.websocket_service import WebSocketService
from kait_os_main.services.execution.goal_continuation_scheduler import (
    schedule_goal_continuation_after_terminal_persistence,
)
from kait_os_main.services.execution.recursion_hitl_decision import (
    RecursionHitlDecisionConflict,
    RecursionHitlDecisionError,
    RecursionHitlDecisionVerificationRequired,
    commit_recursion_hitl_decision,
)
from kait_os_main.services.execution.recursion_hitl_resume_admission import (
    RecursionHitlResumeAdmissionConflict,
    RecursionHitlResumeAdmissionVerificationRequired,
    coordinate_recursion_hitl_decision_resume,
)
from kait_os_main.services.execution.durable_transition_barrier import (
    transition_receipt_to_dict,
)
from kait_os_main.services.system.authn import (
    ConversationAuthContext,
    get_current_active_user,
    verify_conversation_auth,
    verify_conversation_auth_short,
    verify_conversation_auth_sse,
)
from kait_os_main.services.system.tool_authorization_validation import (
    tool_authorization_http_error,
    validate_authorization_document_scopes,
    validate_authorization_scope,
)
from kait_os_main.tools.handlers.planning import plan as planning_plan
from kait_os_main.utils.datetime_utils import get_utc_now
from kait_os_main.utils.logger import fingerprint_secret

logger = logging.getLogger(__name__)
router = APIRouter()


def _get_orchestration_service() -> ConversationRouterOrchestrationService:
    return ConversationRouterOrchestrationService(logger)


def _get_persistence_service(db: AsyncSession, current_user: User) -> ConversationRouterPersistenceService:
    return ConversationRouterPersistenceService(db=db, current_user=current_user, logger=logger)


def _enforce_bound_ai_access(auth_context: ConversationAuthContext, ai_instance_id: UUID) -> None:
    bound_ai_id = auth_context.bound_ai_instance_id
    if bound_ai_id is not None and bound_ai_id != ai_instance_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AI token cannot access this AI instance.",
        )


async def _enforce_bound_session_access(
    *,
    db: AsyncSession,
    auth_context: ConversationAuthContext,
    session_id: UUID,
    allow_unmaterialized: bool = False,
) -> None:
    bound_ai_id = auth_context.bound_ai_instance_id
    session_meta = await crud_chat_session.get_session(db, session_id)
    if session_meta is None:
        if allow_unmaterialized:
            return
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")
    if session_meta.user_id != auth_context.user.user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")
    if bound_ai_id is not None and session_meta.ai_instance_id != bound_ai_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AI token cannot access this session.",
        )


async def _enforce_bound_message_access(
    *,
    db: AsyncSession,
    auth_context: ConversationAuthContext,
    message_id: UUID,
) -> ChatMessage:
    bound_ai_id = auth_context.bound_ai_instance_id
    result = await db.execute(select(ChatMessage).where(ChatMessage.message_id == message_id))
    message = result.scalar_one_or_none()
    if not message or message.user_id != auth_context.user.user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found.")
    if bound_ai_id is not None and message.ai_instance_id != bound_ai_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AI token cannot access this message.",
        )

    return message


def _resolve_token_preview_model(ai_instance: object) -> str | None:
    pipeline = getattr(ai_instance, "cognitive_pipeline", None)
    if not isinstance(pipeline, dict):
        return None

    nodes = pipeline.get("nodes")
    node_values = list(nodes.values()) if isinstance(nodes, dict) else nodes if isinstance(nodes, list) else []
    for node in node_values:
        if not isinstance(node, dict):
            continue
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        config = data.get("config") if isinstance(data.get("config"), dict) else {}
        node_type = str(data.get("nodeType") or data.get("node_type") or node.get("type") or "").strip().lower()
        processor_type = str(data.get("processorType") or data.get("processor_type") or "").strip().lower()
        model = config.get("model") or config.get("model_override") or data.get("model") or node.get("model")
        if isinstance(model, str) and model.strip() and (node_type == "llm_node" or processor_type == "llm" or not node_type):
            return model.strip()
        processor_id = data.get("processorId") or data.get("processor_id") or node.get("processor_id")
        if processor_id and (node_type == "processor" or processor_type == "llm"):
            return f"processor:{processor_id}"
    return None


def _normalize_token_preview_attachment(attachment: dict[str, object]) -> dict[str, object] | None:
    if attachment.get("enabled") is False:
        return None

    attachment_type = str(attachment.get("type") or "file").strip().lower()
    mime = str(attachment.get("mime") or attachment.get("mime_type") or "").strip().lower()
    filename = str(attachment.get("filename") or "").strip()
    payload: dict[str, object] = {
        "type": "file",
        **({"filename": filename} if filename else {}),
        **({"mime_type": mime} if mime else {}),
    }

    if attachment_type in {"image", "image_url"} or mime.startswith("image/"):
        payload["type"] = "image_url"
        payload["image_url"] = {"url": "composer-preview://image"}
    elif attachment_type in {"video", "video_url"} or mime.startswith("video/"):
        payload["type"] = "video_url"
        payload["video_url"] = "composer-preview://video"
    elif attachment_type in {"audio", "audio_url"} or mime.startswith("audio/"):
        payload["type"] = "audio_url"
        payload["audio_url"] = "composer-preview://audio"
    elif attachment_type == "viewport_context":
        return None

    for key in ("duration_seconds", "duration_ms", "page_count", "media_resolution"):
        if key in attachment:
            payload[key] = attachment[key]
    return payload


@router.post("/token-preview", response_model=ConversationTokenPreviewResponse)
async def preview_conversation_tokens(
    payload: ConversationTokenPreviewRequest,
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth_short),
    db: AsyncSession = Depends(get_db),
):
    current_user = auth_context.user
    _enforce_bound_ai_access(auth_context, payload.ai_instance_id)
    ai_instance = await crud_cognitive_architecture.get_ai_instance(db, payload.ai_instance_id)
    if not ai_instance or ai_instance.user_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI instance not found.")

    model = _resolve_token_preview_model(ai_instance)
    if model and model.startswith("processor:"):
        processor_id = model.split(":", 1)[1]
        try:
            processor = await crud_cognitive_architecture.get_processor(db, UUID(processor_id))
        except (TypeError, ValueError):
            processor = None
        config = getattr(processor, "config", None) if processor is not None else None
        resolved_processor_model = (
            config.get("model") or config.get("model_override")
            if isinstance(config, dict)
            else None
        )
        model = resolved_processor_model.strip() if isinstance(resolved_processor_model, str) and resolved_processor_model.strip() else None
    counter = PromptTokenCounter(model=model)
    content_parts: list[dict[str, object]] = []
    if isinstance(payload.user_message, str):
        if payload.user_message:
            content_parts.append({"type": "text", "text": payload.user_message})
    elif payload.user_message:
        content_parts.extend(item for item in payload.user_message if isinstance(item, dict))

    if payload.viewport_summary and payload.viewport_summary.strip():
        content_parts.append({"type": "text", "text": payload.viewport_summary.strip()})

    for attachment in payload.attachments:
        normalized = _normalize_token_preview_attachment(attachment)
        if normalized is not None:
            content_parts.append(normalized)

    draft_tokens = counter.count_messages_tokens([{"role": "user", "content": content_parts}]) if content_parts else 0
    encoding = getattr(counter, "encoding", None)
    tokenizer = f"tiktoken:{getattr(encoding, 'name', 'unknown')}" if encoding is not None else "heuristic:chars_div_4"
    return ConversationTokenPreviewResponse(
        draft_tokens=draft_tokens,
        model=model,
        tokenizer=tokenizer,
        exactness="tokenizer" if encoding is not None else "heuristic",
    )


@router.post(
    "/attachments/upload",
    response_model=ConversationAttachmentUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_conversation_attachment(
    file: UploadFile = File(...),
    session_id: UUID | None = Form(None),
    temporary: bool = Form(True),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth_short),
    db: AsyncSession = Depends(get_db),
):
    if session_id is not None:
        await _enforce_bound_session_access(
            db=db,
            auth_context=auth_context,
            session_id=session_id,
            allow_unmaterialized=True,
        )

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")

    attachment_payload = {
        "filename": file.filename or f"attachment-{uuid4().hex}",
        "mime": file.content_type or "application/octet-stream",
        "content_base64": base64.b64encode(raw_bytes).decode("utf-8"),
    }

    async with HandlerFactory.create_attachment_handler(
        user_id=auth_context.user.user_id,
    ) as attachment_handler:
        attachment_handler.cleanup_expired_temporary_uploads()
        persisted = (
            attachment_handler.persist_temporary_local(attachment_payload)
            if temporary
            else attachment_handler.persist_local(attachment_payload)
        )

    url = str(persisted.get("url") or "").strip()
    if not url:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist uploaded attachment.",
        )

    return ConversationAttachmentUploadResponse(
        filename=str(persisted.get("filename") or attachment_payload["filename"]),
        mime=(str(persisted.get("mime") or attachment_payload["mime"]).strip() or None),
        url=url,
        size_bytes=len(raw_bytes),
        temporary=bool(persisted.get("temporary", False)),
        expires_at=str(persisted.get("expires_at") or "").strip() or None,
        ttl_seconds=int(persisted.get("ttl_seconds")) if persisted.get("ttl_seconds") is not None else None,
    )


@router.post("/stream")
async def handle_conversation_stream(
    turn_request: ConversationTurnRequest,
    http_request: Request,
    background_tasks: BackgroundTasks,
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth_sse),
):
    """사용자 메시지에 대한 AI 사고 과정을 SSE로 스트리밍."""
    try:
        current_user = auth_context.user
        _enforce_bound_ai_access(auth_context, turn_request.ai_instance_id)

        turn_request = sanitize_public_turn_request(turn_request)
        service = _get_orchestration_service()
        return await service.stream_turn(
            turn_request=turn_request,
            http_request=http_request,
            background_tasks=background_tasks,
            current_user=current_user,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error starting streaming conversation: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"스트리밍 시작 실패: {str(exc)}") from exc


@router.post("/session-seed", response_model=SessionSeedResponse)
async def issue_session_seed(
    ttl_seconds: int = Query(default=300, ge=30, le=3600),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    """새 대화 진입용 세션 시드(UUID)를 발급."""
    current_user = auth_context.user
    record = await get_session_seed_service().issue_seed(
        owner_id=current_user.user_id,
        ttl_seconds=ttl_seconds,
    )
    return SessionSeedResponse(
        session_seed=record.session_seed,
        expires_at=record.expires_at,
        ttl_seconds=record.ttl_seconds,
    )


@router.post("/resume")
async def resume_from_checkpoint(
    resume_request: ResumeFromCheckpointRequest,
    http_request: Request,
    background_tasks: BackgroundTasks,
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth_sse),
):
    """체크포인트에서 실행 재개 (HITL)."""
    current_user = auth_context.user
    _ = (http_request, background_tasks)
    try:
        service = _get_orchestration_service()
        return await service.resume_from_checkpoint(
            resume_request=resume_request,
            current_user=current_user,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error resuming from checkpoint: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"체크포인트 재개 실패: {str(exc)}") from exc


@router.post("/hitl/resolve")
async def resolve_hitl_decision(
    request: HITLResolveRequest,
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    """HITL 승인 결정 전달."""
    from kait_os_main.core.execution.hitl_registry import get_hitl_registry

    current_user = auth_context.user
    registry = get_hitl_registry()
    pending_info = registry.get_pending_info(request.resume_token)
    if not pending_info:
        logger.info(
            "[HITL] Pending capability unavailable; resolution unverified: token_id=%s",
            fingerprint_secret(request.resume_token, namespace="hitl_resume_token"),
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "이 질문의 현재 응답 권한을 확인할 수 없습니다. 답변 처리나 실행 재개를 "
                "확인한 상태가 아닙니다. 세션을 새로고침해 복구된 질문을 확인해 주세요."
            ),
        )

    binding_result = validate_hitl_resolve_binding(
        pending_info=pending_info,
        request_user_id=current_user.user_id,
        request_session_id=request.session_id,
        request_execution_id=request.execution_id,
    )
    if not binding_result.is_valid:
        logger.warning(
            "[HITL] Forbidden resolve attempt (%s): token_id=%s",
            binding_result.reason,
            fingerprint_secret(request.resume_token, namespace="hitl_resume_token"),
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=binding_result.detail or "HITL 바인딩 검증에 실패했습니다.",
        )

    try:
        durable_decision = await commit_recursion_hitl_decision(
            pending_info=pending_info,
            approved=request.approved,
            modified_args=request.modified_args,
            answer=request.answer,
        )
    except RecursionHitlDecisionConflict as exc:
        logger.warning(
            "[HITL] Conflicting durable decision: token_id=%s",
            fingerprint_secret(request.resume_token, namespace="hitl_resume_token"),
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except RecursionHitlDecisionVerificationRequired as exc:
        logger.error(
            "[HITL] Durable decision evidence rejected: token_id=%s",
            fingerprint_secret(request.resume_token, namespace="hitl_resume_token"),
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except RecursionHitlDecisionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    await registry.wait_for_live_waiter_claim(request.resume_token)
    published_to_live_waiter = registry.resolve_live_waiter(
        token=request.resume_token,
        approved=durable_decision.approved,
        modified_args=durable_decision.modified_args,
        answer=durable_decision.answer,
    )
    if published_to_live_waiter:
        consumed_by_live_waiter = await registry.wait_for_live_waiter_consumption(
            request.resume_token,
            interrupt_type=durable_decision.interrupt_type,
        )
        if not consumed_by_live_waiter:
            logger.error(
                "[HITL] Published decision was not consumed by its claimed waiter: token_id=%s",
                fingerprint_secret(request.resume_token, namespace="hitl_resume_token"),
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "HITL decision was durably committed and published to a live waiter, "
                    "but waiter consumption could not be proven."
                ),
            )
        return {
            "status": "resolved",
            "delivery": "live_waiter",
            "resume_token": request.resume_token,
            "approved": durable_decision.approved,
            "tool_name": durable_decision.tool_name,
            "decision_receipt": transition_receipt_to_dict(
                durable_decision.decision_receipt
            ),
        }

    try:
        coordinated = await coordinate_recursion_hitl_decision_resume(
            source_execution_id=durable_decision.decision_receipt.execution_id,
            decision_receipt=durable_decision.decision_receipt,
        )
    except (
        RecursionHitlResumeAdmissionConflict,
        RecursionHitlResumeAdmissionVerificationRequired,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "답변은 저장되었지만 실행은 재개되지 않았습니다. 미정산 도구나 실행 소유권을 "
                f"확인해야 하며, 도구를 자동 재실행하지 않았습니다. 사유: {exc}"
            ),
        ) from exc

    if (coordinated.get("publication") or {}).get("enqueue_failures"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "답변은 저장되었고 후속 실행도 생성되었지만 큐 전달에 실패하여 재개를 "
                "확인하지 못했습니다. 새 작업을 만들지 말고 후속 실행의 복구 상태를 확인해 주세요."
            ),
        )
    registry.discard_pending(request.resume_token)
    resume_admission = coordinated["admission"]
    return {
        "status": "resolved",
        "delivery": "linked_successor",
        "resume_token": request.resume_token,
        "approved": durable_decision.approved,
        "tool_name": durable_decision.tool_name,
        "decision_receipt": transition_receipt_to_dict(
            durable_decision.decision_receipt
        ),
        "continuation_execution_id": resume_admission.continuation_execution_id,
        "session_admission_state": resume_admission.session_admission_state,
        "enqueued": bool(coordinated.get("enqueued")),
    }


@router.put("/sessions/{session_id}", response_model=ChatSessionMeta)
async def update_session_metadata(
    session_id: UUID,
    payload: ChatSessionUpdate,
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    current_user = auth_context.user
    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=session_id)
    service = _get_persistence_service(db, current_user)
    return await service.update_session_metadata(session_id, payload)


@router.get("/ai-instances", response_model=list[AIInstance])
async def list_accessible_ai_instances(
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    """현재 인증 컨텍스트로 접근 가능한 AI 인스턴스 목록."""
    current_user = auth_context.user
    if auth_context.bound_ai_instance_id is not None:
        ai_instance = await crud_cognitive_architecture.get_ai_instance(db, auth_context.bound_ai_instance_id)
        if not ai_instance or ai_instance.user_id != current_user.user_id:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid AI token binding.")
        return [ai_instance]
    return await crud_cognitive_architecture.list_ai_instances(db=db, user_id=current_user.user_id)


@router.get("/sessions/{ai_instance_id}", response_model=ChatSessionListResponse)
async def get_ai_instance_sessions(
    ai_instance_id: UUID,
    days_back: int | None = Query(default=None, ge=1, description="최근 N일 이내 세션만 조회 (기본: 전체 기간)"),
    limit: int | None = Query(default=None, ge=1, description="최대 세션 수 제한 (기본: 제한 없음)"),
    offset: int | None = Query(default=None, ge=0, description="세션 목록 pagination offset (기본: 0)"),
    include_display_message_counts: bool = Query(
        default=True,
        description="세션 목록에서 display_message_count 계산 포함 여부 (기본: true)",
    ),
    include_runtime_summary: bool = Query(
        default=True,
        description="세션 목록에서 runtime summary 계산 포함 여부 (기본: true)",
    ),
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    current_user = auth_context.user
    _enforce_bound_ai_access(auth_context, ai_instance_id)
    service = _get_persistence_service(db, current_user)
    return await service.get_ai_instance_sessions(
        ai_instance_id=ai_instance_id,
        days_back=days_back,
        limit=limit,
        offset=offset,
        include_display_message_counts=include_display_message_counts,
        include_runtime_summary=include_runtime_summary,
    )


@router.get("/history/{session_id}", response_model=list[ChatMessageResponse])
async def get_conversation_history(
    session_id: UUID,
    limit: int | None = Query(
        default=None,
        ge=1,
        le=MAX_CONVERSATION_HISTORY_OPEN_LIMIT,
        description=(
            "Bounded initial history window size for session open. "
            "Omit to use the backend safe default."
        ),
    ),
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    current_user = auth_context.user
    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=session_id)
    service = _get_persistence_service(db, current_user)
    return await service.get_conversation_history(session_id, limit=limit)


@router.get("/history/{session_id}/page-before", response_model=ChatMessageHistoryPageResponse)
async def get_conversation_history_page_before(
    session_id: UUID,
    before_message_order: int = Query(
        ...,
        ge=1,
        description="Load a bounded page of messages older than this durable message_order cursor.",
    ),
    limit: int | None = Query(
        default=None,
        ge=1,
        le=MAX_CONVERSATION_HISTORY_OPEN_LIMIT,
        description="Bounded older-history page size. Omit to use the backend safe default.",
    ),
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    current_user = auth_context.user
    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=session_id)
    service = _get_persistence_service(db, current_user)
    return await service.get_conversation_history_page_before(
        session_id,
        before_message_order=before_message_order,
        limit=limit,
    )


@router.get("/history/{session_id}/token-ledger", response_model=TokenLedgerHistoryResponse)
async def get_token_ledger_history(
    session_id: UUID,
    limit: int = Query(default=200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    current_user = auth_context.user
    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=session_id)
    service = _get_persistence_service(db, current_user)
    return await service.get_token_ledger_history(session_id=session_id, limit=limit)


@router.post("/sessions/{session_id}/compact", response_model=SessionCompactionResponse)
async def compact_conversation_session(
    session_id: UUID,
    payload: ManualSessionCompactionRequest,
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    current_user = auth_context.user
    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=session_id)
    service = _get_persistence_service(db, current_user)
    return await service.compact_session(session_id, payload)


@router.get("/sessions/{session_id}/planning", response_model=SessionPlanningProjectionResponse)
async def get_conversation_session_planning_projection(
    session_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    """Return the session-scoped live planning read-model for Studio."""
    current_user = auth_context.user
    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=session_id)
    session_meta = await crud_chat_session.get_session(db, session_id)
    if not session_meta or session_meta.user_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")

    planning_projection = await build_session_planning_projection(
        db,
        current_user.user_id,
        session_id,
        ai_instance_id=getattr(session_meta, "ai_instance_id", None),
        source="session_planning_endpoint",
    )
    return SessionPlanningProjectionResponse(session_id=session_id, planning_projection=planning_projection)


@router.get("/sessions/{session_id}/collaboration", response_model=SessionCollaborationResponse)
async def get_conversation_session_collaboration(
    session_id: UUID,
    history_limit: int = Query(default=100, ge=1, le=MAX_CONVERSATION_HISTORY_OPEN_LIMIT),
    activity_limit: int = Query(default=50, ge=1, le=100),
    worker_limit: int = Query(default=20, ge=1, le=20),
    worker_scan_limit: int = Query(default=240, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    """Return one authenticated session-scoped collaboration read-model."""

    current_user = auth_context.user
    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=session_id)
    session_meta = await crud_chat_session.get_session(db, session_id)
    if not session_meta or session_meta.user_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")

    projection = await build_session_collaboration_projection(
        persistence_service=_get_persistence_service(db, current_user),
        db=db,
        user_id=current_user.user_id,
        session_id=session_id,
        lead_ai_instance_id=getattr(session_meta, "ai_instance_id", None),
        history_limit=history_limit,
        activity_limit=activity_limit,
        worker_limit=worker_limit,
        worker_scan_limit=worker_scan_limit,
        logger=logger,
    )
    return SessionCollaborationResponse.model_validate(projection)


@router.post("/sessions/{session_id}/goal", response_model=SessionGoalLifecycleResponse)
async def update_session_goal_lifecycle(
    session_id: UUID,
    payload: SessionGoalLifecycleRequest,
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    """Mutate the current session active goal through the session planning scope owner.

    This endpoint is deliberately a narrow adapter over the canonical planning
    tool state owner (`PlanningScope.plan_data` with `scope_key=session:<id>`).
    Studio lifecycle controls must use this scoped path instead of the generic
    `/utcp/execute` plan surface.
    """
    current_user = auth_context.user
    session_meta = await crud_chat_session.get_session(db, session_id)
    if not session_meta or session_meta.user_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")
    if auth_context.bound_ai_instance_id is not None and session_meta.ai_instance_id != auth_context.bound_ai_instance_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AI token cannot access this session.",
        )

    result = await planning_plan(
        action="goal",
        scope="session",
        session_id=str(session_id),
        goal_action=payload.action,
        goal_id=payload.goal_id,
        notes=payload.notes,
        view="full",
        return_plan=False,
        _context={
            "db": db,
            "user_id": str(current_user.user_id),
            "session_id": str(session_id),
            "ai_instance_id": str(getattr(session_meta, "ai_instance_id", "") or "") or None,
        },
    )
    success = bool(result.get("ok") or result.get("success")) if isinstance(result, dict) else False
    if success:
        commit = getattr(db, "commit", None)
        if callable(commit):
            await commit()
    else:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            await rollback()

    result_payload = result if isinstance(result, dict) else {"error": "invalid planning result"}
    goal_snapshot = result_payload.get("goal") if isinstance(result_payload.get("goal"), dict) else None
    changed = result_payload.get("changed") if isinstance(result_payload.get("changed"), dict) else None
    removed = bool(result_payload.get("removed"))
    noop = bool(result_payload.get("noop"))
    goal_status = result_payload.get("goal_status")
    goal_id = result_payload.get("goal_id")
    continuation_scheduled = False

    if success:
        try:
            await publish_session_sync_event(
                db,
                current_user.user_id,
                session_id,
                logger,
                source="goal_lifecycle",
                ai_instance_id=getattr(session_meta, "ai_instance_id", None),
            )
        except Exception as exc:
            logger.debug("[ConversationGoalLifecycle] session sync publish failed: %s", exc)

    if (
        success
        and payload.action == "resume"
        and str(goal_status or "").strip().lower() == "active"
        and not removed
        and not noop
    ):
        task = schedule_goal_continuation_after_terminal_persistence(
            persistence_completed=True,
            is_interrupted=False,
            world_session_id=None,
            user_id=current_user.user_id,
            session_id=session_id,
            target_ai_instance_id=getattr(session_meta, "ai_instance_id", None),
            reviewed_turn_id=None,
            reviewed_execution_id=None,
            request_metadata={"source": "studio_goal_resume", "goal_lifecycle_action": "resume"},
            terminal_status="completed",
            source="studio_goal_resume",
        )
        continuation_scheduled = task is not None

    planning_projection = None
    if success:
        try:
            planning_projection = await build_session_planning_projection(
                db,
                current_user.user_id,
                session_id,
                ai_instance_id=getattr(session_meta, "ai_instance_id", None),
                source="goal_lifecycle",
            )
        except Exception as exc:
            logger.debug("[ConversationGoalLifecycle] planning projection build failed: %s", exc)

    return SessionGoalLifecycleResponse(
        success=success,
        session_id=session_id,
        scope_key=result_payload.get("scope_key"),
        goal_action=str(result_payload.get("goal_action") or payload.action),
        goal_status=goal_status,
        goal_id=goal_id,
        goal=goal_snapshot,
        removed=removed,
        noop=noop,
        changed=changed,
        continuation_scheduled=continuation_scheduled,
        message=result_payload.get("message") or result_payload.get("error"),
        result=result_payload,
        planning_projection=planning_projection,
    )


@router.delete("/history/{session_id}")
async def delete_conversation_history(
    session_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    current_user = auth_context.user
    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=session_id)
    service = _get_persistence_service(db, current_user)
    return await service.delete_conversation_history(session_id)


def _build_next_session_tool_authorization_document(
    request: SessionToolAuthorizationUpdateRequest,
    *,
    user_id: UUID,
) -> dict[str, object]:
    raw = request.model_dump(mode="json", exclude_none=True)
    return normalize_session_authorization_document(
        {
            "schema": SESSION_AUTHORIZATION_DOCUMENT_SCHEMA,
            "schema_version": SESSION_AUTHORIZATION_DOCUMENT_VERSION,
            "revision": int(request.expected_revision) + 1,
            "rules": raw.get("rules", []),
            "updated_at": get_utc_now().isoformat(),
            "updated_by_user_id": str(user_id),
        },
        require_digest=False,
    )


async def _session_pins(db, session_id, auth_context, *, lock=False):
    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=session_id)
    try:
        state = await prompt_pins.load(db, session_id, auth_context.user.user_id,
                                       auth_context.bound_ai_instance_id, lock=lock)
    except prompt_pins.PinIntegrityError as exc:
        raise HTTPException(status_code=409, detail={"code": str(exc)}) from exc
    if state is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    return state


@router.get("/sessions/{session_id}/prompt-pins")
async def get_session_prompt_pins(
    session_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    auth_context: Annotated[ConversationAuthContext, Depends(verify_conversation_auth)],
):
    return (await _session_pins(db, session_id, auth_context)).public()


@router.put("/sessions/{session_id}/prompt-pins")
async def update_session_prompt_pins(
    session_id: UUID,
    request: prompt_pins.PromptPinRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    auth_context: Annotated[ConversationAuthContext, Depends(verify_conversation_auth)],
):
    state = await _session_pins(db, session_id, auth_context, lock=True)
    owner, ai = state.user_id, state.ai_instance_id
    try:
        next_state = state.change(request)
        await prompt_pins.save(db, next_state)
        await db.commit()
    except prompt_pins.PinConflictError as exc:
        await db.rollback()
        current = await prompt_pins.load(db, session_id, owner, ai)
        raise HTTPException(status_code=409, detail={
            "code": f"session_prompt_pins_{exc}",
            "current_document": current.public() if current else None,
        }) from exc
    return next_state.public()


@router.get(
    "/sessions/{session_id}/tool-authorization",
    response_model=SessionToolAuthorizationDocumentResponse,
)
async def get_session_tool_authorization(
    session_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    await _enforce_bound_session_access(
        db=db,
        auth_context=auth_context,
        session_id=session_id,
    )
    try:
        document = await get_session_tool_authorization_document(
            db,
            session_id=session_id,
        )
    except AuthorizationPolicyDocumentError as exc:
        raise tool_authorization_http_error(
            status_code=status.HTTP_409_CONFLICT,
            code="session_tool_authorization_stored_document_invalid",
            message="The stored session authorization document failed integrity validation.",
            reason=exc.code,
        ) from exc
    return SessionToolAuthorizationDocumentResponse(document=document)


@router.put(
    "/sessions/{session_id}/tool-authorization",
    response_model=SessionToolAuthorizationDocumentResponse,
)
async def update_session_tool_authorization(
    session_id: UUID,
    request: SessionToolAuthorizationUpdateRequest,
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    current_user = auth_context.user
    await _enforce_bound_session_access(
        db=db,
        auth_context=auth_context,
        session_id=session_id,
    )
    try:
        next_document = _build_next_session_tool_authorization_document(
            request,
            user_id=current_user.user_id,
        )
        await validate_authorization_document_scopes(
            db,
            user_id=current_user.user_id,
            document=next_document,
        )
        mutation = await update_session_tool_authorization_document(
            db,
            session_id=session_id,
            user_id=current_user.user_id,
            expected_revision=request.expected_revision,
            document=next_document,
        )
        if mutation.status == "revision_conflict":
            await db.rollback()
            raise tool_authorization_http_error(
                status_code=status.HTTP_409_CONFLICT,
                code="session_tool_authorization_revision_conflict",
                message="The active session policy revision changed; reload before saving.",
                expected_revision=request.expected_revision,
                current_revision=mutation.current_revision,
                current_document=mutation.document,
            )
        if mutation.status == "not_found":
            await db.rollback()
            raise tool_authorization_http_error(
                status_code=status.HTTP_404_NOT_FOUND,
                code="session_tool_authorization_session_not_found",
                message="The selected session does not exist.",
            )
        await db.commit()
    except HTTPException:
        await db.rollback()
        raise
    except AuthorizationPolicyDocumentError as exc:
        await db.rollback()
        raise tool_authorization_http_error(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="session_tool_authorization_document_invalid",
            message="The session authorization policy document is invalid.",
            reason=exc.code,
        ) from exc
    except ValueError as exc:
        await db.rollback()
        raise tool_authorization_http_error(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="session_tool_authorization_update_invalid",
            message="The session authorization policy update is invalid.",
            reason=str(exc),
        ) from exc
    except Exception:
        await db.rollback()
        raise
    return SessionToolAuthorizationDocumentResponse(document=mutation.document)


@router.post(
    "/sessions/{session_id}/tool-authorization/effective",
    response_model=SessionToolAuthorizationEffectiveResponse,
)
async def resolve_effective_session_tool_authorization(
    session_id: UUID,
    request: SessionToolAuthorizationEffectiveRequest,
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    current_user = auth_context.user
    await _enforce_bound_session_access(
        db=db,
        auth_context=auth_context,
        session_id=session_id,
    )
    canonical_tool = request.tool_name.strip().lower()
    canonical_action = request.action.strip().lower() if request.action is not None else None
    connector_instance_id = (
        str(request.connector_instance_id)
        if request.connector_instance_id is not None
        else None
    )
    try:
        await validate_authorization_scope(
            db,
            user_id=current_user.user_id,
            connector_instance_id=connector_instance_id,
            tool_name=canonical_tool,
            action=canonical_action,
        )
        user_document = await load_executor_authorization_document(
            db,
            current_user.user_id,
        )
        session_document = await get_session_tool_authorization_document(
            db,
            session_id=session_id,
        )
        resolved = resolve_effective_owner_authorization(
            user_document,
            session_document,
            tool_name=canonical_tool,
            action=canonical_action,
            connector_instance_id=connector_instance_id,
        )
    except HTTPException:
        raise
    except AuthorizationPolicyDocumentError as exc:
        raise tool_authorization_http_error(
            status_code=status.HTTP_409_CONFLICT,
            code="session_tool_authorization_stored_document_invalid",
            message="A stored authorization document failed integrity validation.",
            reason=exc.code,
        ) from exc
    return SessionToolAuthorizationEffectiveResponse(**resolved)


def _resolve_entry_processor_id(ai_instance: object) -> str | None:
    """Entry processor of the AI graph (what a normal chat turn runs on)."""

    pipeline = getattr(ai_instance, "cognitive_pipeline", None)
    if not isinstance(pipeline, dict):
        return None
    nodes = pipeline.get("nodes")
    node_map = nodes if isinstance(nodes, dict) else {}
    try:
        from kait_os_main.core.orchestration.graph.analyzer import GraphAnalyzer

        entry_node_id = GraphAnalyzer(pipeline, {}).find_entry_node("text")
    except Exception:
        entry_node_id = None
    candidates = [node_map.get(entry_node_id)] if entry_node_id else []
    candidates.extend(node_map.values())
    for node in candidates:
        if not isinstance(node, dict):
            continue
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        processor_id = data.get("processorId") or data.get("processor_id") or node.get("processor_id")
        if isinstance(processor_id, str) and processor_id.strip():
            return processor_id.strip()
    return None


async def _load_session_execution_defaults(
    db: AsyncSession,
    ai_instance: object,
) -> tuple[SessionExecutionDefaults, str | None]:
    processor_id = _resolve_entry_processor_id(ai_instance)
    if not processor_id:
        return SessionExecutionDefaults(), None
    try:
        processor = await crud_cognitive_architecture.get_processor(db, UUID(processor_id))
    except (TypeError, ValueError):
        processor = None
    config = getattr(processor, "config", None) if processor is not None else None
    resolved = resolve_processor_execution_defaults(config)
    return (
        SessionExecutionDefaults(
            processor_id=processor_id,
            model=resolved["model"],
            provider=resolved["provider"],
            effort=resolved["effort"],
            show_reasoning=resolved["show_reasoning"],
        ),
        resolved["provider"],
    )


async def _list_session_execution_models(db: AsyncSession, user_id: UUID) -> list[SessionExecutionModelOption]:
    from kait_os_main.services.execution.auxiliary_models import list_auxiliary_models

    entries = await list_auxiliary_models(db, user_id=user_id)
    options: list[SessionExecutionModelOption] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        projected = {key: entry.get(key) for key in ("id", "provider", "model", "label")}
        if not all(isinstance(value, str) and value for value in projected.values()):
            continue
        options.append(SessionExecutionModelOption(**projected))
    return options


@router.get("/sessions/{session_id}/execution-override", response_model=SessionExecutionOverrideDocumentResponse)
async def get_session_execution_override(
    session_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    await _enforce_bound_session_access(
        db=db,
        auth_context=auth_context,
        session_id=session_id,
        allow_unmaterialized=True,
    )
    try:
        document = await get_session_execution_override_document(db, session_id=session_id)
    except SessionExecutionOverrideDocumentError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "session_execution_override_stored_document_invalid", "reason": exc.code},
        ) from exc
    return SessionExecutionOverrideDocumentResponse(document=document)


@router.put("/sessions/{session_id}/execution-override", response_model=SessionExecutionOverrideDocumentResponse)
async def update_session_execution_override(
    session_id: UUID,
    request: SessionExecutionOverrideUpdateRequest,
    ai_instance_id: UUID | None = Query(default=None, description="Draft session AI binding when materializing"),
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    current_user = auth_context.user
    await _enforce_bound_session_access(
        db=db,
        auth_context=auth_context,
        session_id=session_id,
        allow_unmaterialized=True,
    )
    if ai_instance_id is not None:
        _enforce_bound_ai_access(auth_context, ai_instance_id)

    try:
        if request.model_id is not None:
            options = await _list_session_execution_models(db, current_user.user_id)
            if request.model_id.strip().lower() not in {option.id for option in options}:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail={"code": "session_execution_override_unknown_model"},
                )
        next_document = normalize_session_execution_override_document(
            {
                "schema": SESSION_EXECUTION_OVERRIDE_SCHEMA,
                "schema_version": SESSION_EXECUTION_OVERRIDE_VERSION,
                "revision": int(request.expected_revision) + 1,
                "model_id": request.model_id,
                "effort": request.effort,
                "approval_mode": request.approval_mode,
                "updated_at": get_utc_now().isoformat(),
                "updated_by_user_id": str(current_user.user_id),
            },
            require_digest=False,
        )

        # A draft session id exists before the first turn; materialize its
        # ChatSession row so the override has a durable parent.
        existing = await crud_chat_session.get_session(db, session_id)
        if existing is None:
            if ai_instance_id is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={"code": "session_execution_override_session_not_found"},
                )
            ai_instance = await crud_cognitive_architecture.get_ai_instance(db, ai_instance_id)
            if ai_instance is None or ai_instance.user_id != current_user.user_id:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI instance not found.")
            await crud_chat_session.upsert_session(
                db,
                session_id=session_id,
                user_id=current_user.user_id,
                ai_instance_id=ai_instance_id,
            )

        mutation = await update_session_execution_override_document(
            db,
            session_id=session_id,
            user_id=current_user.user_id,
            expected_revision=request.expected_revision,
            document=next_document,
        )
        if mutation.status == "revision_conflict":
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "session_execution_override_revision_conflict",
                    "current_revision": mutation.current_revision,
                    "current_document": mutation.document,
                },
            )
        if mutation.status == "not_found":
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "session_execution_override_session_not_found"},
            )
        await db.commit()
    except HTTPException:
        await db.rollback()
        raise
    except SessionExecutionOverrideDocumentError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "session_execution_override_document_invalid", "reason": exc.code},
        ) from exc
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "session_execution_override_update_invalid", "reason": str(exc)},
        ) from exc
    except Exception:
        await db.rollback()
        raise
    return SessionExecutionOverrideDocumentResponse(document=mutation.document)


@router.get("/execution-options", response_model=SessionExecutionOptionsResponse)
async def get_session_execution_options(
    ai_instance_id: UUID = Query(..., description="AI instance whose entry processor defaults are shown"),
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    current_user = auth_context.user
    _enforce_bound_ai_access(auth_context, ai_instance_id)
    ai_instance = await crud_cognitive_architecture.get_ai_instance(db, ai_instance_id)
    if ai_instance is None or ai_instance.user_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI instance not found.")

    defaults, provider = await _load_session_execution_defaults(db, ai_instance)
    efforts: list[SessionExecutionEffortOption] = []
    if provider:
        try:
            from kait_os_main.services.system.provider_manifest_catalog import llm_connection_manifests

            manifest = llm_connection_manifests().get(provider) or {}
            efforts = [SessionExecutionEffortOption(**item) for item in ordered_effort_options(manifest)]
        except Exception:
            efforts = []
    models = await _list_session_execution_models(db, current_user.user_id)
    return SessionExecutionOptionsResponse(
        defaults=defaults,
        models=models,
        efforts=efforts,
        approval_modes=list(SESSION_APPROVAL_MODES),
    )


@router.get("/sessions/{session_id}/runtime")
async def get_conversation_session_runtime(
    session_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    """
    세션의 활성 execution 상태를 조회한다.
    프론트의 스트림 구독 상태와 독립적인 서버 진실 소스다.
    """
    current_user = auth_context.user
    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=session_id)
    service = _get_persistence_service(db, current_user)
    return await service.get_session_runtime_status(session_id)


@router.get("/sessions/{session_id}/activity/background-tasks")
async def get_conversation_session_background_task_activity(
    session_id: UUID,
    task_id: Annotated[
        list[Annotated[str, Query(min_length=1, max_length=128)]],
        Query(min_length=1, max_length=MAX_BACKGROUND_TASK_ACTIVITY_IDS),
    ],
    db: Annotated[AsyncSession, Depends(get_db)],
    auth_context: Annotated[ConversationAuthContext, Depends(verify_conversation_auth)],
) -> dict[str, str]:
    """Resolve visible ACKs without exposing hidden wake messages or their results."""
    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=session_id)
    return await get_session_background_task_activity(
        db, user_id=auth_context.user.user_id, session_id=session_id, task_ids=task_id,
    )


@router.get("/sessions/{session_id}/activity/generate")
async def get_conversation_session_generate_activity(
    session_id: UUID,
    task_id: Annotated[list[UUID], Query(min_length=1, max_length=50)],
    db: Annotated[AsyncSession, Depends(get_db)],
    auth_context: Annotated[ConversationAuthContext, Depends(verify_conversation_auth)],
) -> dict[str, str]:
    """Resolve visible Generate ACKs even when a stopped or replaced parent has no wake message."""
    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=session_id)
    return await get_session_generate_activity(
        db, user_id=auth_context.user.user_id, session_id=session_id, task_ids=task_id,
    )


@router.get(
    "/sessions/{session_id}/activity/workers",
    response_model=SessionWorkerActivityResponse,
)
async def get_conversation_session_worker_activity(
    session_id: UUID,
    limit: int = Query(default=20, ge=1, le=20),
    scan_limit: int = Query(default=200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    """현재 세션이 AI network/delegate_task로 호출한 worker activity를 조회한다."""

    current_user = auth_context.user
    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=session_id)
    workers = await list_delegated_worker_activity_for_session(
        db=db,
        user_id=current_user.user_id,
        session_id=session_id,
        limit=limit,
        scan_limit=scan_limit,
    )
    return SessionWorkerActivityResponse(
        session_id=session_id,
        workers=workers,
    )


@router.get(
    "/sessions/{session_id}/activity/actors",
    response_model=SessionObservedActorResponse,
)
async def get_conversation_session_observed_actors(
    session_id: UUID,
    scan_limit: int = Query(
        default=DEFAULT_SESSION_OBSERVED_ACTOR_SCAN_LIMIT,
        ge=1,
        le=MAX_SESSION_OBSERVED_ACTOR_SCAN_LIMIT,
    ),
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    """Return recently observed external senders without implying membership or presence."""

    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=session_id)
    projection = await build_session_observed_actor_projection(
        db=db,
        session_id=session_id,
        scan_limit=scan_limit,
    )
    return SessionObservedActorResponse.model_validate(projection)


@router.post("/sessions/{session_id}/interrupt")
async def interrupt_conversation_session(
    session_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    """
    세션에 매핑된 활성 실행을 강제 중단한다.
    SSE 구독이 끊긴 상태에서도 즉시 취소 계약을 보장한다.
    """
    current_user = auth_context.user
    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=session_id)
    service = _get_persistence_service(db, current_user)
    return await service.interrupt_session_runtime(session_id)


@router.post("/messages/save-interrupted")
async def save_interrupted_message(
    payload: SaveInterruptedMessageRequest,
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    current_user = auth_context.user
    if payload.ai_instance_id is not None:
        _enforce_bound_ai_access(auth_context, payload.ai_instance_id)
    await _enforce_bound_session_access(db=db, auth_context=auth_context, session_id=payload.session_id)
    service = _get_persistence_service(db, current_user)
    return await service.save_interrupted_message(payload)


@router.get(
    "/messages/{message_id}/long-input",
    response_model=ChatMessageLongInputRangeResponse,
)
async def read_message_long_input(
    message_id: UUID,
    offset: int = Query(default=0, ge=0),
    max_chars: int = Query(
        default=LONG_INPUT_READ_DEFAULT_CHARS,
        ge=1,
        le=LONG_INPUT_READ_HARD_MAX_CHARS,
    ),
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    message = await _enforce_bound_message_access(
        db=db,
        auth_context=auth_context,
        message_id=message_id,
    )
    try:
        payload = await read_message_bound_long_input_asset(
            message=message,
            offset=offset,
            max_chars=max_chars,
            db=db,
            user_id=auth_context.user.user_id,
        )
        return ChatMessageLongInputRangeResponse.model_validate(payload)
    except ConversationLongInputUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": exc.code,
                "message": "Long input is unavailable.",
            },
        ) from exc
    except ConversationLongInputReadValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": exc.code,
                "message": str(exc),
            },
        ) from exc
    except ConversationLongInputIntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": exc.code,
                "message": "Long input could not be verified.",
            },
        ) from exc
    except ConversationLongInputReadError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": exc.code,
                "message": "Long input could not be read.",
            },
        ) from exc


@router.post("/messages/{message_id}/result", response_model=ChatMessageResult)
async def publish_message_result(
    message_id: UUID,
    payload: ChatMessageResultPublish,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_active_user),
):
    try:
        message = await _enforce_bound_message_access(
            db=db, auth_context=ConversationAuthContext(user=user, auth_type="jwt"), message_id=message_id,
        )
        session_id = message.session_id
        descriptor = await publish_text_result(db, message, user_id=user.user_id, **payload.model_dump())
        await db.commit()
    except ResultNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Result not found.") from exc
    except ResultConflictError as exc:
        raise HTTPException(status_code=409, detail="A different result already exists for this message.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await publish_session_sync_event(db, user.user_id, session_id, logger)
    return descriptor


def _result_content_response(descriptor, raw: bytes, *, download: bool) -> Response:
    headers = {
        "Cache-Control": "private, no-store",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "X-Content-Type-Options": "nosniff",
    }
    media = descriptor.media_type
    if download or media not in TEXT_MEDIA | IMAGE_MEDIA:
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(descriptor.filename, safe='')}"
    response_type = (
        "text/plain; charset=utf-8" if media in TEXT_MEDIA else
        media if media in IMAGE_MEDIA or media == "application/pdf" else "application/octet-stream"
    )
    return Response(raw, media_type=response_type, headers=headers)


@router.get("/messages/{message_id}/result/{result_id}", response_class=Response)
async def read_message_result(
    message_id: UUID,
    result_id: UUID,
    download: bool = False,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_active_user),
):
    try:
        message = await _enforce_bound_message_access(
            db=db, auth_context=ConversationAuthContext(user=user, auth_type="jwt"), message_id=message_id,
        )
        descriptor, raw = await read_result(db, message, user_id=user.user_id, result_id=result_id)
    except (ResultNotFoundError, HTTPException) as exc:
        if isinstance(exc, HTTPException) and exc.status_code != 404:
            raise
        raise HTTPException(status_code=404, detail="Result not found.") from exc
    except ResultConflictError as exc:
        raise HTTPException(status_code=409, detail="Result integrity could not be verified.") from exc
    return _result_content_response(descriptor, raw, download=download)


@router.get("/messages/{message_id}/result/{result_id}/download-link")
async def create_message_result_download_link(
    message_id: UUID,
    result_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_active_user),
):
    """Issue a short-lived URL that a mobile WebView can download without headers.

    A top-level WebView download cannot carry ``Authorization``, so the file was
    unreachable on Android even though the preview rendered. The ticket names this
    exact message/result/user triple, expires in minutes, and is bound by signature.
    """
    try:
        message = await _enforce_bound_message_access(
            db=db, auth_context=ConversationAuthContext(user=user, auth_type="jwt"), message_id=message_id,
        )
        descriptor, _ = await read_result(db, message, user_id=user.user_id, result_id=result_id)
    except (ResultNotFoundError, HTTPException) as exc:
        if isinstance(exc, HTTPException) and exc.status_code != 404:
            raise
        raise HTTPException(status_code=404, detail="Result not found.") from exc
    except ResultConflictError as exc:
        raise HTTPException(status_code=409, detail="Result integrity could not be verified.") from exc
    ticket = issue_result_download_ticket(
        user_id=user.user_id, message_id=message_id, result_id=result_id,
    )
    return {
        "path": (
            f"/api/v1/conversation/messages/{message_id}/result/{result_id}"
            f"/download?ticket={quote(ticket, safe='')}"
        ),
        "filename": descriptor.filename,
        "media_type": descriptor.media_type,
        "expires_in": int(TICKET_TTL_SECONDS),
    }


@router.get("/messages/{message_id}/result/{result_id}/download", response_class=Response)
async def download_message_result_with_ticket(
    message_id: UUID,
    result_id: UUID,
    ticket: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    """Serve one result to a ticket holder. Always an attachment, never inline."""
    try:
        ticket_user_id, ticket_message_id, ticket_result_id = verify_result_download_ticket(ticket)
    except ResultDownloadTicketError as exc:
        raise HTTPException(status_code=401, detail="Invalid download ticket.") from exc
    if (ticket_message_id, ticket_result_id) != (message_id, result_id):
        raise HTTPException(status_code=403, detail="Download ticket does not match this result.")
    user = await db.get(User, ticket_user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="Invalid download ticket.")
    try:
        message = await _enforce_bound_message_access(
            db=db, auth_context=ConversationAuthContext(user=user, auth_type="jwt"), message_id=message_id,
        )
        descriptor, raw = await read_result(db, message, user_id=user.user_id, result_id=result_id)
    except (ResultNotFoundError, HTTPException) as exc:
        if isinstance(exc, HTTPException) and exc.status_code != 404:
            raise
        raise HTTPException(status_code=404, detail="Result not found.") from exc
    except ResultConflictError as exc:
        raise HTTPException(status_code=409, detail="Result integrity could not be verified.") from exc
    return _result_content_response(descriptor, raw, download=True)

@router.put("/messages/{message_id}")
async def update_message(
    message_id: UUID,
    payload: ChatMessageUpdate,
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    current_user = auth_context.user
    await _enforce_bound_message_access(db=db, auth_context=auth_context, message_id=message_id)
    service = _get_persistence_service(db, current_user)
    return await service.update_message(message_id, payload)


@router.delete("/messages/{message_id}")
async def delete_message(
    message_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    current_user = auth_context.user
    await _enforce_bound_message_access(db=db, auth_context=auth_context, message_id=message_id)
    service = _get_persistence_service(db, current_user)
    return await service.delete_message(message_id)


@router.delete("/turn/{message_id}")
async def delete_conversation_turn(
    message_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    current_user = auth_context.user
    await _enforce_bound_message_access(db=db, auth_context=auth_context, message_id=message_id)
    service = _get_persistence_service(db, current_user)
    return await service.delete_conversation_turn(message_id)


@router.post("/voice")
async def handle_voice_input(
    ai_instance_id: UUID = Form(...),
    session_id: UUID | None = Form(None),
    session_seed: UUID | None = Form(None),
    audio: UploadFile = File(...),
    format: str | None = Form("webm"),
    background_tasks: BackgroundTasks = BackgroundTasks(),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth_sse),
):
    """음성 입력 처리 (STT 후 일반 대화 흐름으로 연결)."""
    try:
        current_user = auth_context.user
        _enforce_bound_ai_access(auth_context, ai_instance_id)
        audio_bytes = await audio.read()
        orchestration = _get_orchestration_service()
        return await orchestration.stream_voice_input(
            ai_instance_id=ai_instance_id,
            session_id=session_id,
            session_seed=session_seed,
            audio_bytes=audio_bytes,
            audio_format=format,
            background_tasks=background_tasks,
            current_user=current_user,
        )

    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Voice input processing error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"음성 처리 실패: {str(exc)}") from exc


@router.post("/test-stt")
async def test_stt(
    audio: UploadFile = File(...),
    stt_engine: str = Form("generic"),
    stt_api_key: str | None = Form(None),
    stt_base_url: str | None = Form(None),
    stt_model: str | None = Form(None),
    stt_language: str | None = Form(None),
    stt_prompt: str | None = Form(None),
    stt_task: str | None = Form(None),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    """STT 엔진 테스트."""
    try:
        current_user = auth_context.user
        audio_bytes = await audio.read()

        audio_format = "webm"
        if audio.filename:
            ext = audio.filename.split(".")[-1].lower()
            if ext in ["wav", "mp3", "m4a", "webm", "ogg"]:
                audio_format = ext

        voice_service = VoiceService(db=None, user=current_user)
        return await voice_service.transcribe_audio(
            audio_bytes,
            audio_format=audio_format,
            stt_engine=stt_engine,
            stt_api_key=stt_api_key,
            stt_base_url=stt_base_url,
            stt_model=stt_model,
            stt_language=stt_language,
            stt_prompt=stt_prompt,
            stt_task=stt_task,
        )

    except HTTPException:
        raise
    except Exception as exc:
        logger.error("STT test failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/voice/tts")
async def handle_voice_input_with_tts(
    ai_instance_id: UUID = Form(...),
    session_id: UUID | None = Form(None),
    session_seed: UUID | None = Form(None),
    audio: UploadFile | None = File(None),
    user_message: str | None = Form(None),
    capture_id: str | None = Form(None, max_length=128),
    turn_id: str | None = Form(None, max_length=128),
    format: str | None = Form("webm"),
    tts_engine_name: str | None = Form(None),
    tts_voice_name: str | None = Form(None),
    tts_api_key: str | None = Form(None),
    tts_base_url: str | None = Form(None),
    tts_model: str | None = Form(None),
    stt_engine_name: str | None = Form(None),
    stt_api_key: str | None = Form(None),
    stt_base_url: str | None = Form(None),
    stt_model: str | None = Form(None),
    stt_language: str | None = Form(None),
    stt_prompt: str | None = Form(None),
    stt_task: str | None = Form(None),
    attachments: str | None = Form(None, max_length=20 * 1024 * 1024),
    metadata: str | None = Form(None, max_length=64 * 1024),
    background_tasks: BackgroundTasks = BackgroundTasks(),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth_short),
):
    """음성(STT) -> 인지 파이프라인 -> TTS 오디오 스트리밍."""
    try:
        current_user = auth_context.user
        _enforce_bound_ai_access(auth_context, ai_instance_id)
        transcribed_text: str | None = None
        stt_latency_ms: float | None = None
        turn_started_at = time.perf_counter()
        input_metadata: dict[str, object] = {"voice_mode": True}
        try:
            normalized_capture_id = normalize_voice_correlation_id(capture_id, field_name="capture_id")
            normalized_turn_id = normalize_voice_correlation_id(turn_id, field_name="turn_id") or str(uuid4())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        parsed_attachments = None

        if metadata:
            try:
                parsed_metadata = json.loads(metadata)
            except json.JSONDecodeError as exc:
                raise HTTPException(status_code=400, detail="metadata must be valid JSON") from exc
            if not isinstance(parsed_metadata, dict):
                raise HTTPException(status_code=400, detail="metadata must be a JSON object")
            input_metadata.update(sanitize_public_request_metadata(parsed_metadata))
            input_metadata["voice_mode"] = True
        input_metadata["voice_capture_id"] = normalized_capture_id
        input_metadata["voice_turn_id"] = normalized_turn_id
        input_metadata["voice_transport"] = "http"

        if attachments:
            try:
                parsed_attachments = json.loads(attachments)
                logger.info("Voice mode with %s attachments", len(parsed_attachments))
            except json.JSONDecodeError as exc:
                logger.warning("Failed to parse attachments JSON: %s", exc)

        orchestration = _get_orchestration_service()
        session_id = await orchestration.resolve_personal_session_id_with_seed(
            owner_id=current_user.user_id,
            session_id=session_id,
            session_seed=session_seed,
        )
        playback_id = str(uuid4())
        voice_service = VoiceService(db=None, user=current_user)
        await voice_service.register_playback_binding(
            playback_id=playback_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=current_user.user_id,
            capture_id=normalized_capture_id,
            turn_id=normalized_turn_id,
            transport="http",
        )

        if audio is not None:
            audio_bytes = await audio.read()
            if audio_bytes and len(audio_bytes) > 2000:
                input_metadata["original_format"] = format

                stt_start = time.perf_counter()
                with voice_observation_scope(
                    capture_id=normalized_capture_id,
                    turn_id=normalized_turn_id,
                    playback_id=playback_id,
                    transport="http",
                    user_id=str(current_user.user_id),
                    session_id=str(session_id),
                    ai_instance_id=str(ai_instance_id),
                    attempt_started_monotonic_ns=int(turn_started_at * 1_000_000_000),
                    fields={"voice_pipeline": "conversation_tts"},
                ):
                    result = await voice_service.transcribe_audio(
                        audio_bytes,
                        audio_format=format,
                        stt_engine=stt_engine_name,
                        stt_api_key=stt_api_key,
                        stt_base_url=stt_base_url,
                        stt_model=stt_model,
                        stt_language=stt_language,
                        stt_prompt=stt_prompt,
                        stt_task=stt_task,
                    )
                stt_latency_ms = (time.perf_counter() - stt_start) * 1000
                transcribed_text = result.get("text")
                input_metadata["stt_language"] = result.get("language")
        elif user_message and user_message.strip():
            transcribed_text = user_message.strip()
            input_metadata["original_format"] = "text"

        if not transcribed_text:
            raise HTTPException(status_code=400, detail="음성 인식 결과가 없습니다.")

        request = ConversationTurnRequest(
            ai_instance_id=ai_instance_id,
            session_id=session_id,
            session_seed=session_seed or session_id,
            user_message=transcribed_text,
            attachments=parsed_attachments,
            metadata=input_metadata,
            input_type="voice",
        )

        headers = {
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "X-Session-Id": str(session_id),
            "X-Voice-Playback-Id": playback_id,
            "X-Voice-Turn-Id": normalized_turn_id,
            "X-Voice-Capture-Id": normalized_capture_id or "",
            "Access-Control-Expose-Headers": "X-Session-Id, X-Voice-Playback-Id, X-Voice-Turn-Id, X-Voice-Capture-Id",
        }

        async def audio_generator():
            async for chunk in voice_service.stream_with_tts(
                request=request,
                background_tasks=background_tasks,
                playback_id=playback_id,
                transport="http",
                capture_id=normalized_capture_id,
                turn_id=normalized_turn_id,
                interrupt_mode="save",
                stt_latency_ms=stt_latency_ms,
                turn_started_at=turn_started_at,
                tts_engine_name=tts_engine_name,
                tts_voice_name=tts_voice_name,
                tts_api_key=tts_api_key,
                tts_base_url=tts_base_url,
                tts_model=tts_model,
            ):
                yield chunk

        return StreamingResponse(audio_generator(), media_type="application/octet-stream", headers=headers)

    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Voice input with TTS error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"음성 TTS 처리 실패: {str(exc)}") from exc


@router.post("/voice/observation", response_model=VoiceObservationResponse)
async def record_voice_observation(
    payload: VoiceObservationRequest,
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    """Admit one content-free browser voice fact for an owned playback."""

    current_user = auth_context.user
    try:
        capture_id = normalize_voice_correlation_id(payload.capture_id, field_name="capture_id")
        turn_id = normalize_voice_correlation_id(payload.turn_id, field_name="turn_id")
        playback_id = normalize_voice_correlation_id(payload.playback_id, field_name="playback_id")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not turn_id or not playback_id:
        raise HTTPException(status_code=400, detail="turn_id and playback_id are required")

    binding = await VoiceService.resolve_playback_observation_binding(
        playback_id=playback_id,
        user_id=current_user.user_id,
    )
    expected_turn_id = binding.get("turn_id")
    expected_capture_id = binding.get("capture_id")
    expected_transport = binding.get("transport")
    if turn_id != expected_turn_id:
        raise HTTPException(status_code=409, detail="voice observation turn binding mismatch")
    if capture_id != expected_capture_id:
        raise HTTPException(status_code=409, detail="voice observation capture binding mismatch")
    if payload.transport != expected_transport:
        raise HTTPException(status_code=409, detail="voice observation transport binding mismatch")

    try:
        emit_client_voice_observation(
            event=payload.event,
            capture_id=expected_capture_id or capture_id,
            turn_id=expected_turn_id or turn_id,
            playback_id=playback_id,
            transport=expected_transport or payload.transport,
            client_monotonic_ms=payload.client_monotonic_ms,
            client_time_origin_ms=payload.client_time_origin_ms,
            user_id=str(current_user.user_id),
            session_id=binding.get("session_id"),
            ai_instance_id=binding.get("ai_instance_id"),
            fields=payload.fields.model_dump(exclude_none=True),
        )
    except Exception:
        logger.warning(
            "Voice observation write failed: event=%s playback_id=%s",
            payload.event,
            playback_id,
            exc_info=True,
        )
    return VoiceObservationResponse()


@router.post("/voice/playback-ack", response_model=VoicePlaybackAckResponse)
async def resolve_voice_playback_ack(
    payload: VoicePlaybackAckRequest,
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    """클라이언트 재생 ACK를 서버 텍스트 상태와 동기화."""
    current_user = auth_context.user
    result = await VoiceService.resolve_playback_ack(
        playback_id=payload.playback_id,
        user_id=current_user.user_id,
        played_segment_ids=payload.played_segment_ids,
        active_segment_id=payload.active_segment_id,
        active_elapsed_ms=payload.active_elapsed_ms,
        active_total_ms=payload.active_total_ms,
    )
    return VoicePlaybackAckResponse(**result)


@router.get("/voice/slo")
async def get_voice_slo_summary(
    window: int = Query(default=50, ge=1, le=500),
    session_id: UUID | None = Query(default=None),
    auth_context: ConversationAuthContext = Depends(verify_conversation_auth),
):
    """음성 SLO 요약 (최근 윈도우)."""
    from kait_os_main.services.conversation.voice_slo_service import get_voice_slo_service

    current_user = auth_context.user
    return await get_voice_slo_service().get_summary(
        user_id=str(current_user.user_id),
        window=window,
        session_id=str(session_id) if session_id else None,
    )


@router.websocket("/ws")
async def websocket_conversation_stream(websocket: WebSocket):
    """WebSocket을 통한 대화 스트리밍."""
    ws_service = WebSocketService()
    await ws_service.run_conversation_loop(websocket)


@router.websocket("/voice/ws")
async def websocket_voice_stream(websocket: WebSocket):
    """음성 전용 WebSocket (full-duplex)."""
    ws_service = WebSocketService()
    await ws_service.run_voice_loop(websocket)
