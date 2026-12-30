from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.schemas.cognitive_architecture import ProcessorUnitUpdate
from kait_os_main.schemas.market_action_apply import (
    MarketActionApplyAIInstanceRef,
    MarketActionApplyProductRef,
    MarketActionApplyRequest,
    MarketActionApplyResponse,
    MarketActionApplyStepResult,
)
from kait_os_main.schemas.market_action_draft import MarketActionDraftRequest, MarketActionStep
from kait_os_main.services.market.action_draft_service import (
    MarketInvalidActionDraftRequestError,
    build_ai_instance_product_action_draft,
)
from kait_os_main.services.market.ai_instance_readiness_service import (
    MarketAIInstanceAccessDeniedError,
    MarketAIInstanceNotFoundError,
    get_owned_ai_instance_product_readiness,
)
from kait_os_main.services.market.catalog_query_service import (
    MarketCatalogUnavailableError,
    MarketPublicProductNotFoundError,
    get_public_product_detail,
)
from kait_os_main.services.market.custom_tool_service import (
    MarketCustomToolConflictError,
    MarketUnsupportedCustomToolAdapterError,
    get_existing_market_custom_tool,
    provision_market_custom_tool,
    resolve_market_custom_tool_support,
)
from kait_os_main.services.market.readiness_service import MarketInvalidReadinessRequestError
from kait_os_main.services.system.user_env_service import UserEnvService
from kait_os_main.services.tools.allowed_tools_reconciler import (
    get_all_available_tool_names,
    normalize_allowed_tool_names,
)

SUPPORTED_MUTATION_STEP_TYPES = frozenset(
    {"add_env_var", "bind_prebuilt_tool", "create_custom_tool", "bind_custom_tool"}
)


class MarketInvalidActionApplyRequestError(ValueError):
    """Raised when action-apply input does not satisfy the apply contract."""


@dataclass(frozen=True)
class _PreparedEnvMutation:
    env_var_name: str
    env_value: str


@dataclass(frozen=True)
class _PreparedToolBindingMutation:
    processor_id: UUID
    processor_name: str
    normalized_requested_tool_refs: tuple[str, ...]
    tool_refs_to_add: tuple[str, ...]


@dataclass(frozen=True)
class _PreparedCustomToolProvisionMutation:
    tool_name: str
    adapter_key: str


@dataclass(frozen=True)
class _PreparedStepExecution:
    step: MarketActionStep
    prepared_result: MarketActionApplyStepResult | None = None
    env_mutation: _PreparedEnvMutation | None = None
    binding_mutation: _PreparedToolBindingMutation | None = None
    custom_tool_mutation: _PreparedCustomToolProvisionMutation | None = None


