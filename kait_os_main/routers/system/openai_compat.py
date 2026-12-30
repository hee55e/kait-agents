# 파일명: routers/openai_compat.py
"""
OpenAI API 호환 라우터

OpenAI의 /v1/* 엔드포인트를 제공하여 기존 OpenAI 클라이언트와 호환됩니다.
"""

import logging
import time
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.openai_compat import kait_to_openai_response, kait_to_openai_stream, openai_to_kait
from kait_os_main.core.openai_compat.request_converter import get_ai_instance_by_model_name
from kait_os_main.core.openai_compat.response_converter import (
    extract_kait_final_text,
    extract_kait_token_text,
    merge_kait_token_delta,
    parse_kait_stream_event,
)
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.crud.chat import crud_chat_session
from kait_os_main.db_models.database import AsyncSessionLocal, get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.openai_compat import (
    OpenAIChatRequest,
    OpenAIChatResponse,
    OpenAIErrorResponse,
    OpenAIModel,
    OpenAIModelList,
)
from kait_os_main.services.conversation.conversation_service import ConversationService
from kait_os_main.services.conversation.router import ConversationRouterPersistenceService
from kait_os_main.services.system.authn import (
    OpenAIAuthContext,
    verify_openai_auth,
    verify_openai_auth_short,
)

logger = logging.getLogger(__name__)

# Global /v1 ownership lives in startup.router_specs.
router = APIRouter(tags=["OpenAI Compatibility"])


