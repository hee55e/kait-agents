from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.user import crud_user_tools
from kait_os_main.schemas.market import MarketProductDetail
from kait_os_main.schemas.user_tools import UserToolCreate
from kait_os_main.services.market.custom_tool_templates import (
    MARKET_CUSTOM_TOOL_CATEGORY,
    MARKET_CUSTOM_TOOL_GENERATION_VERSION,
    MarketCustomToolTemplate,
    build_market_generated_tool_definition,
    build_market_generated_tool_display_name,
    build_market_generated_tool_name,
    get_market_custom_tool_template,
)
from kait_os_main.utils.text_coercion import ordered_unique_text


class MarketCustomToolProvisioningError(RuntimeError):
    """Raised when market custom-tool provisioning cannot proceed safely."""


class MarketUnsupportedCustomToolAdapterError(MarketCustomToolProvisioningError):
    """Raised when a market product does not map to a supported custom-tool adapter."""


class MarketCustomToolConflictError(MarketCustomToolProvisioningError):
    """Raised when the deterministic generated tool name is already occupied incompatibly."""


@dataclass(frozen=True)
class MarketCustomToolSupport:
    supported: bool
    adapter_key: str | None
    generated_tool_name: str | None
    apply_supported_in_v0: bool
    apply_support_reason: str
    generation_version: str | None
    template: MarketCustomToolTemplate | None = None


@dataclass(frozen=True)
class MarketProvisionedCustomTool:
    tool_name: str
    tool_id: UUID
    adapter_key: str
    action: str
    generation_version: str


def _extract_market_metadata(tool: object) -> dict[str, object]:
    definition = getattr(tool, "definition", None)
    if not isinstance(definition, dict):
        return {}
    metadata = definition.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def _extract_install_adapter_hint_value(product: MarketProductDetail, field_name: str) -> str | None:
    adapter_hint = getattr(product.integration, "install_adapter_hint", None)
    if isinstance(adapter_hint, dict):
        value = adapter_hint.get(field_name)
    else:
        value = getattr(adapter_hint, field_name, None)
    normalized = str(value or "").strip()
    return normalized or None


def _is_compatible_market_generated_tool(
    *,
    tool: object,
    product: MarketProductDetail,
    template: MarketCustomToolTemplate,
) -> bool:
    metadata = _extract_market_metadata(tool)
    if metadata.get("market_generated") is not True:
        return False
    return (
        metadata.get("market_product_slug") == product.slug
        and metadata.get("market_product_id") == product.product_id
        and metadata.get("market_adapter_key") == template.adapter_key
    )


def resolve_market_custom_tool_support(product: MarketProductDetail) -> MarketCustomToolSupport:
    adapter_key = _extract_install_adapter_hint_value(product, "adapter_key")
    generated_tool_name = build_market_generated_tool_name(product)

    if not product.integration.custom_tool_possible:
        return MarketCustomToolSupport(
            supported=False,
            adapter_key=adapter_key,
            generated_tool_name=generated_tool_name,
            apply_supported_in_v0=False,
            apply_support_reason="This product does not declare a custom tool path.",
            generation_version=None,
        )

    template = get_market_custom_tool_template(adapter_key)
    if template is None:
        return MarketCustomToolSupport(
            supported=False,
            adapter_key=adapter_key,
            generated_tool_name=generated_tool_name,
            apply_supported_in_v0=False,
            apply_support_reason="This adapter key is not supported for custom tool provisioning in v0.",
            generation_version=None,
        )

    integration_mode = _extract_install_adapter_hint_value(product, "integration_mode") or ""
    if integration_mode not in template.supported_integration_modes:
        return MarketCustomToolSupport(
            supported=False,
            adapter_key=template.adapter_key,
            generated_tool_name=generated_tool_name,
            apply_supported_in_v0=False,
            apply_support_reason=(
                f"Adapter {template.adapter_key} only supports integration modes "
                f"{', '.join(template.supported_integration_modes)} in v0."
            ),
            generation_version=MARKET_CUSTOM_TOOL_GENERATION_VERSION,
            template=template,
        )

    provider_id = str(product.provider.provider_id or "").strip()
    if provider_id not in template.supported_provider_ids:
        return MarketCustomToolSupport(
            supported=False,
            adapter_key=template.adapter_key,
            generated_tool_name=generated_tool_name,
            apply_supported_in_v0=False,
            apply_support_reason=(
                f"Adapter {template.adapter_key} is only implemented for providers "
                f"{', '.join(template.supported_provider_ids)} in v0."
            ),
            generation_version=MARKET_CUSTOM_TOOL_GENERATION_VERSION,
            template=template,
        )

    declared_required_env_vars = ordered_unique_text(
        env_var.name
        for env_var in product.integration.env_vars
        if getattr(env_var, "required", False)
    )
    missing_expected_env_vars = [
        name for name in template.expected_env_var_names if name not in declared_required_env_vars
    ]
    if missing_expected_env_vars:
        return MarketCustomToolSupport(
            supported=False,
            adapter_key=template.adapter_key,
            generated_tool_name=generated_tool_name,
            apply_supported_in_v0=False,
            apply_support_reason=(
                "The product manifest does not declare the expected env vars for this supported adapter."
            ),
            generation_version=MARKET_CUSTOM_TOOL_GENERATION_VERSION,
            template=template,
        )

    return MarketCustomToolSupport(
        supported=True,
        adapter_key=template.adapter_key,
        generated_tool_name=generated_tool_name,
        apply_supported_in_v0=True,
        apply_support_reason="This adapter can be provisioned as a generated user tool in v0.",
        generation_version=MARKET_CUSTOM_TOOL_GENERATION_VERSION,
        template=template,
    )


