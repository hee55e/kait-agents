from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.user import crud_user_tools
from kait_os_main.schemas.market import MarketProductDetail
from kait_os_main.schemas.market_readiness import (
    MarketBulkReadinessItem,
    MarketBulkReadinessResponse,
    MarketConnectorReadiness,
    MarketCredentialReadiness,
    MarketProductReadiness,
    MarketProductReadinessResponse,
    MarketReadinessProductRef,
    MarketToolReadiness,
)
from kait_os_main.services.connector_handlers import connector_registry
from kait_os_main.services.market.catalog_query_service import get_public_product_detail
from kait_os_main.services.market.custom_tool_service import (
    MarketCustomToolConflictError,
    resolve_existing_market_custom_tool_from_inventory,
    resolve_market_custom_tool_support,
)
from kait_os_main.services.system.user_env_service import get_user_env_service
from kait_os_main.tools.tool_registry import get_utcp_manual
from kait_os_main.utils.text_coercion import ordered_unique_text


MAX_BULK_READINESS_SLUGS = 50


class MarketInvalidReadinessRequestError(ValueError):
    """Raised when readiness input does not satisfy the connected-mode contract."""


@dataclass(frozen=True)
class _ConnectorPlatformState:
    available_connector_ids: frozenset[str]
    connected_connector_ids: frozenset[str]


@dataclass(frozen=True)
class _UserReadinessContext:
    present_env_keys: frozenset[str]
    connector_state: _ConnectorPlatformState
    user_tool_names: frozenset[str]
    user_tools: tuple[object, ...] = ()


def _append_unique(steps: list[str], step: str | None) -> None:
    normalized = str(step or "").strip()
    if normalized and normalized not in steps:
        steps.append(normalized)


def _get_public_product(slug: str) -> MarketProductDetail:
    return get_public_product_detail(slug).product


async def _load_present_user_env_keys(db: AsyncSession, user_id: UUID) -> set[str]:
    env_service = get_user_env_service()
    payload = await env_service.list_env(db=db, user_id=user_id, include_secrets=False)
    variables = payload.get("variables") if isinstance(payload, dict) else []
    return {
        str(item.get("key")).strip()
        for item in variables
        if isinstance(item, dict) and isinstance(item.get("key"), str) and str(item.get("key")).strip()
    }


async def _load_connector_platform_state(db: AsyncSession, user_id: UUID) -> _ConnectorPlatformState:
    available = connector_registry.list_available()
    active = await connector_registry.list_active(db, user_id)

    available_ids = {
        str(item.get("id")).strip()
        for item in available
        if isinstance(item, dict) and isinstance(item.get("id"), str) and str(item.get("id")).strip()
    }
    connected_ids = {
        str(item.get("id")).strip()
        for item in active
        if isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and str(item.get("id")).strip()
        and (bool(item.get("is_connected")) or str(item.get("status") or "").strip().lower() == "connected")
    }
    active_ids = {
        str(item.get("id")).strip()
        for item in active
        if isinstance(item, dict) and isinstance(item.get("id"), str) and str(item.get("id")).strip()
    }
    return _ConnectorPlatformState(
        available_connector_ids=frozenset(sorted(available_ids | active_ids)),
        connected_connector_ids=frozenset(sorted(connected_ids)),
    )


async def _load_user_tools(db: AsyncSession, user_id: UUID) -> tuple[object, ...]:
    return tuple(await crud_user_tools.get_user_tools(db, user_id=user_id, is_active=True))


def _system_tool_exists(tool_name: str) -> bool:
    return get_utcp_manual(str(tool_name or "").strip(), enforce_policy=False) is not None