@router.post(
    "/chat/completions",
    response_model=OpenAIChatResponse,
    responses={
        200: {"description": "Successful completion"},
        400: {"model": OpenAIErrorResponse},
        401: {"model": OpenAIErrorResponse},
        404: {"model": OpenAIErrorResponse},
        500: {"model": OpenAIErrorResponse},
    },
)
async def chat_completions(
    request: OpenAIChatRequest,
    background_tasks: BackgroundTasks,
    auth_context: OpenAIAuthContext = Depends(verify_openai_auth_short),
):
    """
    OpenAI Chat Completions API 호환 엔드포인트

    **인증:** Bearer 토큰 필요
    - 사용자 API 키: `Authorization: Bearer kait_dev_xxxxx` 또는 `kait_live_xxxxx`
    - AI 전용 토큰: `Authorization: Bearer kait_ai_xxxxx`

    **모델 지정:**
    - AI Instance ID (UUID)
    - AI Instance 이름
    - "default" (첫 번째 인스턴스)

    **스트리밍:**
    - `stream: true` 설정 시 Server-Sent Events로 실시간 응답

    **예시:**
    ```bash
    curl https://api.your-domain.com/v1/chat/completions \\
      -H "Authorization: Bearer kait_ai_xxxxx" \\
      -H "Content-Type: application/json" \\
      -d '{
        "model": "translator-pro",
        "messages": [{"role": "user", "content": "Hello"}],
        "stream": true
      }'
    ```

    **KAIT의 강력한 기능:**
    - 그래프 오케스트레이션 (조건부/병렬/순환 실행)
    - UTCP 도구 시스템
    - 컨텍스트 필터
    - 멀티모달 지원

    모두 OpenAI API 호출 한 번으로 실행됩니다!
    """
    current_user: User = auth_context.user
    logger.info(
        "OpenAI API call: user=%s, model=%s, stream=%s, auth_type=%s, bound_ai=%s",
        current_user.email,
        request.model,
        request.stream,
        auth_context.auth_type,
        auth_context.bound_ai_instance_id,
    )

    try:
        # 1. OpenAI → KAIT 변환 (short session)
        async with AsyncSessionLocal() as db:
            kait_request = await openai_to_kait(
                request,
                current_user,
                db,
                bound_ai_instance_id=auth_context.bound_ai_instance_id,
            )

        logger.debug(f"Converted to KAIT request: ai_instance={kait_request.ai_instance_id}")

        # 2. KAIT 서비스 실행
        if request.stream:
            # 스트리밍 응답
            logger.debug("Starting streaming response")

            async def stream_generator():
                try:
                    service = ConversationService(db=None, user=current_user)
                    kait_events = service.stream_turn(kait_request, background_tasks)
                    async for chunk in kait_to_openai_stream(kait_events, request.model):
                        yield chunk
                except Exception as e:
                    logger.exception(f"Error in stream generator: {e}")
                    # 스트리밍 중 에러는 [DONE]으로 종료
                    yield "data: [DONE]\n\n"

            return StreamingResponse(
                stream_generator(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache, no-transform",
                    "X-Accel-Buffering": "no",
                    "Connection": "keep-alive",
                },
            )
        else:
            # 비스트리밍 응답 (현재 KAIT는 주로 스트리밍 사용)
            logger.warning("Non-streaming mode requested, but KAIT primarily uses streaming")

            # 스트리밍을 모두 모아서 최종 응답 생성
            accumulated = {"final_response": "", "tool_calls": []}
            has_stream_tokens = False

            service = ConversationService(db=None, user=current_user)
            kait_events = service.stream_turn(kait_request, background_tasks)
            logger.info(f"[OpenAI Non-Stream] Starting event collection, generator type: {type(kait_events)}")

            event_count = 0
            async for event in kait_events:
                event_count += 1
                event_type, data = parse_kait_stream_event(event)
                if not event_type:
                    continue

                logger.debug(
                    "[OpenAI Non-Stream] Event #%s: type=%s, keys=%s",
                    event_count,
                    event_type,
                    list(data.keys()) if isinstance(data, dict) else [],
                )

                if event_type in {"llm_token", "content_chunk", "content", "intermediate_token", "final_chunk"}:
                    if event_type == "final_chunk" and has_stream_tokens:
                        continue

                    chunk_text = extract_kait_token_text(data)
                    merged, emitted = merge_kait_token_delta(
                        str(accumulated["final_response"]),
                        chunk_text,
                        event_type=event_type,
                    )
                    accumulated["final_response"] = merged
                    if emitted and event_type != "final_chunk":
                        has_stream_tokens = True
                    continue

                if event_type == "tool_call":
                    accumulated["tool_calls"].append(
                        {
                            "id": data.get("tool_call_id"),
                            "name": data.get("name") or data.get("tool_name"),
                            "arguments": data.get("arguments"),
                        }
                    )
                    continue

                if event_type in {"final_response", "pipeline_end", "pipeline_complete", "pipeline_interrupted"}:
                    final_resp = extract_kait_final_text(data)
                    if final_resp and len(final_resp) >= len(accumulated["final_response"]):
                        accumulated["final_response"] = final_resp

            response = await kait_to_openai_response(accumulated, request.model)
            return response

    except HTTPException:
        # FastAPI HTTPException은 그대로 재발생
        raise
    except Exception as e:
        # 예상치 못한 에러 처리
        logger.exception(f"Unexpected error in chat_completions: {e}")
        raise HTTPException(
            status_code=500,
            detail={
                "error": {
                    "message": f"Internal server error: {str(e)}",
                    "type": "internal_error",
                    "code": "internal_error",
                }
            },
        )


