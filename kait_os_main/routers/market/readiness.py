from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.market_readiness import (
    MarketBulkReadinessRequest,
    MarketBulkReadinessResponse,
    MarketProductReadinessResponse,
)
from kait_os_main.services.market.catalog_query_service import (
    MarketCatalogUnavailableError,
    MarketPublicProductNotFoundError,
)
from kait_os_main.services.market.readiness_service import (
    MarketInvalidReadinessRequestError,
    get_public_bulk_product_readiness,
    get_public_product_readiness,
)
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter()


def _raise_service_http_error(exc: Exception) -> None:
    if isinstance(exc, MarketCatalogUnavailableError):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    if isinstance(exc, MarketInvalidReadinessRequestError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if isinstance(exc, MarketPublicProductNotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    raise exc


@router.get("/readiness/products/{slug}", response_model=MarketProductReadinessResponse)
async def get_market_product_readiness(
    slug: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> MarketProductReadinessResponse:
    try:
        return await get_public_product_readiness(db=db, user_id=current_user.user_id, slug=slug)
    except Exception as exc:  # pragma: no cover - exercised by concrete branches in tests
        _raise_service_http_error(exc)


@router.post("/readiness/bulk", response_model=MarketBulkReadinessResponse)
async def get_market_bulk_readiness(
    request: MarketBulkReadinessRequest,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> MarketBulkReadinessResponse:
    try:
        return await get_public_bulk_product_readiness(db=db, user_id=current_user.user_id, slugs=request.slugs)
    except Exception as exc:  # pragma: no cover - exercised by concrete branches in tests
        _raise_service_http_error(exc)
