from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.schemas.market import MarketProductDetail
from kait_os_main.schemas.market_action_draft import (
    MarketActionDraft,
    MarketActionDraftAIInstanceRef,
    MarketActionDraftProductRef,
    MarketActionDraftRequest,
    MarketActionDraftResponse,
    MarketActionStep,
)
from kait_os_main.schemas.market_ai_instance_readiness import (
    MarketAIInstanceProductReadiness,
    MarketAIProcessorBindingSummary,
)
from kait_os_main.services.market.ai_instance_readiness_service import (
    MarketAIInstanceAccessDeniedError,
    MarketAIInstanceNotFoundError,
    get_owned_ai_instance_product_readiness,
)
from kait_os_main.services.market.catalog_query_service import get_public_product_detail
from kait_os_main.services.market.custom_tool_service import resolve_market_custom_tool_support
from kait_os_main.services.market.readiness_service import MarketInvalidReadinessRequestError
from kait_os_main.utils.text_coercion import ordered_unique_text


class MarketInvalidActionDraftRequestError(ValueError):
    """Raised when action-draft input does not satisfy the planning contract."""


def _append_unique(items: list[str], value: str | None) -> None:
    normalized = str(value or "").strip()
    if normalized and normalized not in items:
        items.append(normalized)


def _build_product_ref(product: MarketProductDetail) -> MarketActionDraftProductRef:
    return MarketActionDraftProductRef(
        product_id=product.product_id,
        slug=product.slug,
        name=product.display.name,
        provider_name=product.provider.name,
    )


def _build_ai_instance_ref(readiness: MarketAIInstanceProductReadiness) -> MarketActionDraftAIInstanceRef:
    return MarketActionDraftAIInstanceRef(
        ai_instance_id=readiness.ai_instance.ai_instance_id,
        name=readiness.ai_instance.name,
    )


def _normalize_target_processor_ids(
    target_processor_ids: list[UUID] | None,
) -> list[UUID] | None:
    if target_processor_ids is None:
        return None

    normalized: list[UUID] = []
    seen: set[UUID] = set()
    for processor_id in target_processor_ids:
        if processor_id in seen:
            raise MarketInvalidActionDraftRequestError("target_processor_ids must not contain duplicates")
        seen.add(processor_id)
        normalized.append(processor_id)

    return normalized or None


def _select_candidate_processors(
    *,
    processor_summaries: list[MarketAIProcessorBindingSummary],
    target_processor_ids: list[UUID] | None,
) -> list[MarketAIProcessorBindingSummary]:
    if target_processor_ids is None:
        return list(processor_summaries)

    by_id = {summary.processor_id: summary for summary in processor_summaries}
    missing = [processor_id for processor_id in target_processor_ids if processor_id not in by_id]
    if missing:
        joined = ", ".join(str(processor_id) for processor_id in missing)
        raise MarketInvalidActionDraftRequestError(
            f"target_processor_ids must reference bindable LLM processors in this AI instance: {joined}"
        )

    return [by_id[processor_id] for processor_id in target_processor_ids]


def _serialize_candidate_processors(
    processor_summaries: list[MarketAIProcessorBindingSummary],
) -> list[dict[str, str]]:
    return [
        {
            "processor_id": str(summary.processor_id),
            "name": summary.name,
            "processor_type": summary.processor_type,
        }
        for summary in processor_summaries
    ]


def _build_step(
    *,
    step_id: str,
    step_type: str,
    title: str,
    description: str,
    required: bool,
    blocking: bool,
    depends_on: list[str],
    auto_apply_candidate: bool,
    payload: dict,
) -> MarketActionStep:
    return MarketActionStep(
        step_id=step_id,
        step_type=step_type,
        title=title,
        description=description,
        required=required,
        blocking=blocking,
        depends_on=list(depends_on),
        auto_apply_candidate=auto_apply_candidate,
        payload=payload,
    )


def _maybe_add_review_step(
    *,
    steps: list[MarketActionStep],
    include_optional_review_steps: bool,
    product: MarketProductDetail,
    ai_readiness: MarketAIInstanceProductReadiness,
) -> None:
    if not include_optional_review_steps:
        return
    if ai_readiness.user_readiness.conservative_acquisition_hint not in {
        "external_access_likely_required",
        "pricing_review_recommended",
    }:
        return

    steps.append(
        _build_step(
            step_id="review-pricing-access",
            step_type="review_pricing_access",
            title="Review provider pricing and access requirements",
            description=(
                f"Review {product.provider.name} pricing and access terms before attempting the remaining setup steps."
            ),
            required=False,
            blocking=False,
            depends_on=[],
            auto_apply_candidate=False,
            payload={
                "provider_name": product.provider.name,
                "pricing_url": product.provider.pricing_url,
                "conservative_acquisition_hint": ai_readiness.user_readiness.conservative_acquisition_hint,
            },
        )
    )


def _add_env_steps(
    *,
    steps: list[MarketActionStep],
    prerequisite_ids: list[str],
    product: MarketProductDetail,
    ai_readiness: MarketAIInstanceProductReadiness,
) -> None:
    for env_var_name in ai_readiness.user_readiness.credential_readiness.missing_env_vars:
        step_id = f"add-env-var-{env_var_name.casefold()}"
        steps.append(
            _build_step(
                step_id=step_id,
                step_type="add_env_var",
                title=f"Add required env var {env_var_name}",
                description=f"Store {env_var_name} for {product.provider.name} before continuing.",
                required=True,
                blocking=True,
                depends_on=[],
                auto_apply_candidate=False,
                payload={
                    "env_var_name": env_var_name,
                    "provider_name": product.provider.name,
                    "auth_methods": list(product.integration.auth_methods),
                },
            )
        )
        _append_unique(prerequisite_ids, step_id)


def _add_connector_steps(
    *,
    steps: list[MarketActionStep],
    prerequisite_ids: list[str],
    ai_readiness: MarketAIInstanceProductReadiness,
) -> None:
    connector_readiness = ai_readiness.user_readiness.connector_readiness

    for connector_ref in connector_readiness.disconnected_connector_refs:
        step_id = f"connect-connector-{connector_ref.casefold()}"
        steps.append(
            _build_step(
                step_id=step_id,
                step_type="connect_connector",
                title=f"Connect connector {connector_ref}",
                description=f"Connect connector {connector_ref} for this user before binding the product in the AI instance.",
                required=True,
                blocking=True,
                depends_on=list(prerequisite_ids),
                auto_apply_candidate=False,
                payload={"connector_ref": connector_ref},
            )
        )
        _append_unique(prerequisite_ids, step_id)

    if connector_readiness.missing_platform_connector_refs or connector_readiness.status == "manual_setup_required":
        connector_refs = connector_readiness.missing_platform_connector_refs or connector_readiness.declared_connector_refs
        step_id = "manual-connector-setup"
        steps.append(
            _build_step(
                step_id=step_id,
                step_type="manual_setup",
                title="Complete connector setup manually",
                description="This product references connector setup that is not fully available through the current platform state.",
                required=True,
                blocking=True,
                depends_on=list(prerequisite_ids),
                auto_apply_candidate=False,
                payload={"connector_refs": list(connector_refs)},
            )
        )
        _append_unique(prerequisite_ids, step_id)


def _add_bindable_processor_step_if_needed(
    *,
    steps: list[MarketActionStep],
    prerequisite_ids: list[str],
    candidate_processors: list[MarketAIProcessorBindingSummary],
    ai_readiness: MarketAIInstanceProductReadiness,
    need_binding_target: bool,
) -> None:
    if candidate_processors:
        return
    if not need_binding_target and ai_readiness.ai_binding_state != "no_bindable_processor":
        return

    step_id = "add-bindable-processor"
    steps.append(
        _build_step(
            step_id=step_id,
            step_type="add_bindable_processor",
            title="Add a bindable LLM processor to this AI instance",
            description="This AI instance needs at least one LLM processor before a market tool can be bound.",
            required=True,
            blocking=True,
            depends_on=list(prerequisite_ids),
            auto_apply_candidate=False,
            payload={"required_processor_type": "llm"},
        )
    )
    _append_unique(prerequisite_ids, step_id)


def _add_prebuilt_tool_binding_step(
    *,
    steps: list[MarketActionStep],
    prerequisite_ids: list[str],
    ai_readiness: MarketAIInstanceProductReadiness,
    candidate_processors: list[MarketAIProcessorBindingSummary],
    target_processor_ids: list[UUID] | None,
) -> None:
    if not ai_readiness.unbound_tool_refs:
        return

    steps.append(
        _build_step(
            step_id="bind-prebuilt-tool",
            step_type="bind_prebuilt_tool",
            title="Bind the required prebuilt tool to this AI instance",
            description="Bind each unbound prebuilt tool ref to at least one candidate LLM processor.",
            required=True,
            blocking=True,
            depends_on=list(prerequisite_ids),
            auto_apply_candidate=True,
            payload={
                "declared_tool_refs": list(ai_readiness.declared_prebuilt_tool_refs),
                "unbound_tool_refs": list(ai_readiness.unbound_tool_refs),
                "candidate_processors": _serialize_candidate_processors(candidate_processors),
                "target_processor_ids": [str(processor_id) for processor_id in target_processor_ids or []],
            },
        )
    )


def _add_custom_tool_steps(
    *,
    steps: list[MarketActionStep],
    prerequisite_ids: list[str],
    product: MarketProductDetail,
    ai_readiness: MarketAIInstanceProductReadiness,
    candidate_processors: list[MarketAIProcessorBindingSummary],
    target_processor_ids: list[UUID] | None,
) -> None:
    required_env_vars = ordered_unique_text(
        [env_var.name for env_var in product.integration.env_vars if env_var.required]
    )
    custom_tool_support = resolve_market_custom_tool_support(product)
    generated_tool_name = custom_tool_support.generated_tool_name
    generated_tool_exists = ai_readiness.user_readiness.tool_readiness.generated_custom_tool_exists

    create_step_id = "create-custom-tool"
    bind_depends_on = list(prerequisite_ids)
    if not generated_tool_exists:
        steps.append(
            _build_step(
                step_id=create_step_id,
                step_type="create_custom_tool",
                title="Create a custom tool for this product",
                description="Provision a deterministic market-generated custom tool from the product adapter hint.",
                required=True,
                blocking=True,
                depends_on=list(prerequisite_ids),
                auto_apply_candidate=custom_tool_support.apply_supported_in_v0,
                payload={
                    "install_adapter_hint": product.integration.install_adapter_hint.model_dump(),
                    "adapter_key": custom_tool_support.adapter_key,
                    "generated_tool_name": generated_tool_name,
                    "auth_methods": list(product.integration.auth_methods),
                    "required_env_vars": required_env_vars,
                    "product_slug": product.slug,
                    "apply_supported_in_v0": custom_tool_support.apply_supported_in_v0,
                    "apply_support_reason": custom_tool_support.apply_support_reason,
                },
            )
        )
        _append_unique(bind_depends_on, create_step_id)

    if candidate_processors and generated_tool_name:
        steps.append(
            _build_step(
                step_id="bind-custom-tool",
                step_type="bind_custom_tool",
                title="Bind the generated custom tool to this AI instance",
                description="Bind the generated market custom tool to a target LLM processor in this AI instance.",
                required=True,
                blocking=True,
                depends_on=bind_depends_on,
                auto_apply_candidate=custom_tool_support.apply_supported_in_v0,
                payload={
                    "adapter_key": custom_tool_support.adapter_key,
                    "generated_tool_name": generated_tool_name,
                    "candidate_processors": _serialize_candidate_processors(candidate_processors),
                    "target_processor_ids": [str(processor_id) for processor_id in target_processor_ids or []],
                    "tool_source_step_id": create_step_id,
                    "apply_supported_in_v0": custom_tool_support.apply_supported_in_v0,
                    "apply_support_reason": custom_tool_support.apply_support_reason,
                },
            )
        )


def _add_manual_setup_step(
    *,
    steps: list[MarketActionStep],
    prerequisite_ids: list[str],
    product: MarketProductDetail,
) -> None:
    steps.append(
        _build_step(
            step_id="manual-setup",
            step_type="manual_setup",
            title="Complete manual setup for this product",
            description="The current catalog truth does not declare a fully automatable binding path for this product yet.",
            required=True,
            blocking=True,
            depends_on=list(prerequisite_ids),
            auto_apply_candidate=False,
            payload={
                "install_adapter_hint": product.integration.install_adapter_hint.model_dump(),
                "auth_methods": list(product.integration.auth_methods),
            },
        )
    )


def _derive_draft_state(steps: list[MarketActionStep]) -> str:
    required_steps = [step for step in steps if step.required]
    if not required_steps:
        return "already_ready"
    if any(not step.auto_apply_candidate for step in required_steps):
        return "blocked"
    return "actionable"


def _build_blocking_reasons(steps: list[MarketActionStep]) -> list[str]:
    reasons: list[str] = []
    for step in steps:
        if step.required and step.blocking:
            _append_unique(reasons, step.title)
    return reasons


async def build_ai_instance_product_action_draft(
    *,
    db: AsyncSession,
    user_id: UUID,
    ai_instance_id: UUID,
    slug: str,
    request: MarketActionDraftRequest,
) -> MarketActionDraftResponse:
    normalized_target_processor_ids = _normalize_target_processor_ids(request.target_processor_ids)
    ai_readiness = (
        await get_owned_ai_instance_product_readiness(
            db=db,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            slug=slug,
        )
    ).readiness
    product = get_public_product_detail(slug).product
    candidate_processors = _select_candidate_processors(
        processor_summaries=ai_readiness.processor_summaries,
        target_processor_ids=normalized_target_processor_ids,
    )

    steps: list[MarketActionStep] = []
    prerequisite_ids: list[str] = []

    _maybe_add_review_step(
        steps=steps,
        include_optional_review_steps=request.include_optional_review_steps,
        product=product,
        ai_readiness=ai_readiness,
    )
    _add_env_steps(
        steps=steps,
        prerequisite_ids=prerequisite_ids,
        product=product,
        ai_readiness=ai_readiness,
    )
    _add_connector_steps(
        steps=steps,
        prerequisite_ids=prerequisite_ids,
        ai_readiness=ai_readiness,
    )

    need_binding_target = bool(ai_readiness.unbound_tool_refs) or (
        ai_readiness.ai_binding_state == "custom_tool_binding_required"
        or ai_readiness.user_readiness_state == "custom_tool_required"
    )
    _add_bindable_processor_step_if_needed(
        steps=steps,
        prerequisite_ids=prerequisite_ids,
        candidate_processors=candidate_processors,
        ai_readiness=ai_readiness,
        need_binding_target=need_binding_target,
    )

    if ai_readiness.unbound_tool_refs:
        _add_prebuilt_tool_binding_step(
            steps=steps,
            prerequisite_ids=prerequisite_ids,
            ai_readiness=ai_readiness,
            candidate_processors=candidate_processors,
            target_processor_ids=normalized_target_processor_ids,
        )

    if (
        ai_readiness.ai_binding_state == "custom_tool_binding_required"
        or ai_readiness.user_readiness_state == "custom_tool_required"
    ):
        _add_custom_tool_steps(
            steps=steps,
            prerequisite_ids=prerequisite_ids,
            product=product,
            ai_readiness=ai_readiness,
            candidate_processors=candidate_processors,
            target_processor_ids=normalized_target_processor_ids,
        )

    if ai_readiness.ai_binding_state == "manual_binding_required" and not ai_readiness.unbound_tool_refs:
        _add_manual_setup_step(
            steps=steps,
            prerequisite_ids=prerequisite_ids,
            product=product,
        )

    draft = MarketActionDraft(
        draft_state=_derive_draft_state(steps),
        product=_build_product_ref(product),
        ai_instance=_build_ai_instance_ref(ai_readiness),
        user_readiness_state=ai_readiness.user_readiness_state,
        ai_binding_state=ai_readiness.ai_binding_state,
        conservative_acquisition_hint=ai_readiness.user_readiness.conservative_acquisition_hint,
        blocking_reasons=_build_blocking_reasons(steps),
        steps=steps,
    )
    return MarketActionDraftResponse(draft=draft)


__all__ = [
    "MarketAIInstanceAccessDeniedError",
    "MarketAIInstanceNotFoundError",
    "MarketInvalidActionDraftRequestError",
    "MarketInvalidReadinessRequestError",
    "build_ai_instance_product_action_draft",
]
