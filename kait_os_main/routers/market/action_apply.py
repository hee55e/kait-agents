from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.market_action_apply import MarketActionApplyRequest, MarketActionApplyResponse
from kait_os_main.services.market.action_apply_service import (
    MarketAIInstanceAccessDeniedError,
    MarketAIInstanceNotFoundError,
    MarketCatalogUnavailableError,
    MarketInvalidActionApplyRequestError,
    MarketInvalidActionDraftRequestError,
    MarketInvalidReadinessRequestError,
    MarketPublicProductNotFoundError,
    apply_ai_instance_product_action_draft,
)
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter()


def _raise_service_http_error(exc: Exception) -> None:
    if isinstance(exc, MarketCatalogUnavailableError):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    if isinstance(exc, MarketInvalidActionApplyRequestError | MarketInvalidActionDraftRequestError | MarketInvalidReadinessRequestError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if isinstance(exc, MarketAIInstanceNotFoundError | MarketPublicProductNotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if isinstance(exc, MarketAIInstanceAccessDeniedError):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    raise exc


@router.post(
    "/apply/ai-instances/{ai_instance_id}/products/{slug}",
    response_model=MarketActionApplyResponse,
)
async def apply_market_action_draft(
    ai_instance_id: UUID,
    slug: str,
    request: MarketActionApplyRequest,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> MarketActionApplyResponse:
    try:
        return await apply_ai_instance_product_action_draft(
            db=db,
            user_id=current_user.user_id,
            ai_instance_id=ai_instance_id,
            slug=slug,
            request=request,
        )
    except Exception as exc:  # pragma: no cover - exercised by concrete branches in tests
        _raise_service_http_error(exc)