async def _load_user_readiness_context(db: AsyncSession, user_id: UUID) -> _UserReadinessContext:
    present_env_keys = await _load_present_user_env_keys(db, user_id)
    connector_state = await _load_connector_platform_state(db, user_id)
    user_tools = await _load_user_tools(db, user_id)
    user_tool_names = {
        str(getattr(tool, "name", "") or "").strip()
        for tool in user_tools
        if str(getattr(tool, "name", "") or "").strip()
    }
    return _UserReadinessContext(
        present_env_keys=frozenset(sorted(present_env_keys)),
        connector_state=connector_state,
        user_tool_names=frozenset(sorted(user_tool_names)),
        user_tools=user_tools,
    )


def _evaluate_credential_readiness(product: MarketProductDetail, present_env_keys: set[str]) -> MarketCredentialReadiness:
    required_env_vars = ordered_unique_text([env_var.name for env_var in product.integration.env_vars if env_var.required])
    present_env_vars = [name for name in required_env_vars if name in present_env_keys]
    missing_env_vars = [name for name in required_env_vars if name not in present_env_keys]

    if not required_env_vars:
        status = "not_required"
    elif missing_env_vars:
        status = "missing_required"
    else:
        status = "ready"

    return MarketCredentialReadiness(
        status=status,
        required_env_vars=required_env_vars,
        present_env_vars=present_env_vars,
        missing_env_vars=missing_env_vars,
    )


def _evaluate_connector_readiness(
    product: MarketProductDetail,
    connector_state: _ConnectorPlatformState,
) -> MarketConnectorReadiness:
    declared_connector_refs = ordered_unique_text(list(product.integration.connector_refs))
    available_connector_refs = [ref for ref in declared_connector_refs if ref in connector_state.available_connector_ids]
    connected_connector_refs = [ref for ref in declared_connector_refs if ref in connector_state.connected_connector_ids]
    missing_platform_connector_refs = [
        ref for ref in declared_connector_refs if ref not in connector_state.available_connector_ids
    ]
    disconnected_connector_refs = [
        ref
        for ref in declared_connector_refs
        if ref in connector_state.available_connector_ids and ref not in connector_state.connected_connector_ids
    ]

    if declared_connector_refs:
        if missing_platform_connector_refs:
            status = "missing_from_platform"
        elif disconnected_connector_refs:
            status = "available_but_not_connected"
        else:
            status = "connected"
    elif product.integration.connector_supported:
        status = "manual_setup_required"
    else:
        status = "not_applicable"

    return MarketConnectorReadiness(
        status=status,
        declared_connector_refs=declared_connector_refs,
        available_connector_refs=available_connector_refs,
        connected_connector_refs=connected_connector_refs,
        missing_platform_connector_refs=missing_platform_connector_refs,
        disconnected_connector_refs=disconnected_connector_refs,
    )


def _evaluate_tool_readiness(
    product: MarketProductDetail,
    user_tools: tuple[object, ...],
    user_tool_names: set[str],
) -> MarketToolReadiness:
    declared_prebuilt_tool_refs = ordered_unique_text(list(product.integration.prebuilt_tool_refs))
    available_prebuilt_tool_refs = [
        ref for ref in declared_prebuilt_tool_refs if ref in user_tool_names or _system_tool_exists(ref)
    ]
    missing_prebuilt_tool_refs = [ref for ref in declared_prebuilt_tool_refs if ref not in available_prebuilt_tool_refs]
    custom_tool_possible = bool(product.integration.custom_tool_possible)
    custom_tool_support = resolve_market_custom_tool_support(product)
    generated_custom_tool_name = custom_tool_support.generated_tool_name
    generated_custom_tool_exists = False

    if custom_tool_support.supported:
        try:
            generated_custom_tool_exists = (
                resolve_existing_market_custom_tool_from_inventory(
                    product=product,
                    user_tools=user_tools,
                )
                is not None
            )
        except MarketCustomToolConflictError:
            generated_custom_tool_exists = False

    if declared_prebuilt_tool_refs:
        status = "prebuilt_tool_missing" if missing_prebuilt_tool_refs else "prebuilt_tool_available"
    elif generated_custom_tool_exists and custom_tool_support.supported:
        status = "custom_tool_available"
    elif product.integration.connector_supported or product.integration.connector_refs:
        status = "not_applicable"
    elif custom_tool_possible:
        status = "custom_tool_possible"
    else:
        status = "manual_setup_only"

    return MarketToolReadiness(
        status=status,
        declared_prebuilt_tool_refs=declared_prebuilt_tool_refs,
        available_prebuilt_tool_refs=available_prebuilt_tool_refs,
        missing_prebuilt_tool_refs=missing_prebuilt_tool_refs,
        generated_custom_tool_name=generated_custom_tool_name,
        generated_custom_tool_exists=generated_custom_tool_exists,
        supported_custom_tool_adapter_key=custom_tool_support.adapter_key if custom_tool_support.supported else None,
        custom_tool_apply_supported=custom_tool_support.apply_supported_in_v0,
        custom_tool_possible=custom_tool_possible,
        manual_setup_only=status == "manual_setup_only",
    )


