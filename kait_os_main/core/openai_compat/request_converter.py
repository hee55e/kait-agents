# 파일명: core/openai_compat/request_converter.py
"""
OpenAI → KAIT 요청 변환기

OpenAI API 형식을 KAIT 내부 형식으로 변환합니다.
"""

import logging
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.crud.chat import crud_chat_session
from kait_os_main.db_models.user import User
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.schemas.openai_compat import OpenAIChatRequest

logger = logging.getLogger(__name__)


def extract_requested_session_id(openai_req: OpenAIChatRequest) -> UUID | None:
    """요청 metadata에서 클라이언트 지정 세션 ID를 추출한다."""
    metadata = openai_req.metadata
    if not isinstance(metadata, dict):
        return None

    raw_value = metadata.get("kait_session_id")
    if raw_value in (None, ""):
        raw_value = metadata.get("session_id")
    if raw_value in (None, ""):
        return None

    try:
        return UUID(str(raw_value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "error": {
                    "message": "metadata.kait_session_id must be a valid UUID",
                    "type": "invalid_request_error",
                    "code": "invalid_request",
                }
            },
        ) from exc


def is_model_reference_allowed_for_bound_ai(model_name: str, ai_instance) -> bool:
    """바인딩된 AI 토큰에서 허용할 model 레퍼런스인지 확인."""
    normalized_model = (model_name or "").strip().lower()
    if not normalized_model:
        return False
    if normalized_model == "default":
        return True

    ai_id = str(ai_instance.ai_instance_id).strip().lower()
    ai_name = str(ai_instance.name).strip().lower()
    return normalized_model == ai_id or normalized_model == ai_name


async def get_ai_instance_by_model_name(
    db: AsyncSession,
    user_id: UUID,
    model_name: str,
    bound_ai_instance_id: UUID | None = None,
):
    """
    모델명 → AI Instance 매핑

    지원 형식:
    1. UUID 직접: "00000000-0000-0000-0000-000000000000"
    2. AI Instance 이름: "translator-pro", "senior-developer"
    3. 별칭: "default" (첫 번째 인스턴스)

    Args:
        db: 데이터베이스 세션
        user_id: 사용자 ID
        model_name: 모델명

    Returns:
        AIInstance 객체

    Raises:
        HTTPException 404: 모델을 찾을 수 없음
    """
    if bound_ai_instance_id is not None:
        bound_instance = await crud_cognitive_architecture.get_ai_instance(db, bound_ai_instance_id)
        if not bound_instance or bound_instance.user_id != user_id:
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

        if not is_model_reference_allowed_for_bound_ai(model_name, bound_instance):
            raise HTTPException(
                status_code=403,
                detail={
                    "error": {
                        "message": f"AI token can only use bound model '{bound_instance.name}'.",
                        "type": "invalid_request_error",
                        "code": "model_not_allowed",
                    }
                },
            )
        return bound_instance

    # 1. UUID 형식 시도
    try:
        instance_id = UUID(model_name)
        instance = await crud_cognitive_architecture.get_ai_instance(db, instance_id)
        if instance and instance.user_id == user_id:
            return instance
    except (ValueError, AttributeError):
        pass

    # 2. 사용자의 모든 AI Instance 조회
    instances = await crud_cognitive_architecture.list_ai_instances(db, user_id)

    if not instances:
        raise HTTPException(
            status_code=404,
            detail={
                "error": {
                    "message": "No AI instances found for this user. Please create one first.",
                    "type": "invalid_request_error",
                    "code": "model_not_found",
                }
            },
        )

    # 3. 이름으로 검색 (대소문자 무시)
    model_name_lower = model_name.lower()
    for instance in instances:
        if instance.name.lower() == model_name_lower:
            return instance

    # 4. 별칭 처리
    if model_name == "default":
        return instances[0]

    # 5. 찾지 못함
    available_models = [inst.name for inst in instances[:5]]  # 최대 5개만 표시
    raise HTTPException(
        status_code=404,
        detail={
            "error": {
                "message": f"Model '{model_name}' not found. Available models: {', '.join(available_models)}",
                "type": "invalid_request_error",
                "code": "model_not_found",
            }
        },
    )