def build_market_custom_user_tool_create(product: MarketProductDetail) -> UserToolCreate:
    support = resolve_market_custom_tool_support(product)
    if not support.supported or support.template is None or support.generated_tool_name is None:
        raise MarketUnsupportedCustomToolAdapterError(support.apply_support_reason)

    definition = build_market_generated_tool_definition(product=product, template=support.template)
    return UserToolCreate(
        name=support.generated_tool_name,
        display_name=build_market_generated_tool_display_name(product, support.template),
        description=str(definition.get("description") or ""),
        category=MARKET_CUSTOM_TOOL_CATEGORY,
        definition=definition,
        tags=list(product.classification.capability_tags) + ["market-generated", support.template.adapter_key],
    )


def resolve_existing_market_custom_tool_from_inventory(
    *,
    product: MarketProductDetail,
    user_tools: Iterable[object],
) -> object | None:
    support = resolve_market_custom_tool_support(product)
    if not support.supported or support.template is None or support.generated_tool_name is None:
        return None

    tool_by_name: object | None = None
    for tool in user_tools:
        if str(getattr(tool, "name", "") or "").strip() == support.generated_tool_name:
            tool_by_name = tool
            break

    if tool_by_name is None:
        return None

    if getattr(tool_by_name, "is_active", True) is False:
        raise MarketCustomToolConflictError(
            f"Tool name '{support.generated_tool_name}' exists but is inactive; do not reuse it implicitly."
        )

    if not _is_compatible_market_generated_tool(tool=tool_by_name, product=product, template=support.template):
        raise MarketCustomToolConflictError(
            f"Tool name '{support.generated_tool_name}' already exists but is not a compatible generated market tool."
        )

    return tool_by_name


async def get_existing_market_custom_tool(
    *,
    db: AsyncSession,
    user_id: UUID,
    product: MarketProductDetail,
) -> object | None:
    support = resolve_market_custom_tool_support(product)
    if not support.supported or support.generated_tool_name is None:
        return None
    tool = await crud_user_tools.get_user_tool_by_name(db=db, user_id=user_id, tool_name=support.generated_tool_name)
    if tool is None:
        return None
    if getattr(tool, "is_active", True) is False:
        raise MarketCustomToolConflictError(
            f"Tool name '{support.generated_tool_name}' exists but is inactive; do not reuse it implicitly."
        )
    if support.template is None or not _is_compatible_market_generated_tool(
        tool=tool,
        product=product,
        template=support.template,
    ):
        raise MarketCustomToolConflictError(
            f"Tool name '{support.generated_tool_name}' already exists but is not a compatible generated market tool."
        )
    return tool


async def provision_market_custom_tool(
    *,
    db: AsyncSession,
    user_id: UUID,
    product: MarketProductDetail,
) -> MarketProvisionedCustomTool:
    support = resolve_market_custom_tool_support(product)
    if not support.supported or support.generated_tool_name is None:
        raise MarketUnsupportedCustomToolAdapterError(support.apply_support_reason)

    existing = await get_existing_market_custom_tool(db=db, user_id=user_id, product=product)
    if existing is not None:
        return MarketProvisionedCustomTool(
            tool_name=str(getattr(existing, "name", "") or support.generated_tool_name),
            tool_id=getattr(existing, "tool_id"),
            adapter_key=support.adapter_key or "",
            action="reused",
            generation_version=support.generation_version or MARKET_CUSTOM_TOOL_GENERATION_VERSION,
        )

    user_tool_create = build_market_custom_user_tool_create(product)
    created = await crud_user_tools.create_user_tool(db=db, user_id=user_id, tool_data=user_tool_create)
    return MarketProvisionedCustomTool(
        tool_name=str(getattr(created, "name", "") or support.generated_tool_name),
        tool_id=getattr(created, "tool_id"),
        adapter_key=support.adapter_key or "",
        action="created",
        generation_version=support.generation_version or MARKET_CUSTOM_TOOL_GENERATION_VERSION,
    )


__all__ = [
    "MARKET_CUSTOM_TOOL_CATEGORY",
    "MARKET_CUSTOM_TOOL_GENERATION_VERSION",
    "MarketCustomToolConflictError",
    "MarketCustomToolProvisioningError",
    "MarketCustomToolSupport",
    "MarketProvisionedCustomTool",
    "MarketUnsupportedCustomToolAdapterError",
    "build_market_custom_user_tool_create",
    "build_market_generated_tool_name",
    "get_existing_market_custom_tool",
    "provision_market_custom_tool",
    "resolve_existing_market_custom_tool_from_inventory",
    "resolve_market_custom_tool_support",
]
