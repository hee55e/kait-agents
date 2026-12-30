from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.market_ai_instance_readiness import (
    MarketAIInstanceBulkReadinessRequest,
    MarketAIInstanceBulkReadinessResponse,
    MarketAIInstanceProductReadinessResponse,
)
from kait_os_main.services.market.ai_instance_readiness_service import (
    MarketAIInstanceAccessDeniedError,
    MarketAIInstanceNotFoundError,
    MarketInvalidReadinessRequestError,
    get_owned_ai_instance_bulk_readiness,
    get_owned_ai_instance_product_readiness,
)
from kait_os_main.services.market.catalog_query_service import (
    MarketCatalogUnavailableError,
    MarketPublicProductNotFoundError,
)
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter()


def _raise_service_http_error(exc: Exception) -> None:
    if isinstance(exc, MarketCatalogUnavailableError):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    if isinstance(exc, MarketInvalidReadinessRequestError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if isinstance(exc, MarketAIInstanceNotFoundError | MarketPublicProductNotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if isinstance(exc, MarketAIInstanceAccessDeniedError):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    raise exc


@router.get(
    "/readiness/ai-instances/{ai_instance_id}/products/{slug}",
    response_model=MarketAIInstanceProductReadinessResponse,
)
async def get_market_ai_instance_product_readiness(
    ai_instance_id: UUID,
    slug: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> MarketAIInstanceProductReadinessResponse:
    try:
        return await get_owned_ai_instance_product_readiness(
            db=db,
            user_id=current_user.user_id,
            ai_instance_id=ai_instance_id,
            slug=slug,
        )
    except Exception as exc:  # pragma: no cover - exercised by concrete branches in tests
        _raise_service_http_error(exc)


@router.post(
    "/readiness/ai-instances/{ai_instance_id}/bulk",
    response_model=MarketAIInstanceBulkReadinessResponse,
)
async def get_market_ai_instance_bulk_readiness(
    ai_instance_id: UUID,
    request: MarketAIInstanceBulkReadinessRequest,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> MarketAIInstanceBulkReadinessResponse:
    try:
        return await get_owned_ai_instance_bulk_readiness(
            db=db,
            user_id=current_user.user_id,
            ai_instance_id=ai_instance_id,
            slugs=request.slugs,
        )
    except Exception as exc:  # pragma: no cover - exercised by concrete branches in tests
        _raise_service_http_error(exc)