@router.get("/models", response_model=OpenAIModelList, responses={401: {"model": OpenAIErrorResponse}})
async def list_models(
    db: AsyncSession = Depends(get_db),
    auth_context: OpenAIAuthContext = Depends(verify_openai_auth),
):
    """
    사용자의 AI Instance 목록을 OpenAI 모델 목록 형식으로 반환

    **예시:**
    ```bash
    curl https://api.your-domain.com/v1/models \\
      -H "Authorization: Bearer kait_ai_xxxxx"
    ```

    **응답:**
    ```json
    {
      "object": "list",
      "data": [
        {
          "id": "translator-pro",
          "object": "model",
          "created": 1234567890,
          "owned_by": "kait"
        }
      ]
    }
    ```

    각 AI Instance가 하나의 "모델"로 표시됩니다.
    """
    current_user: User = auth_context.user
    logger.info(
        "List models: user=%s, auth_type=%s, bound_ai=%s",
        current_user.email,
        auth_context.auth_type,
        auth_context.bound_ai_instance_id,
    )

    try:
        # 사용자의 AI Instance 목록 조회
        if auth_context.bound_ai_instance_id is not None:
            bound = await crud_cognitive_architecture.get_ai_instance(db, auth_context.bound_ai_instance_id)
            if not bound or bound.user_id != current_user.user_id:
                raise HTTPException(
                    status_code=401,
                    detail={
                        "error": {
                            "message": "AI token is bound to an invalid AI instance.",
                            "type": "invalid_request_error",
                            "code": "invalid_ai_token",
                        }
                    },
                )
            instances = [bound]
        else:
            instances = await crud_cognitive_architecture.list_ai_instances(db, current_user.user_id)

        # OpenAI 모델 목록 형식으로 변환
        models = [
            OpenAIModel(
                id=instance.name,  # 이름을 ID로 사용
                object="model",
                created=int(time.time()),  # AIInstance에 created_at이 없으므로 현재 시간 사용
                owned_by="kait",  # 또는 프로젝트명
            )
            for instance in instances
        ]

        return OpenAIModelList(object="list", data=models)

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error listing models: {e}")
        raise HTTPException(
            status_code=500,
            detail={
                "error": {
                    "message": f"Failed to list models: {str(e)}",
                    "type": "internal_error",
                    "code": "internal_error",
                }
            },
        )


@router.get("/sessions", responses={401: {"model": OpenAIErrorResponse}})
async def list_sessions(
    model: str = Query(default="default", description="AI model(name/uuid/default)"),
    days_back: int | None = Query(default=None, ge=1),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int | None = Query(default=None, ge=0),
    db: AsyncSession = Depends(get_db),
    auth_context: OpenAIAuthContext = Depends(verify_openai_auth),
):
    """OpenAI 토큰 컨텍스트에서 AI별 세션 목록 조회."""
    current_user: User = auth_context.user
    try:
        ai_instance = await get_ai_instance_by_model_name(
            db,
            current_user.user_id,
            model,
            bound_ai_instance_id=auth_context.bound_ai_instance_id,
        )
        service = ConversationRouterPersistenceService(db=db, current_user=current_user, logger=logger)
        return await service.get_ai_instance_sessions(
            ai_instance_id=ai_instance.ai_instance_id,
            days_back=days_back,
            limit=limit,
            offset=offset,
            include_display_message_counts=True,
            include_runtime_summary=True,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error listing openai sessions: %s", exc)
        raise HTTPException(
            status_code=500,
            detail={
                "error": {
                    "message": f"Failed to list sessions: {str(exc)}",
                    "type": "internal_error",
                    "code": "internal_error",
                }
            },
        ) from exc


@router.get("/sessions/{session_id}/history", responses={401: {"model": OpenAIErrorResponse}})
async def get_session_history(
    session_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth_context: OpenAIAuthContext = Depends(verify_openai_auth),
):
    """OpenAI 토큰 컨텍스트에서 세션 히스토리 조회."""
    current_user: User = auth_context.user
    try:
        session_meta = await crud_chat_session.get_session(db, session_id)
        if not session_meta or session_meta.user_id != current_user.user_id:
            raise HTTPException(
                status_code=404,
                detail={
                    "error": {
                        "message": "Session not found.",
                        "type": "invalid_request_error",
                        "code": "session_not_found",
                    }
                },
            )

        if (
            auth_context.bound_ai_instance_id is not None
            and session_meta.ai_instance_id != auth_context.bound_ai_instance_id
        ):
            raise HTTPException(
                status_code=403,
                detail={
                    "error": {
                        "message": "AI token cannot access this session.",
                        "type": "invalid_request_error",
                        "code": "session_forbidden",
                    }
                },
            )

        service = ConversationRouterPersistenceService(db=db, current_user=current_user, logger=logger)
        return await service.get_conversation_history(session_id)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error loading openai session history: %s", exc)
        raise HTTPException(
            status_code=500,
            detail={
                "error": {
                    "message": f"Failed to load session history: {str(exc)}",
                    "type": "internal_error",
                    "code": "internal_error",
                }
            },
        ) from exc
