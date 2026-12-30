"""Read-only market tools backed by the public market query service."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.tool_result_presentation import prune_null_values
from kait_os_main.services.market.catalog_query_service import (
    MarketCatalogUnavailableError,
    MarketInvalidCompareRequestError,
    MarketInvalidFilterError,
    MarketPublicProductNotFoundError,
    compare_public_products,
    get_public_product_detail,
    get_public_product_facets,
    list_public_products,
)


def _success(data: dict[str, Any]) -> dict[str, Any]:
    return prune_null_values({
        "success": True,
        "data": data,
    })


def _error(error_code: str, error_message: str) -> dict[str, Any]:
    return prune_null_values({
        "success": False,
        "error_code": error_code,
        "error_message": error_message,
    })


def _dump_model(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    raise TypeError(f"Unsupported market response model: {type(value)!r}")


def _map_market_error(error: Exception) -> dict[str, Any]:
    if isinstance(error, MarketCatalogUnavailableError):
        return _error("MARKET_CATALOG_UNAVAILABLE", str(error))
    if isinstance(error, MarketInvalidFilterError):
        return _error("MARKET_INVALID_FILTER", str(error))
    if isinstance(error, MarketPublicProductNotFoundError):
        return _error("MARKET_PRODUCT_NOT_FOUND", str(error))
    if isinstance(error, MarketInvalidCompareRequestError):
        return _error("MARKET_INVALID_COMPARE_REQUEST", str(error))
    return _error("MARKET_TOOL_ERROR", str(error))


async def market_list_products(
    q: str | None = None,
    product_kind: str | None = None,
    category: str | None = None,
    capability_tag: str | None = None,
    verification_tier: str | None = None,
    pricing_status: str | None = None,
    connector_supported: bool | None = None,
    prebuilt_tool_supported: bool | None = None,
    limit: int = 20,
    offset: int = 0,
    _context: dict[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """List public market products with the same filters as the backend query service."""
    _ = (_context, kwargs)

    try:
        response = list_public_products(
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
    except Exception as error:  # pragma: no cover - explicit mapping tested below
        return _map_market_error(error)

    return _success(_dump_model(response))


async def market_get_product(
    slug: str,
    _context: dict[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Return one public market product detail by slug."""
    _ = (_context, kwargs)

    try:
        response = get_public_product_detail(slug=slug)
    except Exception as error:  # pragma: no cover - explicit mapping tested below
        return _map_market_error(error)

    return _success(_dump_model(response))


async def market_compare_products(
    slugs: list[str],
    _context: dict[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Compare between two and five public market products in requested order."""
    _ = (_context, kwargs)

    try:
        response = compare_public_products(slugs=list(slugs))
    except Exception as error:  # pragma: no cover - explicit mapping tested below
        return _map_market_error(error)

    return _success(_dump_model(response))


async def market_get_facets(
    _context: dict[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Return current public market facet values."""
    _ = (_context, kwargs)

    try:
        response = get_public_product_facets()
    except Exception as error:  # pragma: no cover - explicit mapping tested below
        return _map_market_error(error)

    return _success(_dump_model(response))