def _derive_overall_state(
    credential_readiness: MarketCredentialReadiness,
    connector_readiness: MarketConnectorReadiness,
    tool_readiness: MarketToolReadiness,
) -> str:
    if credential_readiness.status == "missing_required":
        return "credentials_required"

    if connector_readiness.status in {"available_but_not_connected", "missing_from_platform", "manual_setup_required"}:
        return "connector_required"

    if tool_readiness.status == "prebuilt_tool_missing":
        return "custom_tool_required" if tool_readiness.custom_tool_possible else "prebuilt_tool_required"

    if tool_readiness.status == "custom_tool_possible":
        return "custom_tool_required"

    if tool_readiness.status == "manual_setup_only":
        return "manual_setup_required"

    if connector_readiness.status in {"not_applicable", "connected"} and tool_readiness.status in {
        "not_applicable",
        "prebuilt_tool_available",
        "custom_tool_available",
    }:
        return "ready_now"

    return "manual_setup_required"


def _derive_conservative_acquisition_hint(
    product: MarketProductDetail,
    credential_readiness: MarketCredentialReadiness,
) -> str:
    if credential_readiness.missing_env_vars:
        return "external_access_likely_required"
    if credential_readiness.required_env_vars and not credential_readiness.missing_env_vars:
        return "credentials_already_present"
    if product.pricing.pricing_status != "verified":
        return "pricing_review_recommended"
    return "none"


def _build_recommended_next_steps(
    *,
    overall_state: str,
    credential_readiness: MarketCredentialReadiness,
    connector_readiness: MarketConnectorReadiness,
    tool_readiness: MarketToolReadiness,
    conservative_acquisition_hint: str,
) -> list[str]:
    steps: list[str] = []

    if overall_state != "ready_now":
        for key in credential_readiness.missing_env_vars:
            _append_unique(steps, f"Add required env var {key}")

        for connector_id in connector_readiness.missing_platform_connector_refs:
            _append_unique(steps, f"Connector {connector_id} is not available on this KAIT platform")

        for connector_id in connector_readiness.disconnected_connector_refs:
            _append_unique(steps, f"Connect connector {connector_id}")

        if connector_readiness.status == "manual_setup_required":
            _append_unique(steps, "Review connector setup for this product in KAIT")

        for tool_name in tool_readiness.missing_prebuilt_tool_refs:
            _append_unique(steps, f"Install or create tool {tool_name}")

        if tool_readiness.status == "custom_tool_available" and tool_readiness.generated_custom_tool_name:
            _append_unique(steps, f"Bind tool {tool_readiness.generated_custom_tool_name} in an AI instance")

        if overall_state == "custom_tool_required" and tool_readiness.custom_tool_possible:
            _append_unique(steps, "Build a custom tool for this product")

        if overall_state == "manual_setup_required":
            _append_unique(steps, "Complete manual setup for this product in KAIT")

    if conservative_acquisition_hint == "pricing_review_recommended":
        _append_unique(steps, "Review provider pricing and access terms")

    return steps


