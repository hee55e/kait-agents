"""Context visibility API routes."""

from __future__ import annotations

import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.context_visibility import (
    ContextVisibilityRequest,
    ContextVisibilityResponse,
    TokenMetrics,
)
from kait_os_main.services.system.authn import get_current_user
from ..runtime import ContextVisibilityService

logger = logging.getLogger(__name__)

router = APIRouter(
    responses={404: {"description": "Not found"}},
)


@router.post("/state", response_model=ContextVisibilityResponse)
async def get_context_state(
    request: ContextVisibilityRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """AI 인스턴스의 컨텍스트 상태 조회."""
    try:
        service = ContextVisibilityService(db, current_user)
        state = await service.get_ai_instance_context_state(
            ai_instance_id=request.ai_instance_id,
            session_id=request.session_id,
            include_breakdown=request.include_breakdown,
        )
        return ContextVisibilityResponse(success=True, data=state, message="Context state retrieved successfully")
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error getting context state: %s", exc)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc


@router.get("/processor/{processor_id}/metrics", response_model=TokenMetrics)
async def get_processor_metrics(
    processor_id: UUID,
    session_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """특정 프로세서의 토큰 메트릭 조회."""
    try:
        service = ContextVisibilityService(db, current_user)
        return await service.get_processor_token_metrics(processor_id=processor_id, session_id=session_id)
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error getting processor metrics: %s", exc)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc


@router.get("/ai-instance/{ai_instance_id}/summary")
async def get_ai_instance_token_metrics(
    ai_instance_id: UUID,
    session_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """AI 인스턴스 토큰 사용량 요약."""
    try:
        service = ContextVisibilityService(db, current_user)
        return await service.get_ai_instance_token_metrics_summary(ai_instance_id=ai_instance_id, session_id=session_id)
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error getting token metrics: %s", exc)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc
