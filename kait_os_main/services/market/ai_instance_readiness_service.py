from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.db_models.cognitive_architecture import AIInstance, ProcessorUnit
from kait_os_main.schemas.market import MarketProductDetail
from kait_os_main.schemas.market_ai_instance_readiness import (
    MarketAIInstanceBulkReadinessItem,
    MarketAIInstanceBulkReadinessResponse,
    MarketAIInstanceProductReadiness,
    MarketAIInstanceProductReadinessResponse,
    MarketAIInstanceRef,
    MarketAIProcessorBindingSummary,
)
from kait_os_main.schemas.market_readiness import MarketProductReadiness
from kait_os_main.services.market.catalog_query_service import get_public_product_detail
from kait_os_main.services.market.readiness_service import (
    MarketInvalidReadinessRequestError,
    get_public_bulk_product_readiness,
    get_public_product_readiness,
)
from kait_os_main.tools.tool_aliases import canonicalize_tool_name, normalize_tool_name_list
from kait_os_main.utils.text_coercion import ordered_unique_text


BINDABLE_PROCESSOR_TYPE = "llm"


class MarketAIInstanceNotFoundError(LookupError):
    """Raised when the requested AI instance does not exist."""


class MarketAIInstanceAccessDeniedError(PermissionError):
    """Raised when the requested AI instance is not owned by the caller."""


@dataclass(frozen=True)
class _OwnedAIInstanceContext:
    ai_instance: AIInstance
    processors: tuple[ProcessorUnit, ...]
    bindable_processors: tuple[ProcessorUnit, ...]


def _append_unique(steps: list[str], step: str | None) -> None:
    normalized = str(step or "").strip()
    if normalized and normalized not in steps:
        steps.append(normalized)


async def _load_owned_ai_instance_context(
    *,
    db: AsyncSession,
    user_id: UUID,
    ai_instance_id: UUID,
) -> _OwnedAIInstanceContext:
    ai_instance = await crud_cognitive_architecture.get_ai_instance(db=db, ai_instance_id=ai_instance_id)
    if ai_instance is None:
        raise MarketAIInstanceNotFoundError("AI 인스턴스를 찾을 수 없습니다.")
    if getattr(ai_instance, "user_id", None) != user_id:
        raise MarketAIInstanceAccessDeniedError("이 AI 인스턴스에 접근할 권한이 없습니다.")

    processors = tuple(await crud_cognitive_architecture.get_processors_by_ai_instance(db=db, ai_instance_id=ai_instance_id))
    bindable_processors = tuple(
        processor
        for processor in processors
        if str(getattr(processor, "processor_type", "") or "").strip().lower() == BINDABLE_PROCESSOR_TYPE
    )
    return _OwnedAIInstanceContext(
        ai_instance=ai_instance,
        processors=processors,
        bindable_processors=bindable_processors,
    )


def _build_ai_instance_ref(ai_instance: AIInstance) -> MarketAIInstanceRef:
    return MarketAIInstanceRef(
        ai_instance_id=ai_instance.ai_instance_id,
        name=str(getattr(ai_instance, "name", "") or "").strip(),
    )


def _resolve_declared_prebuilt_tool_refs(product: MarketProductDetail) -> list[str]:
    return ordered_unique_text(list(product.integration.prebuilt_tool_refs))


def _resolve_effective_bindable_tool_refs(
    *,
    product: MarketProductDetail,
    user_readiness: MarketProductReadiness,
) -> list[str]:
    declared_prebuilt_tool_refs = _resolve_declared_prebuilt_tool_refs(product)
    if declared_prebuilt_tool_refs:
        return declared_prebuilt_tool_refs

    generated_custom_tool_name = str(user_readiness.tool_readiness.generated_custom_tool_name or "").strip()
    if user_readiness.tool_readiness.generated_custom_tool_exists and generated_custom_tool_name:
        return [generated_custom_tool_name]

    return []


def _build_processor_binding_summaries(
    *,
    bindable_processors: tuple[ProcessorUnit, ...],
    declared_tool_refs: list[str],
) -> tuple[list[MarketAIProcessorBindingSummary], list[str], list[str]]:
    matched_tool_refs: set[str] = set()
    summaries: list[MarketAIProcessorBindingSummary] = []

    for processor in bindable_processors:
        allowed_tools = normalize_tool_name_list(getattr(processor, "allowed_tools", []) or [])
        allowed_tool_set = set(allowed_tools)
        matched = [
            tool_ref
            for tool_ref in declared_tool_refs
            if canonicalize_tool_name(tool_ref) in allowed_tool_set
        ]
        for tool_ref in matched:
            matched_tool_refs.add(tool_ref)
        missing = [tool_ref for tool_ref in declared_tool_refs if tool_ref not in matched]
        summaries.append(
            MarketAIProcessorBindingSummary(
                processor_id=processor.processor_id,
                name=str(getattr(processor, "name", "") or "").strip(),
                processor_type=str(getattr(processor, "processor_type", "") or "").strip(),
                matched_tool_refs=matched,
                missing_tool_refs=missing,
            )
        )

    ordered_matched = [tool_ref for tool_ref in declared_tool_refs if tool_ref in matched_tool_refs]
    unbound = [tool_ref for tool_ref in declared_tool_refs if tool_ref not in matched_tool_refs]
    return summaries, ordered_matched, unbound


def _derive_ai_binding_state(
    *,
    user_readiness: MarketProductReadiness,
    bindable_processors: tuple[ProcessorUnit, ...],
    effective_bindable_tool_refs: list[str],
    unbound_tool_refs: list[str],
    generated_custom_tool_exists: bool,
    prebuilt_tool_refs_declared: bool,
    custom_tool_possible: bool,
) -> str:
    if user_readiness.overall_state != "ready_now":
        return "user_blocked"

    if effective_bindable_tool_refs:
        if not bindable_processors:
            return "no_bindable_processor"
        if not unbound_tool_refs:
            return "ready_in_ai_instance"
        if generated_custom_tool_exists and not prebuilt_tool_refs_declared:
            return "custom_tool_binding_required"
        return "prebuilt_tool_unbound"

    if custom_tool_possible:
        return "custom_tool_binding_required"

    return "manual_binding_required"


def _build_recommended_next_steps(
    *,
    ai_binding_state: str,
    user_readiness: MarketProductReadiness,
    unbound_tool_refs: list[str],
    generated_custom_tool_name: str | None,
) -> list[str]:
    steps: list[str] = []

    if ai_binding_state == "user_blocked":
        for step in user_readiness.recommended_next_steps:
            _append_unique(steps, step)
        if not steps:
            _append_unique(steps, "Resolve user-level readiness blockers before AI-instance binding")
        return steps

    if ai_binding_state == "no_bindable_processor":
        _append_unique(steps, "This AI instance has no bindable LLM processor")
        return steps

    if ai_binding_state == "prebuilt_tool_unbound":
        for tool_ref in unbound_tool_refs:
            _append_unique(steps, f"Bind tool {tool_ref} to an LLM processor in this AI instance")
        return steps

    if ai_binding_state == "custom_tool_binding_required":
        if generated_custom_tool_name:
            _append_unique(steps, f"Bind tool {generated_custom_tool_name} to an LLM processor in this AI instance")
        else:
            _append_unique(steps, "Create a custom tool for this product before binding")
        return steps

    if ai_binding_state == "manual_binding_required":
        _append_unique(steps, "Complete manual binding for this product in this AI instance")
        return steps

    return steps