async def get_or_create_session(
    db: AsyncSession,
    user_id: UUID,
    ai_instance_id: UUID,
    requested_session_id: UUID | None = None,
) -> UUID:
    """
    기존 세션 조회 또는 새 세션 생성.

    - metadata로 세션 ID가 전달되면 해당 세션을 재사용/검증합니다.
    - 전달되지 않으면 신규 세션을 생성합니다.

    Args:
        db: 데이터베이스 세션
        user_id: 사용자 ID
        ai_instance_id: AI Instance ID
        requested_session_id: 클라이언트가 지정한 세션 ID(선택)

    Returns:
        session_id: UUID
    """
    if requested_session_id is not None:
        existing = await crud_chat_session.get_session(db, requested_session_id)
        if existing is not None:
            if existing.user_id != user_id:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "error": {
                            "message": "Session does not belong to authenticated user.",
                            "type": "invalid_request_error",
                            "code": "session_forbidden",
                        }
                    },
                )
            if existing.ai_instance_id != ai_instance_id:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "error": {
                            "message": "Session belongs to a different model.",
                            "type": "invalid_request_error",
                            "code": "session_model_mismatch",
                        }
                    },
                )
            return existing.session_id

        created = await crud_chat_session.upsert_session(
            db=db,
            session_id=requested_session_id,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            name="OpenAI API Chat",
        )
        return created.session_id

    session_id = uuid4()
    session = await crud_chat_session.upsert_session(
        db=db, session_id=session_id, user_id=user_id, ai_instance_id=ai_instance_id, name="OpenAI API Chat"
    )
    return session.session_id


def extract_user_message(messages: list[Any]) -> str | list[dict[str, Any]]:
    """
    메시지 목록에서 마지막 사용자 메시지 추출

    Args:
        messages: OpenAI 메시지 목록 (Pydantic 모델 또는 dict)

    Returns:
        텍스트 또는 멀티모달 콘텐츠
    """
    # 마지막 메시지 찾기
    if not messages:
        raise HTTPException(
            status_code=400,
            detail={
                "error": {
                    "message": "messages list cannot be empty",
                    "type": "invalid_request_error",
                    "code": "invalid_request",
                }
            },
        )

    last_message = messages[-1]

    # Pydantic 모델인 경우 dict로 변환
    if hasattr(last_message, "model_dump"):
        last_message_dict = last_message.model_dump()
    else:
        last_message_dict = last_message

    # user 메시지여야 함
    if last_message_dict.get("role") != "user":
        raise HTTPException(
            status_code=400,
            detail={
                "error": {
                    "message": "Last message must be from user",
                    "type": "invalid_request_error",
                    "code": "invalid_request",
                }
            },
        )

    content = last_message_dict.get("content")

    # 텍스트 또는 멀티모달 콘텐츠
    if isinstance(content, str):
        return content
    elif isinstance(content, list):
        # 멀티모달 (텍스트 + 이미지 등)
        return content
    else:
        raise HTTPException(
            status_code=400,
            detail={
                "error": {
                    "message": "Invalid message content format",
                    "type": "invalid_request_error",
                    "code": "invalid_request",
                }
            },
        )


async def openai_to_kait(
    openai_req: OpenAIChatRequest,
    user: User,
    db: AsyncSession,
    bound_ai_instance_id: UUID | None = None,
) -> ConversationTurnRequest:
    """
    OpenAI 형식 → KAIT ConversationTurnRequest 변환

    Args:
        openai_req: OpenAI API 요청
        user: 인증된 사용자
        db: 데이터베이스 세션

    Returns:
        ConversationTurnRequest: KAIT 대화 요청

    Raises:
        HTTPException: 변환 실패 시
    """
    logger.debug(f"Converting OpenAI request to KAIT format: model={openai_req.model}")

    # 1. 모델명 → AI Instance 매핑
    ai_instance = await get_ai_instance_by_model_name(
        db,
        user.user_id,
        openai_req.model,
        bound_ai_instance_id=bound_ai_instance_id,
    )

    logger.debug(f"Mapped model '{openai_req.model}' to AI Instance: {ai_instance.ai_instance_id}")

    # 2. 세션 ID 결정
    requested_session_id = extract_requested_session_id(openai_req)
    session_id = await get_or_create_session(
        db,
        user.user_id,
        ai_instance.ai_instance_id,
        requested_session_id=requested_session_id,
    )

    logger.debug(f"Using session: {session_id}")

    # 3. 사용자 메시지 추출
    user_message = extract_user_message(openai_req.messages)

    # 4. KAIT 형식으로 변환
    kait_request = ConversationTurnRequest(
        ai_instance_id=ai_instance.ai_instance_id,
        session_id=session_id,
        user_message=user_message,
        attachments=[],  # 멀티모달 처리는 향후 확장
    )

    logger.info(
        f"Successfully converted OpenAI request: model={openai_req.model} -> ai_instance={ai_instance.ai_instance_id}"
    )

    return kait_request
