# 파일명: routers/ai_creator.py
"""
AI Creator API

Phase 6: Natural Language Interface
자연어로 AI Instance를 생성하는 API
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.ai_creator import ChatRequest, ChatResponse, CreateAIRequest, CreateAIResponse
from kait_os_main.services.ai.ai_creator import AICreator
from kait_os_main.services.system.authn import get_current_active_user

logger = logging.getLogger(__name__)
router = APIRouter()


# ============================================================================
# API Endpoints
# ============================================================================


@router.post("/create", response_model=CreateAIResponse)
async def create_ai_from_natural_language(
    request: CreateAIRequest, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """
    자연어로 AI Instance 생성

    사용자의 자연어 요청을 받아 완성된 AI Instance를 자동으로 생성합니다.

    ## 전체 흐름

    1. **의도 파싱**: 자연어 → 구조화된 의도 (도메인, 기능, 제약사항)
    2. **템플릿 검색**: 유사한 고품질 템플릿 검색 (Memory System 활용)
    3. **그래프 생성**: 템플릿 기반 또는 LLM 기반 그래프 생성
    4. **AI 생성**: ProcessorUnit 생성 및 AI Instance 저장

    ## 예시 요청

    ```json
    {
        "message": "고객 문의에 응대하고, FAQ면 자동응답하고, 복잡한 건 상담원에게 전달하는 AI 만들어줘",
        "options": {
            "preferred_model": "gpt-4o",
            "max_nodes": 5
        }
    }
    ```

    ## 응답

    생성된 AI Instance 정보와 테스트 URL을 반환합니다.

    Args:
        request: AI 생성 요청 (자연어 메시지 + 옵션)
        db: 데이터베이스 세션
        current_user: 현재 사용자

    Returns:
        CreateAIResponse: 생성된 AI 정보

    Raises:
        HTTPException: 생성 실패 시
    """
    try:
        logger.info(f"[AICreatorAPI] Create request from user {current_user.user_id}: {request.message[:100]}...")

        creator = AICreator(db)
        result = await creator.create(
            user_request=request.message, user_id=current_user.user_id, options=request.options
        )

        logger.info(
            f"[AICreatorAPI] AI created successfully: {result.ai_instance_id}, quality={result.predicted_quality:.2f}"
        )

        return result

    except ValueError as e:
        logger.error(f"[AICreatorAPI] Validation error: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error(f"[AICreatorAPI] Creation failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"AI 생성 중 오류가 발생했습니다: {str(e)}"
        )


@router.post("/chat", response_model=ChatResponse)
async def chat_create_ai(
    request: ChatRequest, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """
    대화형 AI 생성 (Conversational Creation)

    Multi-turn 대화를 통해 점진적으로 AI를 생성합니다.

    ## 흐름 예시

    1. User: "AI 만들어줘"
       KAIT: "어떤 종류의 AI를 원하시나요? (예: 고객 응대, 데이터 분석, 자동화)"

    2. User: "고객 응대"
       KAIT: "어떤 기능이 필요한가요? (예: FAQ 자동응답, 상담원 연결, 감정 분석)"

    3. User: "FAQ 자동응답이랑 상담원 연결"
       KAIT: "완성되었습니다! [AI 정보 반환]"

    ## 상태 관리

    - `session_id`로 대화 컨텍스트 유지
    - `is_complete: true`일 때 AI 생성 완료
    - `suggestions`로 다음 단계 제안

    Args:
        request: 대화 요청 (세션 ID + 메시지)
        db: 데이터베이스 세션
        current_user: 현재 사용자

    Returns:
        ChatResponse: 대화 응답 (완료 시 AI 정보 포함)

    Raises:
        HTTPException: 처리 실패 시
    """
    try:
        logger.info(f"[AICreatorAPI] Chat request from user {current_user.user_id}, session={request.session_id}")

        # TODO: ConversationalCreator 구현
        # 현재는 기본 동작으로 즉시 생성
        creator = AICreator(db)
        result = await creator.create(user_request=request.message, user_id=current_user.user_id, options=None)

        from uuid import uuid4

        return ChatResponse(
            session_id=request.session_id or uuid4(),
            message=f"AI가 생성되었습니다: {result.name}",
            is_complete=True,
            ai_instance=result,
        )

    except ValueError as e:
        logger.error(f"[AICreatorAPI] Chat validation error: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error(f"[AICreatorAPI] Chat failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"대화 처리 중 오류가 발생했습니다: {str(e)}"
        )
