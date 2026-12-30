from __future__ import annotations

from pathlib import Path
from typing import Any

from kait_os_main.schemas.market import (
    MARKET_PRICING_STATUS_VALUES,
    MARKET_PRODUCT_KIND_VALUES,
    MARKET_VERIFICATION_TIER_VALUES,
    MarketCompareResponse,
    MarketDisplayInfo,
    MarketEnvVarInfo,
    MarketInstallAdapterHint,
    MarketImageMedia,
    MarketIntegrationInfo,
    MarketListAppliedFilters,
    MarketMarketInfo,
    MarketProductMedia,
    MarketProductMediaSummary,
    MarketPricingInfo,
    MarketPricingMetering,
    MarketProductDetail,
    MarketProductDetailResponse,
    MarketProductFacetResponse,
    MarketProductListResponse,
    MarketProductSummary,
    MarketProviderInfo,
    MarketPublicClassification,
    MarketSourceRef,
    MarketVideoMedia,
)
from kait_os_main.services.market.catalog_loader import CatalogLoadError, CatalogSnapshot, load_catalog_snapshot


class MarketCatalogUnavailableError(RuntimeError):
    """Raised when the file-backed market catalog cannot be served."""


class MarketPublicProductNotFoundError(LookupError):
    """Raised when a requested product slug is not publicly available."""


class MarketInvalidCompareRequestError(ValueError):
    """Raised when compare input does not satisfy public contract rules."""


class MarketInvalidFilterError(ValueError):
    """Raised when list/filter input is invalid."""


PUBLIC_STATUS = "listed"
PUBLIC_VISIBILITY = "public"
MAX_COMPARE_PRODUCTS = 5
MIN_COMPARE_PRODUCTS = 2
MAX_LIST_LIMIT = 100


def _load_snapshot(catalog_root: Path | None = None) -> CatalogSnapshot:
    try:
        return load_catalog_snapshot(catalog_root=catalog_root)
    except CatalogLoadError as exc:
        raise MarketCatalogUnavailableError(str(exc)) from exc


def _normalize_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    return normalized or None


def _normalize_controlled_value(value: str | None) -> str | None:
    normalized = _normalize_optional_str(value)
    if normalized is None:
        return None
    return normalized.casefold()


def _casefold_items(items: list[str]) -> set[str]:
    return {item.casefold() for item in items}


def _is_public_record(record: dict[str, Any]) -> bool:
    return record.get("status") == PUBLIC_STATUS and record.get("visibility") == PUBLIC_VISIBILITY


def _validate_common_filters(
    *,
    product_kind: str | None,
    verification_tier: str | None,
    pricing_status: str | None,
    limit: int,
    offset: int,
) -> tuple[str | None, str | None, str | None]:
    normalized_product_kind = _normalize_controlled_value(product_kind)
    normalized_verification_tier = _normalize_controlled_value(verification_tier)
    normalized_pricing_status = _normalize_controlled_value(pricing_status)

    if normalized_product_kind is not None and normalized_product_kind not in MARKET_PRODUCT_KIND_VALUES:
        raise MarketInvalidFilterError(
            f"product_kind must be one of: {', '.join(sorted(MARKET_PRODUCT_KIND_VALUES))}"
        )
    if normalized_verification_tier is not None and normalized_verification_tier not in MARKET_VERIFICATION_TIER_VALUES:
        raise MarketInvalidFilterError(
            "verification_tier must be one of: "
            + ", ".join(sorted(MARKET_VERIFICATION_TIER_VALUES))
        )
    if normalized_pricing_status is not None and normalized_pricing_status not in MARKET_PRICING_STATUS_VALUES:
        raise MarketInvalidFilterError(
            f"pricing_status must be one of: {', '.join(sorted(MARKET_PRICING_STATUS_VALUES))}"
        )
    if limit <= 0 or limit > MAX_LIST_LIMIT:
        raise MarketInvalidFilterError(f"limit must be between 1 and {MAX_LIST_LIMIT}")
    if offset < 0:
        raise MarketInvalidFilterError("offset must be greater than or equal to 0")

    return normalized_product_kind, normalized_verification_tier, normalized_pricing_status


def _matches_query(summary: dict[str, Any], query: str | None) -> bool:
    if query is None:
        return True
    haystack_parts: list[str] = [
        summary.get("name", ""),
        summary.get("slug", ""),
        summary.get("provider_name", ""),
        summary.get("display_summary", ""),
    ]
    haystack_parts.extend(summary.get("categories", []))
    haystack_parts.extend(summary.get("capability_tags", []))
    haystack_parts.extend(summary.get("tags", []))
    haystack = " ".join(part for part in haystack_parts if part).casefold()
    return query.casefold() in haystack


