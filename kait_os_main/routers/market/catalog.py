from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status

from kait_os_main.schemas.market import (
    MarketCompareResponse,
    MarketProductDetailResponse,
    MarketProductFacetResponse,
    MarketProductListResponse,
)
from kait_os_main.services.market.catalog_query_service import (
    MarketCatalogUnavailableError,
    MarketInvalidFilterError,
    MarketInvalidCompareRequestError,
    MarketPublicProductNotFoundError,
    compare_public_products,
    get_public_product_detail,
    get_public_product_facets,
    list_public_products,
)

router = APIRouter()


def _raise_service_http_error(exc: Exception) -> None:
    if isinstance(exc, MarketCatalogUnavailableError):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    if isinstance(exc, (MarketInvalidFilterError, MarketInvalidCompareRequestError)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if isinstance(exc, MarketPublicProductNotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    raise exc


@router.get("/products", response_model=MarketProductListResponse)
def list_market_products(
    q: str | None = Query(default=None),
    product_kind: str | None = Query(default=None),
    category: str | None = Query(default=None),
    capability_tag: str | None = Query(default=None),
    verification_tier: str | None = Query(default=None),
    pricing_status: str | None = Query(default=None),
    connector_supported: bool | None = Query(default=None),
    prebuilt_tool_supported: bool | None = Query(default=None),
    limit: int = Query(default=50),
    offset: int = Query(default=0),
) -> MarketProductListResponse:
    try:
        return list_public_products(
            q=q,
            product_kind=product_kind,
            category=category,
            capability_tag=capability_tag,
            verification_tier=verification_tier,
            pricing_status=pricing_status,
            connector_supported=connector_supported,
            prebuilt_tool_supported=prebuilt_tool_supported,
            limit=limit,
            offset=offset,
        )
    except Exception as exc:  # pragma: no cover - exercised by concrete branches in tests
        _raise_service_http_error(exc)


@router.get("/products/{slug}", response_model=MarketProductDetailResponse)
def get_market_product_detail(slug: str) -> MarketProductDetailResponse:
    try:
        return get_public_product_detail(slug)
    except Exception as exc:  # pragma: no cover - exercised by concrete branches in tests
        _raise_service_http_error(exc)


@router.get("/compare", response_model=MarketCompareResponse)
def compare_market_products(slug: list[str] = Query(default_factory=list)) -> MarketCompareResponse:
    try:
        return compare_public_products(slug)
    except Exception as exc:  # pragma: no cover - exercised by concrete branches in tests
        _raise_service_http_error(exc)


@router.get("/facets", response_model=MarketProductFacetResponse)
def get_market_facets() -> MarketProductFacetResponse:
    try:
        return get_public_product_facets()
    except Exception as exc:  # pragma: no cover - exercised by concrete branches in tests
        _raise_service_http_error(exc)