def _validate_requested_step_ids(step_ids: list[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for step_id in step_ids:
        candidate = str(step_id or "").strip()
        if not candidate:
            raise MarketInvalidActionApplyRequestError("step_ids must not contain blank values")
        if candidate in seen:
            raise MarketInvalidActionApplyRequestError("step_ids must not contain duplicates")
        seen.add(candidate)
        normalized.append(candidate)
    if not normalized:
        raise MarketInvalidActionApplyRequestError("step_ids must contain at least one planned step id")
    return normalized


def _normalize_explicit_env_value(
    *,
    env_var_name: str,
    env_value: str | None,
    step: MarketActionStep,
) -> _PreparedStepExecution | None:
    if env_value is None:
        return _PreparedStepExecution(
            step=step,
            prepared_result=_build_step_result(
                step=step,
                status="failed",
                reason_code="MISSING_ENV_VALUE",
                message=f"Provide env_values.{env_var_name} to apply this step.",
                affected_env_var_names=[env_var_name],
            ),
        )

    normalized_env_value = str(env_value).strip()
    if not normalized_env_value:
        return _PreparedStepExecution(
            step=step,
            prepared_result=_build_step_result(
                step=step,
                status="failed",
                reason_code="INVALID_ENV_VALUE",
                message=f"Provide a non-empty value for {env_var_name}.",
                affected_env_var_names=[env_var_name],
            ),
        )

    normalized_candidate = normalized_env_value.casefold()
    placeholder_candidates = {
        env_var_name.casefold(),
        f"${env_var_name}".casefold(),
        f"${{{env_var_name}}}".casefold(),
    }
    if normalized_candidate in placeholder_candidates:
        return _PreparedStepExecution(
            step=step,
            prepared_result=_build_step_result(
                step=step,
                status="failed",
                reason_code="INVALID_ENV_VALUE",
                message=(
                    f"Provide the real credential value for {env_var_name}, "
                    "not the env var name or a placeholder."
                ),
                affected_env_var_names=[env_var_name],
            ),
        )

    return _PreparedStepExecution(
        step=step,
        env_mutation=_PreparedEnvMutation(env_var_name=env_var_name, env_value=normalized_env_value),
    )


def _build_product_ref(product) -> MarketActionApplyProductRef:
    return MarketActionApplyProductRef(
        product_id=product.product_id,
        slug=product.slug,
        name=product.name,
        provider_name=product.provider_name,
    )


def _build_ai_instance_ref(ai_instance) -> MarketActionApplyAIInstanceRef:
    return MarketActionApplyAIInstanceRef(
        ai_instance_id=ai_instance.ai_instance_id,
        name=ai_instance.name,
    )


def _build_step_result(
    *,
    step: MarketActionStep,
    status: str,
    message: str,
    reason_code: str | None = None,
    affected_env_var_names: list[str] | None = None,
    affected_tool_refs: list[str] | None = None,
    affected_user_tool_id: UUID | None = None,
    tool_provisioning_action: str | None = None,
    target_processor_id: UUID | None = None,
    target_processor_name: str | None = None,
) -> MarketActionApplyStepResult:
    return MarketActionApplyStepResult(
        step_id=step.step_id,
        step_type=step.step_type,
        status=status,
        reason_code=reason_code,
        message=message,
        affected_env_var_names=list(affected_env_var_names or []),
        affected_tool_refs=list(affected_tool_refs or []),
        affected_user_tool_id=affected_user_tool_id,
        tool_provisioning_action=tool_provisioning_action,
        target_processor_id=target_processor_id,
        target_processor_name=target_processor_name,
    )


def _resolve_selected_steps(draft_steps: list[MarketActionStep], requested_step_ids: list[str]) -> list[MarketActionStep]:
    by_id = {step.step_id: step for step in draft_steps}
    missing = [step_id for step_id in requested_step_ids if step_id not in by_id]
    if missing:
        joined = ", ".join(missing)
        raise MarketInvalidActionApplyRequestError(
            f"Requested step ids are not present in the current draft: {joined}"
        )
    return [by_id[step_id] for step_id in requested_step_ids]


def _build_unresolved_prerequisite_result(
    *,
    step: MarketActionStep,
    dependency_step_id: str,
    dependency_title: str | None,
) -> _PreparedStepExecution:
    dependency_label = dependency_title or dependency_step_id
    return _PreparedStepExecution(
        step=step,
        prepared_result=_build_step_result(
            step=step,
            status="failed",
            reason_code="PREREQUISITE_REQUIRED",
            message=f"Complete '{dependency_label}' before applying this step.",
        ),
    )


def _resolve_single_target_processor_id(
    *,
    step: MarketActionStep,
    request: MarketActionApplyRequest,
) -> tuple[UUID | None, str | None, str | None]:
    candidate_processors = list(step.payload.get("candidate_processors") or [])
    if not candidate_processors:
        return None, None, "This step does not currently expose a bindable target processor."

    candidate_by_id: dict[UUID, dict] = {}
    for item in candidate_processors:
        try:
            processor_id = UUID(str(item.get("processor_id")))
        except Exception:
            continue
        candidate_by_id[processor_id] = item

    if request.target_processor_id is not None:
        selected = candidate_by_id.get(request.target_processor_id)
        if selected is None:
            return None, None, "The requested target processor is not a valid bindable processor for this draft."
        return request.target_processor_id, str(selected.get("name") or "").strip() or None, None

    if len(candidate_by_id) == 1:
        processor_id, selected = next(iter(candidate_by_id.items()))
        return processor_id, str(selected.get("name") or "").strip() or None, None

    return None, None, "This step requires target_processor_id because multiple bindable processors are available."


async def _preflight_add_env_var_step(
    *,
    step: MarketActionStep,
    request: MarketActionApplyRequest,
) -> _PreparedStepExecution:
    env_var_name = str(step.payload.get("env_var_name") or "").strip()
    if not env_var_name:
        return _PreparedStepExecution(
            step=step,
            prepared_result=_build_step_result(
                step=step,
                status="failed",
                reason_code="INVALID_DRAFT_STEP",
                message="The current draft is missing env_var_name for this step.",
            ),
        )

    env_values = request.env_values or {}
    return _normalize_explicit_env_value(
        env_var_name=env_var_name,
        env_value=env_values.get(env_var_name),
        step=step,
    )


async def _preflight_bind_tool_refs(
    *,
    db: AsyncSession,
    user_id: UUID,
    step: MarketActionStep,
    request: MarketActionApplyRequest,
    available_tool_names: set[str] | None,
    normalized_requested_tool_refs: tuple[str, ...],
) -> tuple[_PreparedStepExecution, set[str] | None]:
    target_processor_id, target_processor_name, processor_error = _resolve_single_target_processor_id(
        step=step,
        request=request,
    )
    if processor_error is not None:
        return (
            _PreparedStepExecution(
                step=step,
                prepared_result=_build_step_result(
                    step=step,
                    status="failed",
                    reason_code="TARGET_PROCESSOR_REQUIRED"
                    if request.target_processor_id is None
                    else "TARGET_PROCESSOR_INVALID",
                    message=processor_error,
                ),
            ),
            available_tool_names,
        )

    if not normalized_requested_tool_refs:
        return (
            _PreparedStepExecution(
                step=step,
                prepared_result=_build_step_result(
                    step=step,
                    status="failed",
                    reason_code="INVALID_DRAFT_STEP",
                    message="The current draft is missing tool refs for this binding step.",
                    target_processor_id=target_processor_id,
                    target_processor_name=target_processor_name,
                ),
            ),
            available_tool_names,
        )

    resolved_available_tool_names = available_tool_names
    if resolved_available_tool_names is None:
        resolved_available_tool_names = await get_all_available_tool_names(db=db, user_id=user_id)

    missing_tool_refs = [
        tool_ref for tool_ref in normalized_requested_tool_refs if tool_ref not in resolved_available_tool_names
    ]
    if missing_tool_refs:
        return (
            _PreparedStepExecution(
                step=step,
                prepared_result=_build_step_result(
                    step=step,
                    status="failed",
                    reason_code="TOOL_REF_NOT_FOUND",
                    message="One or more requested tool refs are not available in the current tool registry.",
                    affected_tool_refs=missing_tool_refs,
                    target_processor_id=target_processor_id,
                    target_processor_name=target_processor_name,
                ),
            ),
            resolved_available_tool_names,
        )

    processor = await crud_cognitive_architecture.get_processor_unit(db=db, processor_id=target_processor_id)
    if processor is None:
        return (
            _PreparedStepExecution(
                step=step,
                prepared_result=_build_step_result(
                    step=step,
                    status="failed",
                    reason_code="TARGET_PROCESSOR_INVALID",
                    message="The selected processor no longer exists.",
                    target_processor_id=target_processor_id,
                    target_processor_name=target_processor_name,
                ),
            ),
            resolved_available_tool_names,
        )

    current_allowed_tools = normalize_allowed_tool_names(getattr(processor, "allowed_tools", []) or [])
    tool_refs_to_add = tuple(tool_ref for tool_ref in normalized_requested_tool_refs if tool_ref not in current_allowed_tools)
    if not tool_refs_to_add:
        return (
            _PreparedStepExecution(
                step=step,
                prepared_result=_build_step_result(
                    step=step,
                    status="skipped",
                    reason_code="ALREADY_BOUND",
                    message="The selected processor already has all requested tool refs bound.",
                    affected_tool_refs=list(normalized_requested_tool_refs),
                    target_processor_id=target_processor_id,
                    target_processor_name=target_processor_name,
                ),
            ),
            resolved_available_tool_names,
        )

    return (
        _PreparedStepExecution(
            step=step,
            binding_mutation=_PreparedToolBindingMutation(
                processor_id=target_processor_id,
                processor_name=target_processor_name or "",
                normalized_requested_tool_refs=normalized_requested_tool_refs,
                tool_refs_to_add=tool_refs_to_add,
            ),
        ),
        resolved_available_tool_names,
    )


async def _preflight_bind_prebuilt_tool_step(
    *,
    db: AsyncSession,
    user_id: UUID,
    step: MarketActionStep,
    request: MarketActionApplyRequest,
    available_tool_names: set[str] | None,
) -> tuple[_PreparedStepExecution, set[str] | None]:
    normalized_requested_tool_refs = tuple(
        normalize_allowed_tool_names(
            list(step.payload.get("unbound_tool_refs") or []) or list(step.payload.get("declared_tool_refs") or [])
        )
    )
    return await _preflight_bind_tool_refs(
        db=db,
        user_id=user_id,
        step=step,
        request=request,
        available_tool_names=available_tool_names,
        normalized_requested_tool_refs=normalized_requested_tool_refs,
    )


async def _preflight_create_custom_tool_step(
    *,
    db: AsyncSession,
    user_id: UUID,
    product,
    step: MarketActionStep,
) -> _PreparedStepExecution:
    support = resolve_market_custom_tool_support(product)
    if not support.supported or not support.apply_supported_in_v0 or support.generated_tool_name is None:
        return _PreparedStepExecution(
            step=step,
            prepared_result=_build_step_result(
                step=step,
                status="not_supported",
                reason_code="STEP_TYPE_NOT_SUPPORTED_IN_V0",
                message=support.apply_support_reason,
            ),
        )

    try:
        existing = await get_existing_market_custom_tool(db=db, user_id=user_id, product=product)
    except MarketCustomToolConflictError as exc:
        return _PreparedStepExecution(
            step=step,
            prepared_result=_build_step_result(
                step=step,
                status="failed",
                reason_code="TOOL_NAME_CONFLICT",
                message=str(exc),
                affected_tool_refs=[support.generated_tool_name],
            ),
        )

    if existing is not None:
        return _PreparedStepExecution(
            step=step,
            prepared_result=_build_step_result(
                step=step,
                status="skipped",
                reason_code="ALREADY_PROVISIONED",
                message="The generated market custom tool already exists for this user.",
                affected_tool_refs=[support.generated_tool_name],
                affected_user_tool_id=getattr(existing, "tool_id", None),
                tool_provisioning_action="reused",
            ),
        )

    return _PreparedStepExecution(
        step=step,
        custom_tool_mutation=_PreparedCustomToolProvisionMutation(
            tool_name=support.generated_tool_name,
            adapter_key=support.adapter_key or "",
        ),
    )


async def _preflight_bind_custom_tool_step(
    *,
    db: AsyncSession,
    user_id: UUID,
    product,
    step: MarketActionStep,
    request: MarketActionApplyRequest,
    available_tool_names: set[str] | None,
) -> tuple[_PreparedStepExecution, set[str] | None]:
    support = resolve_market_custom_tool_support(product)
    if not support.supported or not support.apply_supported_in_v0 or support.generated_tool_name is None:
        return (
            _PreparedStepExecution(
                step=step,
                prepared_result=_build_step_result(
                    step=step,
                    status="not_supported",
                    reason_code="STEP_TYPE_NOT_SUPPORTED_IN_V0",
                    message=support.apply_support_reason,
                ),
            ),
            available_tool_names,
        )

    try:
        existing = await get_existing_market_custom_tool(db=db, user_id=user_id, product=product)
    except MarketCustomToolConflictError as exc:
        return (
            _PreparedStepExecution(
                step=step,
                prepared_result=_build_step_result(
                    step=step,
                    status="failed",
                    reason_code="TOOL_NAME_CONFLICT",
                    message=str(exc),
                    affected_tool_refs=[support.generated_tool_name],
                ),
            ),
            available_tool_names,
        )

    if existing is None:
        source_step_id = str(step.payload.get("tool_source_step_id") or "").strip()
        if not source_step_id or source_step_id not in set(request.step_ids):
            return (
                _PreparedStepExecution(
                    step=step,
                    prepared_result=_build_step_result(
                        step=step,
                        status="failed",
                        reason_code="TOOL_NOT_CREATED",
                        message="Create the generated custom tool before attempting to bind it.",
                        affected_tool_refs=[support.generated_tool_name],
                    ),
                ),
                available_tool_names,
            )

        predicted_available_tool_names = set(available_tool_names or set())
        predicted_available_tool_names.add(support.generated_tool_name)
        available_tool_names = predicted_available_tool_names

    return await _preflight_bind_tool_refs(
        db=db,
        user_id=user_id,
        step=step,
        request=request,
        available_tool_names=available_tool_names,
        normalized_requested_tool_refs=(support.generated_tool_name,),
    )


async def _preflight_step(
    *,
    db: AsyncSession,
    user_id: UUID,
    product,
    step: MarketActionStep,
    request: MarketActionApplyRequest,
    available_tool_names: set[str] | None,
) -> tuple[_PreparedStepExecution, set[str] | None]:
    if step.step_type not in SUPPORTED_MUTATION_STEP_TYPES:
        return (
            _PreparedStepExecution(
                step=step,
                prepared_result=_build_step_result(
                    step=step,
                    status="not_supported",
                    reason_code="STEP_TYPE_NOT_SUPPORTED_IN_V0",
                    message=f"Step type '{step.step_type}' is planning-only in v0.",
                ),
            ),
            available_tool_names,
        )

    if step.step_type == "add_env_var":
        return await _preflight_add_env_var_step(step=step, request=request), available_tool_names

    if step.step_type == "create_custom_tool":
        return (
            await _preflight_create_custom_tool_step(
                db=db,
                user_id=user_id,
                product=product,
                step=step,
            ),
            available_tool_names,
        )

    if step.step_type == "bind_custom_tool":
        return await _preflight_bind_custom_tool_step(
            db=db,
            user_id=user_id,
            product=product,
            step=step,
            request=request,
            available_tool_names=available_tool_names,
        )

    return await _preflight_bind_prebuilt_tool_step(
        db=db,
        user_id=user_id,
        step=step,
        request=request,
        available_tool_names=available_tool_names,
    )


async def _apply_env_mutation(
    *,
    db: AsyncSession,
    user_id: UUID,
    step: MarketActionStep,
    mutation: _PreparedEnvMutation,
) -> MarketActionApplyStepResult:
    success = await UserEnvService.set_env(
        db=db,
        user_id=user_id,
        key=mutation.env_var_name,
        value=mutation.env_value,
        category="tools",
        label=mutation.env_var_name,
    )
    if not success:
        return _build_step_result(
            step=step,
            status="failed",
            reason_code="ENV_WRITE_FAILED",
            message=f"Failed to store env var {mutation.env_var_name}.",
            affected_env_var_names=[mutation.env_var_name],
        )

    return _build_step_result(
        step=step,
        status="applied",
        message=f"Stored env var {mutation.env_var_name}.",
        affected_env_var_names=[mutation.env_var_name],
    )


async def _apply_tool_binding_mutation(
    *,
    db: AsyncSession,
    step: MarketActionStep,
    mutation: _PreparedToolBindingMutation,
) -> MarketActionApplyStepResult:
    processor = await crud_cognitive_architecture.get_processor_unit(db=db, processor_id=mutation.processor_id)
    if processor is None:
        return _build_step_result(
            step=step,
            status="failed",
            reason_code="TARGET_PROCESSOR_INVALID",
            message="The selected processor no longer exists.",
            target_processor_id=mutation.processor_id,
            target_processor_name=mutation.processor_name or None,
        )

    current_allowed_tools = normalize_allowed_tool_names(getattr(processor, "allowed_tools", []) or [])
    next_allowed_tools = normalize_allowed_tool_names(current_allowed_tools + list(mutation.tool_refs_to_add))
    if next_allowed_tools == current_allowed_tools:
        return _build_step_result(
            step=step,
            status="skipped",
            reason_code="ALREADY_BOUND",
            message="The selected processor already has all requested tool refs bound.",
            affected_tool_refs=list(mutation.normalized_requested_tool_refs),
            target_processor_id=mutation.processor_id,
            target_processor_name=mutation.processor_name or None,
        )

    updated = await crud_cognitive_architecture.update_processor_unit(
        db=db,
        processor_id=mutation.processor_id,
        processor_data=ProcessorUnitUpdate(allowed_tools=next_allowed_tools),
    )
    if updated is None:
        await db.rollback()
        return _build_step_result(
            step=step,
            status="failed",
            reason_code="PROCESSOR_UPDATE_FAILED",
            message="Failed to update allowed tools for the selected processor.",
            affected_tool_refs=list(mutation.tool_refs_to_add),
            target_processor_id=mutation.processor_id,
            target_processor_name=mutation.processor_name or None,
        )

    await db.commit()
    success_message = "Bound the requested prebuilt tool refs to the selected processor."
    if step.step_type == "bind_custom_tool":
        success_message = "Bound the generated custom tool to the selected processor."
    return _build_step_result(
        step=step,
        status="applied",
        message=success_message,
        affected_tool_refs=list(mutation.tool_refs_to_add),
        target_processor_id=mutation.processor_id,
        target_processor_name=mutation.processor_name or None,
    )


async def _apply_custom_tool_mutation(
    *,
    db: AsyncSession,
    user_id: UUID,
    product,
    step: MarketActionStep,
    mutation: _PreparedCustomToolProvisionMutation,
) -> MarketActionApplyStepResult:
    try:
        provisioned = await provision_market_custom_tool(
            db=db,
            user_id=user_id,
            product=product,
        )
    except MarketUnsupportedCustomToolAdapterError as exc:
        await db.rollback()
        return _build_step_result(
            step=step,
            status="not_supported",
            reason_code="STEP_TYPE_NOT_SUPPORTED_IN_V0",
            message=str(exc),
        )
    except MarketCustomToolConflictError as exc:
        await db.rollback()
        return _build_step_result(
            step=step,
            status="failed",
            reason_code="TOOL_NAME_CONFLICT",
            message=str(exc),
            affected_tool_refs=[mutation.tool_name],
        )

    if provisioned.action == "created":
        await db.commit()

    return _build_step_result(
        step=step,
        status="applied",
        message=(
            "Created the generated market custom tool."
            if provisioned.action == "created"
            else "Reused the existing generated market custom tool."
        ),
        affected_tool_refs=[provisioned.tool_name],
        affected_user_tool_id=provisioned.tool_id,
        tool_provisioning_action=provisioned.action,
    )


def _derive_apply_status(step_results: list[MarketActionApplyStepResult]) -> str:
    statuses = [result.status for result in step_results]
    if statuses and all(status in {"applied", "skipped"} for status in statuses):
        return "success"
    if any(status == "applied" for status in statuses):
        return "partial"
    return "failed"


def _build_abort_results(preflight_steps: list[_PreparedStepExecution]) -> list[MarketActionApplyStepResult]:
    results: list[MarketActionApplyStepResult] = []
    has_blocker = any(
        item.prepared_result is not None and item.prepared_result.status in {"failed", "not_supported"}
        for item in preflight_steps
    )
    for item in preflight_steps:
        if item.prepared_result is not None:
            results.append(item.prepared_result)
            continue
        if has_blocker:
            results.append(
                _build_step_result(
                    step=item.step,
                    status="skipped",
                    reason_code="ABORTED_BY_PRECHECK",
                    message="No mutation was attempted because allow_partial_apply is false and another selected step was not executable.",
                )
            )
    return results


def _build_dependency_block_result(
    *,
    step: MarketActionStep,
    dependency_step_id: str,
) -> MarketActionApplyStepResult:
    return _build_step_result(
        step=step,
        status="skipped",
        reason_code="BLOCKED_BY_DEPENDENCY",
        message=(
            f"Step '{step.step_id}' was not attempted because dependency "
            f"'{dependency_step_id}' did not complete successfully."
        ),
    )


async def apply_ai_instance_product_action_draft(
    *,
    db: AsyncSession,
    user_id: UUID,
    ai_instance_id: UUID,
    slug: str,
    request: MarketActionApplyRequest,
) -> MarketActionApplyResponse:
    requested_step_ids = _validate_requested_step_ids(request.step_ids)
    draft_response = await build_ai_instance_product_action_draft(
        db=db,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        slug=slug,
        request=MarketActionDraftRequest(),
    )
    product = get_public_product_detail(slug).product
    selected_steps = _resolve_selected_steps(draft_response.draft.steps, requested_step_ids)
    draft_steps_by_id = {step.step_id: step for step in draft_response.draft.steps}
    requested_step_id_set = set(requested_step_ids)

    preflight_steps: list[_PreparedStepExecution] = []
    available_tool_names: set[str] | None = None
    for step in selected_steps:
        unresolved_dependency_id = next(
            (
                dependency_step_id
                for dependency_step_id in step.depends_on
                if dependency_step_id in draft_steps_by_id and dependency_step_id not in requested_step_id_set
            ),
            None,
        )
        if unresolved_dependency_id is not None:
            dependency_title = draft_steps_by_id[unresolved_dependency_id].title
            preflight_steps.append(
                _build_unresolved_prerequisite_result(
                    step=step,
                    dependency_step_id=unresolved_dependency_id,
                    dependency_title=dependency_title,
                )
            )
            continue

        prepared, available_tool_names = await _preflight_step(
            db=db,
            user_id=user_id,
            product=product,
            step=step,
            request=request,
            available_tool_names=available_tool_names,
        )
        preflight_steps.append(prepared)

    if not request.allow_partial_apply and any(
        item.prepared_result is not None and item.prepared_result.status in {"failed", "not_supported"}
        for item in preflight_steps
    ):
        step_results = _build_abort_results(preflight_steps)
    else:
        step_results: list[MarketActionApplyStepResult] = []
        step_results_by_id: dict[str, MarketActionApplyStepResult] = {}
        for item in preflight_steps:
            blocked_dependency_id = next(
                (
                    dependency_step_id
                    for dependency_step_id in item.step.depends_on
                    if dependency_step_id in step_results_by_id
                    and step_results_by_id[dependency_step_id].status not in {"applied", "skipped"}
                ),
                None,
            )
            if blocked_dependency_id is not None:
                blocked_result = _build_dependency_block_result(
                    step=item.step,
                    dependency_step_id=blocked_dependency_id,
                )
                step_results.append(blocked_result)
                step_results_by_id[item.step.step_id] = blocked_result
                continue
            if item.prepared_result is not None:
                step_results.append(item.prepared_result)
                step_results_by_id[item.step.step_id] = item.prepared_result
                continue
            if item.env_mutation is not None:
                result = await _apply_env_mutation(
                    db=db,
                    user_id=user_id,
                    step=item.step,
                    mutation=item.env_mutation,
                )
                step_results.append(result)
                step_results_by_id[item.step.step_id] = result
                continue
            if item.custom_tool_mutation is not None:
                result = await _apply_custom_tool_mutation(
                    db=db,
                    user_id=user_id,
                    product=product,
                    step=item.step,
                    mutation=item.custom_tool_mutation,
                )
                step_results.append(result)
                step_results_by_id[item.step.step_id] = result
                continue
            if item.binding_mutation is not None:
                result = await _apply_tool_binding_mutation(
                    db=db,
                    step=item.step,
                    mutation=item.binding_mutation,
                )
                step_results.append(result)
                step_results_by_id[item.step.step_id] = result
                continue
            result = _build_step_result(
                step=item.step,
                status="failed",
                reason_code="INVALID_DRAFT_STEP",
                message="The selected step could not be prepared for execution.",
            )
            step_results.append(result)
            step_results_by_id[item.step.step_id] = result

    post_apply_readiness = await get_owned_ai_instance_product_readiness(
        db=db,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        slug=slug,
    )
    return MarketActionApplyResponse(
        product=_build_product_ref(draft_response.draft.product),
        ai_instance=_build_ai_instance_ref(draft_response.draft.ai_instance),
        apply_status=_derive_apply_status(step_results),
        requested_step_ids=requested_step_ids,
        step_results=step_results,
        post_apply_user_readiness_state=post_apply_readiness.readiness.user_readiness_state,
        post_apply_ai_binding_state=post_apply_readiness.readiness.ai_binding_state,
    )


__all__ = [
    "MarketAIInstanceAccessDeniedError",
    "MarketAIInstanceNotFoundError",
    "MarketCatalogUnavailableError",
    "MarketInvalidActionApplyRequestError",
    "MarketInvalidActionDraftRequestError",
    "MarketInvalidReadinessRequestError",
    "MarketPublicProductNotFoundError",
    "SUPPORTED_MUTATION_STEP_TYPES",
    "apply_ai_instance_product_action_draft",
]