def _matches_filters(
    summary: dict[str, Any],
    *,
    q: str | None,
    product_kind: str | None,
    category: str | None,
    capability_tag: str | None,
    verification_tier: str | None,
    pricing_status: str | None,
    connector_supported: bool | None,
    prebuilt_tool_supported: bool | None,
) -> bool:
    if not _matches_query(summary, q):
        return False
    if product_kind is not None and summary.get("product_kind") != product_kind:
        return False
    if verification_tier is not None and summary.get("verification_tier") != verification_tier:
        return False
    if pricing_status is not None and summary.get("pricing_status") != pricing_status:
        return False
    if connector_supported is not None and summary.get("connector_supported") is not connector_supported:
        return False
    if prebuilt_tool_supported is not None and summary.get("prebuilt_tool_supported") is not prebuilt_tool_supported:
        return False
    if category is not None and category.casefold() not in _casefold_items(summary.get("categories", [])):
        return False
    if capability_tag is not None and capability_tag.casefold() not in _casefold_items(summary.get("capability_tags", [])):
        return False
    return True


def _build_summary_model(summary: dict[str, Any]) -> MarketProductSummary:
    return MarketProductSummary(
        product_id=summary["product_id"],
        slug=summary["slug"],
        name=summary["name"],
        product_kind=summary["product_kind"],
        status=summary["status"],
        visibility=summary["visibility"],
        verification_tier=summary["verification_tier"],
        provider_name=summary["provider_name"],
        categories=list(summary["categories"]),
        capability_tags=list(summary["capability_tags"]),
        pricing_status=summary["pricing_status"],
        display_summary=summary["display_summary"],
        connector_supported=summary["connector_supported"],
        prebuilt_tool_supported=summary["prebuilt_tool_supported"],
        media=_build_media_summary_model(summary.get("media")),
    )


def _build_image_media_model(media: dict[str, Any] | None) -> MarketImageMedia | None:
    if not media:
        return None
    return MarketImageMedia(**media)


def _build_video_media_model(media: dict[str, Any] | None) -> MarketVideoMedia | None:
    if not media:
        return None
    return MarketVideoMedia(**media)


def _build_media_summary_model(media: dict[str, Any] | None) -> MarketProductMediaSummary | None:
    if not media:
        return None
    return MarketProductMediaSummary(
        logo=_build_image_media_model(media.get("logo")),
        hero_image=_build_image_media_model(media.get("hero_image")),
        has_demo_video=bool(media.get("has_demo_video")),
    )


def _build_media_model(media: dict[str, Any] | None) -> MarketProductMedia | None:
    if not media:
        return None
    return MarketProductMedia(
        logo=_build_image_media_model(media.get("logo")),
        hero_image=_build_image_media_model(media.get("hero_image")),
        demo_video=_build_video_media_model(media.get("demo_video")),
    )


def _build_detail_model(manifest: dict[str, Any]) -> MarketProductDetail:
    return MarketProductDetail(
        schema_version=manifest["schema_version"],
        product_id=manifest["product_id"],
        slug=manifest["slug"],
        product_kind=manifest["product_kind"],
        status=manifest["status"],
        visibility=manifest["visibility"],
        verification_tier=manifest["verification_tier"],
        display=MarketDisplayInfo(**manifest["display"]),
        provider=MarketProviderInfo(**manifest["provider"]),
        classification=MarketPublicClassification(**manifest["classification"]),
        pricing=MarketPricingInfo(
            pricing_status=manifest["pricing"]["pricing_status"],
            billing_model=manifest["pricing"]["billing_model"],
            currency=manifest["pricing"]["currency"],
            display_summary=manifest["pricing"]["display_summary"],
            metering=[MarketPricingMetering(**item) for item in manifest["pricing"]["metering"]],
            notes=list(manifest["pricing"]["notes"]),
            last_checked_at=manifest["pricing"]["last_checked_at"],
        ),
        integration=MarketIntegrationInfo(
            auth_methods=list(manifest["integration"]["auth_methods"]),
            connector_supported=manifest["integration"]["connector_supported"],
            connector_refs=list(manifest["integration"]["connector_refs"]),
            prebuilt_tool_supported=manifest["integration"]["prebuilt_tool_supported"],
            prebuilt_tool_refs=list(manifest["integration"]["prebuilt_tool_refs"]),
            env_vars=[MarketEnvVarInfo(**item) for item in manifest["integration"]["env_vars"]],
            custom_tool_possible=manifest["integration"]["custom_tool_possible"],
            install_adapter_hint=MarketInstallAdapterHint(**manifest["integration"]["install_adapter_hint"]),
        ),
        market=MarketMarketInfo(**manifest["market"]),
        media=_build_media_model(manifest.get("media")),
        source_refs=[MarketSourceRef(**item) for item in manifest["source_refs"]],
    )


