"""Canonical native ``ai_manager(action=...)`` handler."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping

from jsonschema import Draft202012Validator, FormatChecker

from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService, HITLInterrupt
from kait_os_main.services.ai import ai_manager_assembly as _ai_manager_assembly_module
from kait_os_main.services.ai import ai_manager_operation as _ai_manager_operation_module
from kait_os_main.services.ai import ai_manager_processor as _ai_manager_processor_module
from kait_os_main.services.ai import ai_manager_projection as _ai_manager_projection_module
from kait_os_main.services.ai import ai_manager_runtime as _ai_manager_runtime_module
from kait_os_main.services.ai import ai_manager_workflow as _ai_manager_workflow_module
from kait_os_main.services.ai.ai_manager_assembly import AIManagerAssemblyError
from kait_os_main.services.ai.ai_manager_lifecycle import deliver_ai_manager_post_commit
from kait_os_main.services.ai.ai_manager_operation import (
    AIManagerOperationError,
    AIManagerOperationService,
    is_siwc_processor_spec,
)
from kait_os_main.services.ai.ai_manager_plan_store import (
    AIManagerPlanError,
    AIManagerPlanIdentityError,
    AIManagerPlanNotFoundError,
    AIManagerPlanOwnershipError,
    AIManagerPlanReadinessError,
    AIManagerPlanStaleError,
    AIManagerPlanStore,
    AIManagerWorkflowIdentityError,
    AIManagerWorkflowNotFoundError,
    canonical_digest,
)
from kait_os_main.services.ai.ai_manager_processor import AIManagerProcessorError
from kait_os_main.services.ai.ai_manager_profile import AIManagerProfileError
from kait_os_main.services.ai.ai_manager_projection import (
    build_ai_manager_catalog,
    inspect_owned_ai,
)
from kait_os_main.services.ai.ai_manager_runtime import (
    AI_MANAGER_ACTIONS,
    AIManagerRuntimeError,
    adapt_apply_receipt,
    adapt_inspection_projection,
    adapt_plan_summary,
    adapt_smoke_execution_receipt,
    adapt_workflow_receipt,
    build_handshake_projection,
    enforce_flat_action_contract,
    error_response,
    paginate_catalog_projection,
    success_response,
    unwrap_adaptive_kwargs,
)
from kait_os_main.services.execution.ai_manager_smoke import (
    AIManagerSmokeRequest,
    run_ai_manager_smoke_execution,
)
from kait_os_main.services.ai.ai_manager_workflow import (
    normalize_verification_spec,
    run_ai_manager_verification,
)
from kait_os_main.tools.handlers.ai_builder.ai_manager_policy import (
    enforce_ai_manager_action_policy,
    validate_canonical_ai_manager_operation_policy,
)
from kait_os_main.tools.handlers.ai_builder.shared import RuntimeContextMixin
from kait_os_main.tools.handlers.base import BaseHandler, HandlerContext, HandlerResult
from kait_os_main.tools.tool_executor_parts.core.runtime.direct_tool_approval import get_direct_approval_context

logger = logging.getLogger(__name__)


AIManagerAssemblyError = _ai_manager_assembly_module.AIManagerAssemblyError
AIManagerProcessorError = _ai_manager_processor_module.AIManagerProcessorError
AIManagerOperationError = _ai_manager_operation_module.AIManagerOperationError
AIManagerOperationService = _ai_manager_operation_module.AIManagerOperationService
build_ai_manager_catalog = _ai_manager_projection_module.build_ai_manager_catalog
inspect_owned_ai = _ai_manager_projection_module.inspect_owned_ai
normalize_verification_spec = _ai_manager_workflow_module.normalize_verification_spec
run_ai_manager_verification = _ai_manager_workflow_module.run_ai_manager_verification
AI_MANAGER_ACTIONS = _ai_manager_runtime_module.AI_MANAGER_ACTIONS
AIManagerRuntimeError = _ai_manager_runtime_module.AIManagerRuntimeError
adapt_apply_receipt = _ai_manager_runtime_module.adapt_apply_receipt
adapt_inspection_projection = _ai_manager_runtime_module.adapt_inspection_projection
adapt_plan_summary = _ai_manager_runtime_module.adapt_plan_summary
adapt_smoke_execution_receipt = _ai_manager_runtime_module.adapt_smoke_execution_receipt
adapt_workflow_receipt = _ai_manager_runtime_module.adapt_workflow_receipt
build_handshake_projection = _ai_manager_runtime_module.build_handshake_projection
enforce_flat_action_contract = _ai_manager_runtime_module.enforce_flat_action_contract
error_response = _ai_manager_runtime_module.error_response
paginate_catalog_projection = _ai_manager_runtime_module.paginate_catalog_projection
success_response = _ai_manager_runtime_module.success_response


def _skill_request_metadata(runtime_context: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(runtime_context, Mapping):
        return None
    metadata: dict[str, Any] = {}
    for key in (
        "managed_skill_roots",
        "managed_skills_roots",
        "managed_skill_dirs",
        "workspace_root",
        "workspace_path",
        "project_root",
        "root_path",
        "cwd",
        "working_directory",
        "workspace",
    ):
        if runtime_context.get(key) is not None:
            metadata[key] = runtime_context.get(key)
    return metadata or None

_HANDLER_PATH = Path(__file__).resolve()
_HANDLER_MANIFEST_PATH = _HANDLER_PATH.with_name("manifest.json")
try:
    _IMPLEMENTATION_DIGEST = hashlib.sha256(_HANDLER_PATH.read_bytes()).hexdigest()
except FileNotFoundError:
    from kait_os_main.core.system.path_provider import is_packaged_runtime

    if not is_packaged_runtime():
        raise
    # Native builds intentionally omit source files. Do not invent a digest
    # or make diagnostic source hashing a prerequisite for handler import.
    _IMPLEMENTATION_DIGEST = ""
_LOADED_AT = datetime.now(UTC).isoformat().replace("+00:00", "Z")
try:
    _HANDLER_MANIFEST_VERSION = str(
        json.loads(_HANDLER_MANIFEST_PATH.read_text(encoding="utf-8")).get("version") or ""
    )
except Exception:
    _HANDLER_MANIFEST_VERSION = ""
# The manifest already declares the version, so a second hardcoded literal only
# creates drift: handshake reported 0.4.0 while the contract was already 0.5.0.
_IMPLEMENTATION_VERSION = _HANDLER_MANIFEST_VERSION


_PLAN_GUARDS = {"plan_id", "plan_version", "plan_digest"}


def _has_plan_guards(args: Mapping[str, Any]) -> bool:
    return all(args.get(key) is not None and str(args.get(key)).strip() for key in _PLAN_GUARDS)


def _require_siwc_approval(args: Mapping[str, Any], context: dict[str, Any]) -> None:
    if not ApprovalPolicyService().is_active_exact_action_approved("ai_manager", dict(args), context):
        raise HITLInterrupt(tool_name="ai_manager", skeleton_args=dict(args),
                            reason="Approval is required for the exact SIWC plan action.", risk_level="high")


def _policy_error(error: Mapping[str, Any]) -> AIManagerRuntimeError:
    return AIManagerRuntimeError(
        str(error.get("error") or error.get("message") or "AI_MANAGER_CONFIG denied the request."),
        code=str(error.get("error_code") or error.get("code") or "ai_manager_policy_denied"),
        retryable=bool(error.get("retryable", False)),
    )


def _schema_error(args: Mapping[str, Any], manual: Mapping[str, Any]) -> AIManagerRuntimeError | None:
    schema = manual.get("inputs") if isinstance(manual, Mapping) else None
    if not isinstance(schema, Mapping):
        return AIManagerRuntimeError(
            "The AI Manager input schema is unavailable.",
            code="ai_manager_contract_unavailable",
        )
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(dict(args)), key=lambda item: [str(part) for part in item.path])
    if not errors:
        return None
    first = errors[0]
    path = ".".join(str(part) for part in first.absolute_path)
    message = f"{path}: {first.message}" if path else first.message
    return AIManagerRuntimeError(
        "AI Manager input failed schema validation: " + message,
        code="ai_manager_schema_validation_failed",
    )


def _known_error(error: Exception) -> AIManagerRuntimeError:
    if isinstance(error, AIManagerRuntimeError):
        return error

    code: str | None = None
    retryable = bool(getattr(error, "retryable", False))
    if isinstance(error, AIManagerWorkflowNotFoundError):
        code = "ai_manager_workflow_unavailable"
    elif isinstance(error, AIManagerWorkflowIdentityError):
        code = "ai_manager_workflow_identity_invalid"
    elif isinstance(error, AIManagerPlanNotFoundError):
        code = "ai_manager_plan_unavailable"
    elif isinstance(error, AIManagerPlanIdentityError):
        code = "ai_manager_plan_identity_invalid"
    elif isinstance(error, AIManagerPlanOwnershipError):
        code = "ai_manager_plan_unavailable"
    elif isinstance(error, AIManagerPlanStaleError):
        code = "ai_manager_plan_stale"
    elif isinstance(error, AIManagerPlanReadinessError):
        code = "ai_manager_operation_not_ready"
    elif isinstance(error, AIManagerPlanError):
        code = "ai_manager_plan_invalid"
    elif isinstance(error, AIManagerOperationError):
        code = error.code
        retryable = error.retryable
    elif isinstance(error, (AIManagerAssemblyError, AIManagerProcessorError, AIManagerProfileError)):
        code = str(getattr(error, "code", None) or "ai_manager_operation_invalid")

    if code is not None:
        return AIManagerRuntimeError(
            str(error) or "AI Manager request failed.",
            code=code,
            retryable=retryable,
        )

    logger.error(
        "Unexpected AI Manager handler failure",
        exc_info=(type(error), error, error.__traceback__),
    )
    return AIManagerRuntimeError(
        "AI Manager request failed due to an internal error.",
        code="ai_manager_internal_error",
        retryable=False,
    )


class AiManagerHandler(RuntimeContextMixin, BaseHandler):
    """Owner-scoped catalog, inspect, validated plan, and apply-once runtime."""

    PROVIDER_TYPES = {"ai_manager"}
    CATEGORY = "context"
    REQUIRED_EXTRAS = {"db"}

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any],
        context: HandlerContext,
    ) -> HandlerResult:
        del provider
        # Unwrap the lenient adapter's internal bridge once, so the authored
        # action contract and the JSON schema both validate the caller's real
        # fields instead of the internal `_adaptive_kwargs` container.
        args = unwrap_adaptive_kwargs(args)
        action = str(args.get("action") or "").strip().lower()
        try:
            action = enforce_flat_action_contract(args, manual)
            validation_error = _schema_error(args, manual)
            if validation_error is not None:
                raise validation_error

            runtime_context = self._get_context_with_fallback(context)
            db = runtime_context.get("db")
            if db is None and action not in {"test", "handshake"}:
                raise AIManagerRuntimeError("Database session is required.", code="missing_db")
            user_id = coerce_uuid(runtime_context.get("user_id"))
            if user_id is None:
                raise AIManagerRuntimeError(
                    "A valid authenticated user_id is required.",
                    code="missing_user_id",
                )
            current_ai_id = coerce_uuid(runtime_context.get("ai_instance_id"))

            config, policy_error = await enforce_ai_manager_action_policy(
                action=action,
                args=args,
                context=runtime_context,
                tool_name="ai_manager",
                validate_features=action not in {"plan", "provision"},
            )
            if policy_error is not None:
                raise _policy_error(policy_error)

            direct_context = get_direct_approval_context(runtime_context)
            guarded_smoke = action == "test" and _has_plan_guards(args)
            # Plan writes no managed resources and is deduplicated by the plan store.
            # Apply and receipt-bound smoke mark dispatch only after safe revalidation.
            if direct_context is not None and action not in {"plan", "apply"} and not guarded_smoke:
                direct_context.dispatch_started = True

            if action == "handshake":
                return self._handshake(manual=manual)
            if action == "test":
                if guarded_smoke:
                    return await self._test_applied_siwc(db=db, user_id=user_id, current_ai_id=current_ai_id,
                                                        args=args, config=config, runtime_context=runtime_context)
                return await self._test(
                    user_id=user_id,
                    current_ai_id=current_ai_id,
                    args=args,
                )
            if action == "verify":
                return await self._verify(
                    db=db,
                    user_id=user_id,
                    current_ai_id=current_ai_id,
                    args=args,
                )
            if action == "provision":
                return await self._provision(
                    db=db,
                    user_id=user_id,
                    current_ai_id=current_ai_id,
                    args=args,
                    config=config,
                    runtime_context=runtime_context,
                )
            if action == "catalog":
                return await self._catalog(
                    db=db,
                    user_id=user_id,
                    current_ai_id=current_ai_id,
                    args=args,
                    runtime_context=runtime_context,
                )
            if action == "inspect":
                return await self._inspect(db=db, user_id=user_id, current_ai_id=current_ai_id, args=args)
            if action == "plan":
                return await self._plan(
                    db=db,
                    user_id=user_id,
                    current_ai_id=current_ai_id,
                    args=args,
                    config=config,
                    runtime_context=runtime_context,
                )
            return await self._apply(
                db=db,
                user_id=user_id,
                current_ai_id=current_ai_id,
                args=args,
                config=config,
                runtime_context=runtime_context,
            )
        except HITLInterrupt:
            raise
        except Exception as exc:
            return error_response(action, _known_error(exc))

    @staticmethod
    def _handshake(*, manual: Mapping[str, Any]) -> dict[str, Any]:
        from kait_os_main.services.ai.ai_manager_operation import SUPPORTED_PROCESSOR_FIELDS

        try:
            filesystem_digest = hashlib.sha256(_HANDLER_PATH.read_bytes()).hexdigest()
        except OSError:
            filesystem_digest = ""
        try:
            current_manifest_version = str(
                json.loads(_HANDLER_MANIFEST_PATH.read_text(encoding="utf-8")).get("version") or ""
            )
        except Exception:
            current_manifest_version = ""
        contract_path = manual.get("_file_path") or manual.get("_filesystem_path")
        try:
            current_contract_version = str(
                json.loads(Path(str(contract_path)).read_text(encoding="utf-8")).get("version")
                if contract_path
                else manual.get("version") or ""
            )
        except Exception:
            current_contract_version = str(manual.get("version") or "")
        handshake = build_handshake_projection(
            manual=manual,
            implementation_version=_IMPLEMENTATION_VERSION,
            implementation_digest=_IMPLEMENTATION_DIGEST,
            filesystem_implementation_digest=filesystem_digest,
            handler_manifest_version=_HANDLER_MANIFEST_VERSION,
            filesystem_handler_manifest_version=current_manifest_version,
            filesystem_contract_version=current_contract_version,
            loaded_at=_LOADED_AT,
            process_id=os.getpid(),
            supported_actions=AI_MANAGER_ACTIONS,
            supported_processor_fields=sorted(SUPPORTED_PROCESSOR_FIELDS),
        )
        return success_response("handshake", {"handshake": handshake})

    @staticmethod
    async def _verify(
        *,
        db: Any,
        user_id: Any,
        current_ai_id: Any,
        args: Mapping[str, Any],
    ) -> dict[str, Any]:
        target_scope = str(args.get("target_scope") or "self").strip().lower()
        if target_scope == "self" and args.get("target_ai_id") is not None:
            raise AIManagerRuntimeError(
                "The target AI is unavailable to the requesting owner.",
                code="ai_manager_target_unavailable",
            )
        target_ai_id = current_ai_id if target_scope == "self" else coerce_uuid(args.get("target_ai_id"))
        if target_ai_id is None:
            raise AIManagerRuntimeError(
                "The target AI is unavailable to the requesting owner.",
                code="ai_manager_target_unavailable",
            )
        verification = normalize_verification_spec(args.get("verification"))
        result, warnings = await run_ai_manager_verification(
            db=db,
            user_id=user_id,
            current_ai_id=current_ai_id,
            target_ai_id=target_ai_id,
            processor_id=args.get("processor_id"),
            verification=verification,
        )
        return success_response("verify", {"verification": result}, warnings=warnings)

    @staticmethod
    async def _provision(
        *,
        db: Any,
        user_id: Any,
        current_ai_id: Any,
        args: Mapping[str, Any],
        config: Any,
        runtime_context: dict[str, Any],
    ) -> dict[str, Any]:
        idempotency_key = str(args.get("idempotency_key") or "").strip()
        supplied_digest = str(args.get("request_digest") or "").strip()
        if not idempotency_key:
            # A one-shot create has one obvious identity: the request itself.
            # Requiring the caller to invent a key added a round-trip and no safety,
            # because replay protection still comes from the request digest.
            if supplied_digest:
                idempotency_key = f"ai-manager-{supplied_digest[:48]}"
            else:
                idempotency_key = "ai-manager-" + canonical_digest(
                    {
                        "operation": args.get("operation"),
                        "target_scope": args.get("target_scope") or "self",
                        "target_ai_id": args.get("target_ai_id"),
                        "processor_id": args.get("processor_id"),
                        "spec": args.get("spec"),
                        "verification": args.get("verification"),
                    }
                )[:48]
        operation_service = AIManagerOperationService(
            db=db,
            user_id=user_id,
            current_ai_id=current_ai_id,
            config=config,
            request_metadata=_skill_request_metadata(runtime_context),
        )
        store = AIManagerPlanStore(db)
        request_fields = {
            "operation",
            "target_scope",
            "target_ai_id",
            "processor_id",
            "spec",
            "verification",
        }
        has_request_body = any(field in args for field in request_fields)
        if has_request_body:
            verification = normalize_verification_spec(args.get("verification"), require_smoke=False)
            operation = await operation_service.prepare_plan_operation(args)
            request_digest = canonical_digest(
                {"operation": operation, "verification": verification}
            )
            if supplied_digest and supplied_digest != request_digest:
                raise AIManagerWorkflowIdentityError(
                    "request_digest does not match the canonical provision request"
                )
            workflow, replayed = await store.get_or_create_workflow(
                user_id=user_id,
                idempotency_key=idempotency_key,
                request_digest=request_digest,
                operation=operation,
                verification=verification,
            )
        else:
            if not supplied_digest:
                raise AIManagerWorkflowIdentityError(
                    "request_digest is required to continue an existing provision workflow"
                )
            workflow = await store.load_workflow(
                user_id=user_id,
                idempotency_key=idempotency_key,
                request_digest=supplied_digest,
            )
            replayed = True
            operation = dict(workflow.get("operation") or {})
            verification = normalize_verification_spec(workflow.get("verification"), require_smoke=False)
            request_digest = str(workflow.get("request_digest") or "")
        warnings = [str(item) for item in (workflow.get("warnings") or []) if str(item).strip()]

        def validate_operation(persisted_operation: dict[str, Any]) -> None:
            feature_error = validate_canonical_ai_manager_operation_policy(
                gate_action="provision",
                operation=persisted_operation,
                context=runtime_context,
                config=config,
                tool_name="ai_manager",
                approval_args=dict(args),
            )
            if feature_error is not None:
                raise _policy_error(feature_error)

        try:
            validate_operation(operation)
            if not isinstance(workflow.get("plan"), Mapping):
                plan = await store.plan(
                    user_id=user_id,
                    operation=operation,
                    load_state=operation_service.load_state,
                    check_readiness=operation_service.check_readiness,
                )
                workflow = await store.update_workflow(
                    user_id=user_id,
                    idempotency_key=idempotency_key,
                    request_digest=request_digest,
                    patch={"stage": "planned", "plan": plan},
                )

            if not isinstance(workflow.get("receipt"), Mapping):
                plan = workflow.get("plan") if isinstance(workflow.get("plan"), Mapping) else {}
                apply_result = await store.apply(
                    user_id=user_id,
                    plan_id=plan["plan_id"],
                    version=plan["version"],
                    digest=plan["digest"],
                    load_state=operation_service.load_state,
                    check_readiness=operation_service.check_readiness,
                    mutate=operation_service.mutate,
                    validate_operation=validate_operation,
                    post_commit=lambda receipt: deliver_ai_manager_post_commit(
                        db=db,
                        user_id=user_id,
                        receipt=receipt,
                    ),
                    compensate_rollback=operation_service.compensate_uncommitted_side_effects,
                    mark_committed=operation_service.mark_mutation_committed,
                )
                warnings.extend(apply_result.warnings)
                workflow = await store.update_workflow(
                    user_id=user_id,
                    idempotency_key=idempotency_key,
                    request_digest=request_digest,
                    patch={
                        "stage": "applied",
                        "mutation_state": "applied",
                        "receipt": apply_result.receipt,
                        "apply_replayed": apply_result.replayed,
                        "warnings": list(dict.fromkeys(warnings))[:20],
                    },
                )

            if workflow.get("verification_state") != "passed":
                workflow, claimed = await store.claim_workflow_verification(
                    user_id=user_id,
                    idempotency_key=idempotency_key,
                    request_digest=request_digest,
                )
                if claimed:
                    receipt = workflow.get("receipt") if isinstance(workflow.get("receipt"), Mapping) else {}
                    mutation_result = receipt.get("result") if isinstance(receipt.get("result"), Mapping) else {}
                    target_ai_id = coerce_uuid(mutation_result.get("ai_instance_id"))
                    processor_ids = mutation_result.get("processor_ids") if isinstance(mutation_result.get("processor_ids"), list) else []
                    processor_id = mutation_result.get("processor_id") or (processor_ids[0] if processor_ids else None)
                    if target_ai_id is None:
                        raise AIManagerRuntimeError(
                            "Applied receipt does not identify the target AI required for verification.",
                            code="ai_manager_workflow_receipt_invalid",
                        )
                    async def persist_smoke_identity(
                        _case_index: int,
                        _identity: Mapping[str, Any],
                        identities: list[Mapping[str, Any]],
                    ) -> None:
                        nonlocal workflow
                        workflow = await store.update_workflow(
                            user_id=user_id,
                            idempotency_key=idempotency_key,
                            request_digest=request_digest,
                            patch={"smoke_identities": [dict(item) for item in identities]},
                        )

                    verification_result, verification_warnings = await run_ai_manager_verification(
                        db=db,
                        user_id=user_id,
                        current_ai_id=current_ai_id,
                        target_ai_id=target_ai_id,
                        processor_id=processor_id,
                        verification=verification,
                        smoke_identities=[
                            dict(item)
                            for item in (workflow.get("smoke_identities") or [])
                            if isinstance(item, Mapping)
                        ],
                        on_smoke_identity=persist_smoke_identity,
                    )
                    warnings.extend(verification_warnings)
                    verification_passed = verification_result.get("status") == "passed"
                    failure = None
                    if not verification_passed:
                        failure = {
                            "stage": "verify",
                            "code": "ai_manager_verification_failed",
                            "message": "The AI mutation committed, but one or more verification checks failed.",
                            "retryable": True,
                            "restart_required": False,
                        }
                    workflow = await store.update_workflow(
                        user_id=user_id,
                        idempotency_key=idempotency_key,
                        request_digest=request_digest,
                        patch={
                            "stage": "verified" if verification_passed else "verification_failed",
                            "mutation_state": "applied",
                            "verification_state": "passed" if verification_passed else "failed",
                            "verification_result": verification_result,
                            "failure": failure,
                            "warnings": list(dict.fromkeys(warnings))[:20],
                        },
                    )
        except Exception as exc:
            known = _known_error(exc)
            current = workflow
            mutation_state = str(current.get("mutation_state") or "not_applied")
            stage = "verify" if mutation_state == "applied" else (
                "apply" if isinstance(current.get("plan"), Mapping) else "plan"
            )
            try:
                workflow = await store.update_workflow(
                    user_id=user_id,
                    idempotency_key=idempotency_key,
                    request_digest=request_digest,
                    patch={
                        "stage": "verification_failed" if mutation_state == "applied" else "failed",
                        "mutation_state": mutation_state,
                        "verification_state": "failed" if mutation_state == "applied" else "not_started",
                        "failure": {
                            "stage": stage,
                            "code": known.code,
                            "message": str(known),
                            "retryable": bool(known.retryable or mutation_state == "applied"),
                            "restart_required": known.code in {
                                "ai_manager_contract_unavailable",
                                "ai_manager_action_unsupported",
                            },
                        },
                        "warnings": list(dict.fromkeys(warnings))[:20],
                    },
                )
            except Exception:
                logger.warning("Failed to persist AI Manager workflow failure receipt", exc_info=True)
            return success_response(
                "provision",
                {"workflow": adapt_workflow_receipt(workflow, replayed=replayed)},
                warnings=list(dict.fromkeys(warnings)),
            )

        return success_response(
            "provision",
            {"workflow": adapt_workflow_receipt(workflow, replayed=replayed)},
            warnings=list(dict.fromkeys(warnings)),
        )

    @staticmethod
    async def _test_applied_siwc(
        *, db: Any, user_id: Any, current_ai_id: Any, args: Mapping[str, Any], config: Any,
        runtime_context: dict[str, Any],
    ) -> dict[str, Any]:
        if (db is None or not _has_plan_guards(args) or args.get("target_scope") == "user_owned"
                or {"target_ai_id", "processor_id"} & args.keys()):
            raise AIManagerRuntimeError("SIWC smoke requires the applied plan guards and no target identifiers.",
                                        code="ai_manager_siwc_connection_invalid")
        _require_siwc_approval(args, runtime_context)
        receipt = await AIManagerPlanStore(db).read_applied_receipt(
            user_id=user_id, plan_id=args["plan_id"], version=args["plan_version"], digest=args["plan_digest"],
        )
        service = AIManagerOperationService(db=db, user_id=user_id, current_ai_id=current_ai_id, config=config)
        target = await service.resolve_siwc_smoke_target(receipt)
        # End the read-only transaction before the Layer 2 runner opens a new session.
        await db.rollback()
        direct_context = get_direct_approval_context(runtime_context)
        if direct_context is not None:
            direct_context.dispatch_started = True
        return await AiManagerHandler._test(user_id=user_id, current_ai_id=target, args=args)

    @staticmethod
    async def _test(
        *,
        user_id: Any,
        current_ai_id: Any,
        args: Mapping[str, Any],
    ) -> dict[str, Any]:
        if args.get("processor_id") is not None:
            raise AIManagerRuntimeError(
                "Processor-specific smoke execution is not supported by the Layer 2 execution owner.",
                code="ai_manager_smoke_processor_selection_unsupported",
            )
        # Plan guards are all-or-nothing: a partial set is a caller mistake and
        # must not silently degrade into an unguarded smoke run.
        supplied_guards = sorted(_PLAN_GUARDS & set(args))
        if supplied_guards and not _has_plan_guards(args):
            raise AIManagerRuntimeError(
                "A plan-guarded smoke requires plan_id, plan_version and plan_digest together; got "
                + ", ".join(supplied_guards)
                + ".",
                code="ai_manager_plan_identity_invalid",
            )

        target_scope = str(args.get("target_scope") or "self").strip().lower()
        if target_scope == "self" and args.get("target_ai_id") is not None:
            raise AIManagerRuntimeError(
                "The target AI is unavailable to the requesting owner.",
                code="ai_manager_target_unavailable",
            )
        target_ai_id = current_ai_id if target_scope == "self" else coerce_uuid(args.get("target_ai_id"))
        if target_ai_id is None:
            raise AIManagerRuntimeError(
                "The target AI is unavailable to the requesting owner.",
                code="ai_manager_target_unavailable",
            )

        request = AIManagerSmokeRequest(
            owner_user_id=user_id,
            target_ai_instance_id=target_ai_id,
            user_message=str(args.get("input") or ""),
            observation_timeout_seconds=float(args.get("timeout_seconds") or 30.0),
        )
        receipt = await run_ai_manager_smoke_execution(request)
        test_result, warnings = adapt_smoke_execution_receipt(
            receipt,
            max_output_chars=args.get("max_output_chars"),
        )
        return success_response("test", {"test": test_result}, warnings=warnings)

    @staticmethod
    async def _catalog(
        *,
        db: Any,
        user_id: Any,
        current_ai_id: Any,
        args: Mapping[str, Any],
        runtime_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        projection = await build_ai_manager_catalog(
            db=db,
            user_id=user_id,
            current_ai_id=current_ai_id,
            kinds=args.get("kinds"),
            max_items=500,
            request_metadata=_skill_request_metadata(runtime_context),
        )
        page = paginate_catalog_projection(
            projection,
            kinds=args.get("kinds"),
            query=args.get("query"),
            limit=args.get("limit"),
            cursor=args.get("cursor"),
        )
        return success_response("catalog", page.as_public_data())

    @staticmethod
    async def _inspect(*, db: Any, user_id: Any, current_ai_id: Any, args: Mapping[str, Any]) -> dict[str, Any]:
        projection = await inspect_owned_ai(
            db=db,
            user_id=user_id,
            current_ai_id=current_ai_id,
            target_ai_id=args.get("target_ai_id"),
            target_scope=str(args.get("target_scope") or "self"),
            include_processors=True,
        )
        inspection = adapt_inspection_projection(
            projection,
            view=args.get("view"),
            processor_id=args.get("processor_id"),
        )
        return success_response("inspect", {"inspection": inspection})

    @staticmethod
    async def _plan(
        *,
        db: Any,
        user_id: Any,
        current_ai_id: Any,
        args: Mapping[str, Any],
        config: Any,
        runtime_context: dict[str, Any],
    ) -> dict[str, Any]:
        operation_service = AIManagerOperationService(
            db=db,
            user_id=user_id,
            current_ai_id=current_ai_id,
            config=config,
            request_metadata=_skill_request_metadata(runtime_context),
        )
        operation = await operation_service.prepare_plan_operation(args)
        feature_error = validate_canonical_ai_manager_operation_policy(
            gate_action="plan",
            operation=operation,
            context=runtime_context,
            config=config,
            tool_name="ai_manager",
            approval_args=dict(args),
        )
        if feature_error is not None:
            raise _policy_error(feature_error)
        plan = await AIManagerPlanStore(db).plan(
            user_id=user_id,
            operation=operation,
            load_state=operation_service.load_state,
            check_readiness=operation_service.check_readiness,
        )
        return success_response("plan", {"plan": adapt_plan_summary(plan)})

    @staticmethod
    async def _apply(
        *,
        db: Any,
        user_id: Any,
        current_ai_id: Any,
        args: Mapping[str, Any],
        config: Any,
        runtime_context: dict[str, Any],
    ) -> dict[str, Any]:
        operation_service = AIManagerOperationService(
            db=db,
            user_id=user_id,
            current_ai_id=current_ai_id,
            config=config,
            request_metadata=_skill_request_metadata(runtime_context),
        )

        direct_context = get_direct_approval_context(runtime_context)

        def validate_operation(operation: dict[str, Any]) -> None:
            processor = (operation.get("spec") or {}).get("processor")
            siwc = is_siwc_processor_spec(processor)
            custom = (isinstance(processor, dict) and processor.get("provider") == "custom"
                      and isinstance(processor.get("custom_connection"), dict))
            if not (siwc or custom) and direct_context is not None:
                raise AIManagerRuntimeError("Direct approval apply is limited to SIWC or custom creation plans.",
                                            code="ai_manager_siwc_connection_invalid")
            feature_error = validate_canonical_ai_manager_operation_policy(
                gate_action="apply",
                operation=operation,
                context=runtime_context,
                config=config,
                tool_name="ai_manager",
                approval_args=dict(args),
            )
            if feature_error is not None:
                raise _policy_error(feature_error)
            if siwc:
                _require_siwc_approval(args, runtime_context)

        def mark_dispatch_started() -> None:
            assert direct_context is not None
            direct_context.dispatch_started = True

        async def mutate(operation: dict[str, Any]) -> dict[str, Any]:
            if direct_context is None:
                return await operation_service.mutate(operation)
            return await operation_service.mutate(operation, on_mutation_start=mark_dispatch_started)

        result = await AIManagerPlanStore(db).apply(
            user_id=user_id,
            plan_id=args["plan_id"],
            version=args["plan_version"],
            digest=args["plan_digest"],
            load_state=operation_service.load_state,
            check_readiness=operation_service.check_readiness,
            mutate=mutate,
            validate_operation=validate_operation,
            post_commit=lambda receipt: deliver_ai_manager_post_commit(
                db=db,
                user_id=user_id,
                receipt=receipt,
            ),
            compensate_rollback=operation_service.compensate_uncommitted_side_effects,
            mark_committed=operation_service.mark_mutation_committed,
        )
        receipt = adapt_apply_receipt(receipt=result.receipt, replayed=result.replayed)
        return success_response(
            "apply",
            {"receipt": receipt},
            warnings=list(result.warnings),
        )


__all__ = ["AiManagerHandler"]