def _build_ai_instance_readiness_core(
    *,
    ai_context: _OwnedAIInstanceContext,
    user_readiness: MarketProductReadiness,
    product: MarketProductDetail,
) -> dict[str, object]:
    declared_prebuilt_tool_refs = _resolve_declared_prebuilt_tool_refs(product)
    effective_bindable_tool_refs = _resolve_effective_bindable_tool_refs(
        product=product,
        user_readiness=user_readiness,
    )
    processor_summaries, matched_tool_refs, unbound_tool_refs = _build_processor_binding_summaries(
        bindable_processors=ai_context.bindable_processors,
        declared_tool_refs=effective_bindable_tool_refs,
    )
    ai_binding_state = _derive_ai_binding_state(
        user_readiness=user_readiness,
        bindable_processors=ai_context.bindable_processors,
        effective_bindable_tool_refs=effective_bindable_tool_refs,
        unbound_tool_refs=unbound_tool_refs,
        generated_custom_tool_exists=user_readiness.tool_readiness.generated_custom_tool_exists,
        prebuilt_tool_refs_declared=bool(declared_prebuilt_tool_refs),
        custom_tool_possible=bool(product.integration.custom_tool_possible),
    )
    recommended_next_steps = _build_recommended_next_steps(
        ai_binding_state=ai_binding_state,
        user_readiness=user_readiness,
        unbound_tool_refs=unbound_tool_refs,
        generated_custom_tool_name=user_readiness.tool_readiness.generated_custom_tool_name,
    )

    return {
        "product": user_readiness.product,
        "user_readiness_state": user_readiness.overall_state,
        "ai_binding_state": ai_binding_state,
        "declared_prebuilt_tool_refs": declared_prebuilt_tool_refs,
        "generated_custom_tool_name": user_readiness.tool_readiness.generated_custom_tool_name,
        "generated_custom_tool_exists": user_readiness.tool_readiness.generated_custom_tool_exists,
        "matched_tool_refs": matched_tool_refs,
        "unbound_tool_refs": unbound_tool_refs,
        "processor_summaries": processor_summaries,
        "recommended_next_steps": recommended_next_steps,
    }


async def get_owned_ai_instance_product_readiness(
    *,
    db: AsyncSession,
    user_id: UUID,
    ai_instance_id: UUID,
    slug: str,
) -> MarketAIInstanceProductReadinessResponse:
    ai_context = await _load_owned_ai_instance_context(db=db, user_id=user_id, ai_instance_id=ai_instance_id)
    user_readiness_response = await get_public_product_readiness(db=db, user_id=user_id, slug=slug)
    product = get_public_product_detail(slug).product
    readiness = MarketAIInstanceProductReadiness(
        **_build_ai_instance_readiness_core(
            ai_context=ai_context,
            user_readiness=user_readiness_response.readiness,
            product=product,
        ),
        ai_instance=_build_ai_instance_ref(ai_context.ai_instance),
        user_readiness=user_readiness_response.readiness,
    )
    return MarketAIInstanceProductReadinessResponse(readiness=readiness)


async def get_owned_ai_instance_bulk_readiness(
    *,
    db: AsyncSession,
    user_id: UUID,
    ai_instance_id: UUID,
    slugs: list[str],
) -> MarketAIInstanceBulkReadinessResponse:
    ai_context = await _load_owned_ai_instance_context(db=db, user_id=user_id, ai_instance_id=ai_instance_id)
    user_bulk_response = await get_public_bulk_product_readiness(db=db, user_id=user_id, slugs=slugs)

    items: list[MarketAIInstanceBulkReadinessItem] = []
    for user_item in user_bulk_response.items:
        product = get_public_product_detail(user_item.product.slug).product
        items.append(
            MarketAIInstanceBulkReadinessItem(
                **_build_ai_instance_readiness_core(
                    ai_context=ai_context,
                    user_readiness=user_item,
                    product=product,
                )
            )
        )

    return MarketAIInstanceBulkReadinessResponse(
        ai_instance=_build_ai_instance_ref(ai_context.ai_instance),
        requested_slugs=user_bulk_response.requested_slugs,
        total=len(items),
        items=items,
    )


__all__ = [
    "BINDABLE_PROCESSOR_TYPE",
    "MarketAIInstanceAccessDeniedError",
    "MarketAIInstanceNotFoundError",
    "MarketInvalidReadinessRequestError",
    "get_owned_ai_instance_bulk_readiness",
    "get_owned_ai_instance_product_readiness",
]