def list_public_products(
    *,
    q: str | None = None,
    product_kind: str | None = None,
    category: str | None = None,
    capability_tag: str | None = None,
    verification_tier: str | None = None,
    pricing_status: str | None = None,
    connector_supported: bool | None = None,
    prebuilt_tool_supported: bool | None = None,
    limit: int = 50,
    offset: int = 0,
    catalog_root: Path | None = None,
) -> MarketProductListResponse:
    normalized_q = _normalize_optional_str(q)
    normalized_category = _normalize_optional_str(category)
    normalized_capability_tag = _normalize_optional_str(capability_tag)
    normalized_product_kind, normalized_verification_tier, normalized_pricing_status = _validate_common_filters(
        product_kind=product_kind,
        verification_tier=verification_tier,
        pricing_status=pricing_status,
        limit=limit,
        offset=offset,
    )

    snapshot = _load_snapshot(catalog_root)
    public_summaries = [summary for summary in snapshot.index_products if _is_public_record(summary)]
    filtered = [
        summary
        for summary in public_summaries
        if _matches_filters(
            summary,
            q=normalized_q,
            product_kind=normalized_product_kind,
            category=normalized_category,
            capability_tag=normalized_capability_tag,
            verification_tier=normalized_verification_tier,
            pricing_status=normalized_pricing_status,
            connector_supported=connector_supported,
            prebuilt_tool_supported=prebuilt_tool_supported,
        )
    ]
    paginated = filtered[offset : offset + limit]

    return MarketProductListResponse(
        total=len(filtered),
        limit=limit,
        offset=offset,
        items=[_build_summary_model(item) for item in paginated],
        applied_filters=MarketListAppliedFilters(
            q=normalized_q,
            product_kind=normalized_product_kind,
            category=normalized_category,
            capability_tag=normalized_capability_tag,
            verification_tier=normalized_verification_tier,
            pricing_status=normalized_pricing_status,
            connector_supported=connector_supported,
            prebuilt_tool_supported=prebuilt_tool_supported,
        ),
    )


def get_public_product_detail(slug: str, catalog_root: Path | None = None) -> MarketProductDetailResponse:
    normalized_slug = _normalize_optional_str(slug)
    if normalized_slug is None:
        raise MarketPublicProductNotFoundError("Product slug was not provided")

    snapshot = _load_snapshot(catalog_root)
    manifest = snapshot.manifests_by_slug.get(normalized_slug)
    if manifest is None or not _is_public_record(manifest):
        raise MarketPublicProductNotFoundError(f"Public market product not found: {normalized_slug}")

    return MarketProductDetailResponse(product=_build_detail_model(manifest))


def compare_public_products(slugs: list[str], catalog_root: Path | None = None) -> MarketCompareResponse:
    normalized_slugs = [_normalize_optional_str(slug) for slug in slugs]
    if any(slug is None for slug in normalized_slugs):
        raise MarketInvalidCompareRequestError("compare requires non-empty slug values")
    requested_slugs = [slug for slug in normalized_slugs if slug is not None]

    if len(requested_slugs) < MIN_COMPARE_PRODUCTS or len(requested_slugs) > MAX_COMPARE_PRODUCTS:
        raise MarketInvalidCompareRequestError(
            f"compare requires between {MIN_COMPARE_PRODUCTS} and {MAX_COMPARE_PRODUCTS} slugs"
        )
    if len(set(requested_slugs)) != len(requested_slugs):
        raise MarketInvalidCompareRequestError("compare does not allow duplicate slugs")

    snapshot = _load_snapshot(catalog_root)
    items: list[MarketProductDetail] = []
    for slug in requested_slugs:
        manifest = snapshot.manifests_by_slug.get(slug)
        if manifest is None or not _is_public_record(manifest):
            raise MarketPublicProductNotFoundError(f"Public market product not found: {slug}")
        items.append(_build_detail_model(manifest))

    return MarketCompareResponse(requested_slugs=requested_slugs, total=len(items), items=items)


def get_public_product_facets(catalog_root: Path | None = None) -> MarketProductFacetResponse:
    snapshot = _load_snapshot(catalog_root)
    public_summaries = [summary for summary in snapshot.index_products if _is_public_record(summary)]

    categories: set[str] = set()
    capability_tags: set[str] = set()
    product_kinds: set[str] = set()
    verification_tiers: set[str] = set()
    pricing_statuses: set[str] = set()

    for summary in public_summaries:
        product_kinds.add(summary["product_kind"])
        verification_tiers.add(summary["verification_tier"])
        pricing_statuses.add(summary["pricing_status"])
        categories.update(summary["categories"])
        capability_tags.update(summary["capability_tags"])

    return MarketProductFacetResponse(
        product_kinds=sorted(product_kinds),
        categories=sorted(categories),
        capability_tags=sorted(capability_tags),
        verification_tiers=sorted(verification_tiers),
        pricing_statuses=sorted(pricing_statuses),
    )