def _build_product_ref(product: MarketProductDetail) -> MarketReadinessProductRef:
    return MarketReadinessProductRef(
        product_id=product.product_id,
        slug=product.slug,
        name=product.display.name,
        provider_name=product.provider.name,
        product_kind=product.product_kind,
        verification_tier=product.verification_tier,
    )


def _evaluate_product_readiness(
    *,
    product: MarketProductDetail,
    present_env_keys: set[str],
    connector_state: _ConnectorPlatformState,
    user_tools: tuple[object, ...],
    user_tool_names: set[str],
) -> MarketProductReadiness:
    credential_readiness = _evaluate_credential_readiness(product, present_env_keys)
    connector_readiness = _evaluate_connector_readiness(product, connector_state)
    tool_readiness = _evaluate_tool_readiness(product, user_tools, user_tool_names)
    overall_state = _derive_overall_state(credential_readiness, connector_readiness, tool_readiness)
    conservative_acquisition_hint = _derive_conservative_acquisition_hint(product, credential_readiness)
    recommended_next_steps = _build_recommended_next_steps(
        overall_state=overall_state,
        credential_readiness=credential_readiness,
        connector_readiness=connector_readiness,
        tool_readiness=tool_readiness,
        conservative_acquisition_hint=conservative_acquisition_hint,
    )

    return MarketProductReadiness(
        product=_build_product_ref(product),
        overall_state=overall_state,
        credential_readiness=credential_readiness,
        connector_readiness=connector_readiness,
        tool_readiness=tool_readiness,
        conservative_acquisition_hint=conservative_acquisition_hint,
        recommended_next_steps=recommended_next_steps,
    )


def _normalize_bulk_slugs(slugs: list[str]) -> list[str]:
    normalized = []
    for slug in slugs:
        item = str(slug or "").strip()
        if not item:
            raise MarketInvalidReadinessRequestError("bulk readiness requires non-empty slug values")
        normalized.append(item)

    if not normalized:
        raise MarketInvalidReadinessRequestError("bulk readiness requires at least one slug")
    if len(normalized) > MAX_BULK_READINESS_SLUGS:
        raise MarketInvalidReadinessRequestError(
            f"bulk readiness accepts at most {MAX_BULK_READINESS_SLUGS} slugs"
        )
    if len(set(normalized)) != len(normalized):
        raise MarketInvalidReadinessRequestError("bulk readiness does not allow duplicate slugs")
    return normalized


async def get_public_product_readiness(
    *,
    db: AsyncSession,
    user_id: UUID,
    slug: str,
) -> MarketProductReadinessResponse:
    product = _get_public_product(slug)
    context = await _load_user_readiness_context(db, user_id)
    readiness = _evaluate_product_readiness(
        product=product,
        present_env_keys=set(context.present_env_keys),
        connector_state=context.connector_state,
        user_tools=context.user_tools,
        user_tool_names=set(context.user_tool_names),
    )
    return MarketProductReadinessResponse(readiness=readiness)


async def get_public_bulk_product_readiness(
    *,
    db: AsyncSession,
    user_id: UUID,
    slugs: list[str],
) -> MarketBulkReadinessResponse:
    normalized_slugs = _normalize_bulk_slugs(slugs)
    products = [_get_public_product(slug) for slug in normalized_slugs]
    context = await _load_user_readiness_context(db, user_id)

    items: list[MarketBulkReadinessItem] = []
    for product in products:
        readiness = _evaluate_product_readiness(
            product=product,
            present_env_keys=set(context.present_env_keys),
            connector_state=context.connector_state,
            user_tools=context.user_tools,
            user_tool_names=set(context.user_tool_names),
        )
        items.append(MarketBulkReadinessItem(**readiness.model_dump()))

    return MarketBulkReadinessResponse(
        requested_slugs=normalized_slugs,
        total=len(items),
        items=items,
    )
