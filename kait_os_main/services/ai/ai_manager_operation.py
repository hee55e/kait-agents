"""Canonical public-operation adapter for the native AI Manager.

This module does not own provider, filter, tool, Skill, AI, or processor storage.
It converts the public ref vocabulary to existing owner identifiers, builds the
operation-specific authority fingerprint subset, reports readiness, and stages
accepted mutations through the dedicated transaction-neutral services.
"""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any, Callable, Mapping
from uuid import UUID

from kait_os_main.contracts.intelligence_taxonomy import (
    UNCATEGORIZED_CATEGORY,
    normalize_category_path,
)
from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.llm_direct.providers.manifest_resolution import (
    resolve_provider_manifest_for_auth_mode,
)
from kait_os_main.core.llm_direct.utils.execution.reasoning import ReasoningMapper
from kait_os_main.core.skills.contracts import normalize_skill_name
from kait_os_main.crud.ai import crud_cognitive_architecture, crud_context_filter
from kait_os_main.modules.image_manager.services.storage import StorageService
from kait_os_main.schemas.jsonb_validation import validate_processor_config
from kait_os_main.services.ai.ai_manager_assembly import AIManagerAssemblyService
from kait_os_main.services.ai.ai_manager_defaults import (
    AI_MANAGER_DEFAULT_ALLOWED_TOOLS,
    AI_MANAGER_DEFAULT_LLM_CONFIG,
)
from kait_os_main.services.ai.ai_manager_lifecycle import lifecycle_change
from kait_os_main.services.ai.ai_manager_plan_store import canonical_digest
from kait_os_main.services.ai.ai_manager_processor import AIManagerProcessorMutationService
from kait_os_main.services.ai.ai_manager_profile import (
    AIManagerProfileMaterializationTracker,
    build_profile_update_fields,
    materialize_profile_image_url,
    normalize_profile_image_url_input,
    profile_image_asset_id,
    stage_profile_update,
)
from kait_os_main.services.ai.ai_manager_projection import graph_processor_ids, resolve_owned_ai
from kait_os_main.services.ai.ai_manager_skill_catalog import resolved_ai_manager_skill_catalog
from kait_os_main.services.ai.ai_manager_tokens import (
    TOKEN_FIELDS,
    normalize_token_setting,
    token_settings_projection,
)
from kait_os_main.services.ai.perception_pipeline_support import resolve_perception_pipeline_refs
from kait_os_main.services.ai.processor_update_support import normalize_llm_config
from kait_os_main.services.llm.managed_custom_connection import (
    MANAGED_CONNECTION_KEY,
    ManagedCustomConnectionError,
    check_custom_connection,
    normalize_custom_connection,
    normalize_custom_model,
)
from kait_os_main.services.oauth.flows.openai_siwc import get_siwc_service
from kait_os_main.services.oauth.flows.openai_siwc_protocol import SIWCError
from kait_os_main.services.oauth.runtime.preview import preview_oauth_account_binding
from kait_os_main.services.system.provider_credentials_projection import (
    build_provider_availability_index,
)
from kait_os_main.services.system.provider_manifest_catalog import (
    list_providers_by_type,
    load_provider_manifest,
)
from kait_os_main.services.tools.allowed_tools_reconciler import (
    split_valid_invalid_allowed_tools,
)
from kait_os_main.utils.dict_helpers import safe_deep_merge

SIWC_PROVIDER = "openai-siwc"
_DIRECT_CONNECTION_FIELDS = {"provider", "model", "custom_connection", "siwc_account_id"}
_SIWC_CONFLICT_FIELDS = {
    "provider_ref", "model_ref", "auth_mode", "auth_ref", "custom_connection",
    "reasoning_profile", "reasoning_effort", "native_tool_names",
}

_UNSUPPORTED_REFS = ("auth_ref", "context_profile_ref", "overflow_profile_ref", "perception_pipeline_ref")
# Fields named in the processor contract only so the rejection is actionable.
# They are never accepted, so diagnostics must not advertise them as supported.
SUPPORTED_PROCESSOR_FIELDS = frozenset()  # assigned below once _PROCESSOR_FIELDS exists
_PROFILE_FIELDS = {"name", "description", "purpose", "category", "profile_image_url", "patches"}
_PROCESSOR_FIELDS = {
    "name",
    "description",
    "processor_type",
    "category",
    "provider_ref",
    "model_ref",
    "provider",
    "model",
    "custom_connection",
    "siwc_account_id",
    "auth_mode",
    "auth_ref",
    "reasoning_profile",
    "reasoning_effort",
    "native_tool_names",
    "context_profile_ref",
    "overflow_profile_ref",
    "filter_refs",
    "tool_names",
    "skill_names",
    "perception_pipeline_ref",
    *TOKEN_FIELDS,
}

SUPPORTED_PROCESSOR_FIELDS = frozenset(_PROCESSOR_FIELDS) - frozenset(_UNSUPPORTED_REFS)


class AIManagerOperationError(ValueError):
    """Public operation cannot be mapped to current owner contracts."""

    def __init__(self, message: str, *, code: str = "ai_manager_operation_invalid", retryable: bool = False):
        self.code = code
        self.retryable = retryable
        super().__init__(message)


def is_siwc_processor_spec(value: Any) -> bool:
    return isinstance(value, Mapping) and (value.get("provider") == SIWC_PROVIDER or "siwc_account_id" in value)


def _siwc_selection(spec: Mapping[str, Any]) -> tuple[UUID, str]:
    model = spec.get("model")
    account = coerce_uuid(spec.get("siwc_account_id"))
    if (spec.get("provider") != SIWC_PROVIDER or account is None
            or not isinstance(model, str) or not 0 < len(model) <= 200 or not model.strip()
            or _SIWC_CONFLICT_FIELDS & spec.keys()
            or ("tool_names" in spec and spec["tool_names"] != [])):
        raise AIManagerOperationError(
            "SIWC requires provider=openai-siwc, an exact account catalog model and siwc_account_id; "
            "catalog refs, alternate auth, reasoning and tools are not supported.",
            code="ai_manager_siwc_connection_invalid",
        )
    return account, model


async def _check_siwc_selection(owner: UUID, account: UUID, model: str) -> None:
    # SIWC owns credential lookup, entitlement, session freshness and catalog filtering.
    try:
        models = await get_siwc_service().models(owner, account)
        if not any(item["slug"] == model for item in models):
            raise SIWCError("model_not_in_account_catalog")
    except SIWCError as exc:
        raise AIManagerOperationError(
            f"The selected SIWC account/model is not ready ({exc.code}).",
            code="ai_manager_siwc_connection_unavailable",
        ) from None


def _uuid(value: Any, *, field: str, code: str = "ai_manager_target_unavailable") -> UUID:
    parsed = coerce_uuid(value)
    if parsed is None:
        raise AIManagerOperationError(f"{field} must be a valid UUID.", code=code)
    return parsed


def _text(value: Any, *, required: bool = False, field: str = "value") -> str | None:
    if value is None:
        if required:
            raise AIManagerOperationError(f"{field} is required.")
        return None
    normalized = str(value).strip()
    if required and not normalized:
        raise AIManagerOperationError(f"{field} is required.")
    return normalized or None


def _policy_snapshot(config: Any) -> dict[str, Any]:
    if config is None:
        return {}
    if is_dataclass(config):
        raw = asdict(config)
    elif isinstance(config, Mapping):
        raw = dict(config)
    else:
        raw = {
            "enabled": getattr(config, "enabled", None),
            "dangerous_actions": getattr(config, "dangerous_actions", None),
            "profile": getattr(config, "profile", None),
            "creation": getattr(config, "creation", None),
        }
    return raw


def _normalize_profile_image(value: Any) -> tuple[bool, str | None]:
    valid, normalized, should_apply = normalize_profile_image_url_input(value)
    if not valid:
        raise AIManagerOperationError(
            "profile_image_url must be a URL string, null, or image_url object.",
            code="invalid_profile_image_url",
        )
    return should_apply, normalized


def _visible_provider_id(provider_ref: Any) -> str:
    requested = _text(provider_ref, required=True, field="processor.provider_ref")
    visible = {
        str(item.get("provider") or item.get("name") or "").strip(): item
        for item in list_providers_by_type("llm")
    }
    if requested not in visible:
        raise AIManagerOperationError(
            "The selected provider is not in the visible LLM catalog.",
            code="ai_manager_provider_unavailable",
        )
    return requested


def _user_defined_capability_model_info(
    manifest: Mapping[str, Any],
    model_info: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Resolve capability metadata for a model outside a user-defined provider catalog.

    A user-defined endpoint provider accepts any OpenAI-compatible model id, so its
    manifest's ``custom`` entry is the capability contract for models it does not
    enumerate. Reading only the enumerated catalog made an already-running owner
    configuration impossible to validate: effort and native-tool options were
    looked up in an empty entry and every value was rejected.
    """

    if model_info:
        return dict(model_info)
    if str(manifest.get("api_endpoint") or "").strip().lower() != "user_defined":
        return {}
    for item in manifest.get("supported_models") or []:
        if isinstance(item, Mapping) and str(item.get("id") or "").strip() == "custom":
            return dict(item)
    return {}


def _manifest_model(
    provider: str,
    model_ref: Any,
    *,
    auth_mode: Any = None,
) -> tuple[dict[str, Any], dict[str, Any], str, str | None]:
    model = _text(model_ref, required=True, field="processor.model_ref")
    manifest = load_provider_manifest(provider, "llm") or {}
    selected_auth = _text(auth_mode) or _manifest_default_auth(manifest)
    resolved_manifest = resolve_provider_manifest_for_auth_mode(
        manifest,
        auth_mode=selected_auth,
        load_manifest=lambda provider_name: load_provider_manifest(provider_name, "llm"),
    ).manifest
    supported = {
        str(item.get("id") or "").strip(): item
        for item in (resolved_manifest.get("supported_models") or [])
        if isinstance(item, Mapping) and str(item.get("id") or "").strip()
    }
    if model not in supported:
        # A user-defined endpoint provider accepts any OpenAI-compatible model id;
        # only a closed catalog may reject an unlisted model.
        if str(resolved_manifest.get("api_endpoint") or "").strip().lower() != "user_defined":
            raise AIManagerOperationError(
                "The selected model is not compatible with the selected authentication method.",
                code="ai_manager_model_unavailable",
            )
    return manifest, resolved_manifest, model, selected_auth


def _manifest_default_auth(manifest: Mapping[str, Any]) -> str | None:
    methods = [item for item in (manifest.get("auth_methods") or []) if isinstance(item, Mapping)]
    if not methods:
        return None
    auth_default = _text(manifest.get("auth_default"))
    method_ids = {str(item.get("id") or item.get("kind") or "").strip() for item in methods}
    if not auth_default or auth_default not in method_ids:
        raise AIManagerOperationError(
            "The provider manifest does not define a valid default authentication method.",
            code="ai_manager_auth_unavailable",
        )
    return auth_default


def _manifest_auth_mode(manifest: Mapping[str, Any], value: Any) -> str | None:
    requested = _text(value)
    if requested is None:
        return _manifest_default_auth(manifest)
    methods = [item for item in (manifest.get("auth_methods") or []) if isinstance(item, Mapping)]
    method_ids = {str(item.get("id") or item.get("kind") or "").strip() for item in methods}
    if requested not in method_ids:
        raise AIManagerOperationError(
            "The selected authentication method is not declared by the provider manifest.",
            code="ai_manager_auth_unavailable",
        )
    return requested


def _entry_applies_to_model(entry: Mapping[str, Any], model: str, model_info: Mapping[str, Any]) -> bool:
    applies_to_models = {
        str(item).strip() for item in (entry.get("applies_to_models") or []) if str(item).strip()
    }
    if applies_to_models and model not in applies_to_models:
        return False
    capabilities = {str(item).strip() for item in (model_info.get("supports") or []) if str(item).strip()}
    required_capabilities = {
        str(item).strip() for item in (entry.get("applies_to_capabilities") or []) if str(item).strip()
    }
    return not required_capabilities or required_capabilities.issubset(capabilities)


def _manifest_reasoning_effort(
    manifest: Mapping[str, Any],
    *,
    model: str,
    model_info: Mapping[str, Any],
    value: Any,
) -> str:
    requested = _text(value, required=True, field="processor.reasoning_effort")
    for raw_option in manifest.get("config_options") or []:
        if not isinstance(raw_option, Mapping) or str(raw_option.get("key") or "").strip() != "reasoning":
            continue
        if not _entry_applies_to_model(raw_option, model, model_info):
            continue
        nested = {
            str(item.get("key") or "").strip(): item
            for item in (raw_option.get("nested_options") or [])
            if isinstance(item, Mapping)
        }
        effort_option = nested.get("effort")
        if not isinstance(effort_option, Mapping):
            continue
        allowed = {
            str(item.get("value") if isinstance(item, Mapping) else item).strip()
            for item in (effort_option.get("options") or [])
            if str(item.get("value") if isinstance(item, Mapping) else item).strip()
        }
        if requested in allowed:
            return requested
        break
    raise AIManagerOperationError(
        "The selected reasoning effort is not supported for this provider model.",
        code="ai_manager_reasoning_effort_invalid",
    )


def _native_tool_activation_key(tool: Mapping[str, Any]) -> str | None:
    key = _text(tool.get("activation_config_key"))
    if key is None or not key.startswith("use_") or not key.replace("_", "").isalnum():
        return None
    return key


def _manifest_native_activation_map(
    manifest: Mapping[str, Any],
    *,
    model: str,
    model_info: Mapping[str, Any],
) -> dict[str, str]:
    activation: dict[str, str] = {}
    for tool in manifest.get("native_tools") or []:
        if not isinstance(tool, Mapping) or not _entry_applies_to_model(tool, model, model_info):
            continue
        name = str(tool.get("type") or tool.get("name") or "").strip()
        key = _native_tool_activation_key(tool)
        if name and key:
            activation[name] = key
    return activation


def _manifest_native_tool_names(
    manifest: Mapping[str, Any],
    *,
    model: str,
    model_info: Mapping[str, Any],
    value: Any,
) -> list[str]:
    if not isinstance(value, list):
        raise AIManagerOperationError("native_tool_names must be a list.")
    requested: list[str] = []
    for item in value:
        name = _text(item, required=True, field="processor.native_tool_names")
        if name in requested:
            raise AIManagerOperationError(
                "native_tool_names contains duplicate tools.",
                code="ai_manager_native_tool_duplicate",
            )
        requested.append(name)
    available = {
        str(item.get("type") or item.get("name") or "").strip(): item
        for item in (manifest.get("native_tools") or [])
        if isinstance(item, Mapping) and str(item.get("type") or item.get("name") or "").strip()
    }
    for name in requested:
        tool = available.get(name)
        if tool is None or not _entry_applies_to_model(tool, model, model_info):
            raise AIManagerOperationError(
                f"The selected provider-native tool is not supported for this model: {name}",
                code="ai_manager_native_tool_unavailable",
            )
        required_params = [str(item).strip() for item in (tool.get("required_params") or []) if str(item).strip()]
        if required_params:
            raise AIManagerOperationError(
                f"The selected provider-native tool requires parameters not exposed by AI Manager: {name}",
                code="ai_manager_native_tool_parameters_required",
            )
        if _native_tool_activation_key(tool) is None:
            raise AIManagerOperationError(
                f"The selected provider-native tool has no safe activation mapping: {name}",
                code="ai_manager_native_tool_activation_unavailable",
            )
    return requested


def _canonical_reasoning(value: Any) -> str:
    normalized = ReasoningMapper._normalize_profile(value)
    if normalized is None:
        raise AIManagerOperationError(
            "The selected reasoning profile is not supported by the runtime owner.",
            code="ai_manager_reasoning_profile_invalid",
        )
    return normalized


def _current_config(processor: Any | None) -> dict[str, Any]:
    if processor is None:
        return {}
    config = getattr(processor, "config", None)
    return normalize_llm_config(dict(config)) if isinstance(config, dict) else {}


def _selected_skill_state(skill: Any) -> dict[str, Any]:
    metadata = getattr(skill, "metadata", None)
    metadata = metadata if isinstance(metadata, Mapping) else {}
    artifact_identity = metadata.get("artifact_identity")
    return {
        "skill_id": str(getattr(skill, "skill_id", None) or metadata.get("skill_id") or ""),
        "name": str(getattr(skill, "name", "")),
        "version": getattr(skill, "version", None),
        "active": bool(getattr(skill, "is_active", True)),
        "owner_user_id": str(getattr(skill, "user_id", None) or metadata.get("user_id") or ""),
        "source": str(getattr(skill, "source_kind", "user")),
        **({"artifact_identity": artifact_identity} if isinstance(artifact_identity, Mapping) else {}),
    }


def _oauth_auth_mode(manifest: Mapping[str, Any], auth_mode: str) -> bool:
    normalized = str(auth_mode or "").strip()
    for method in manifest.get("auth_methods") or []:
        if not isinstance(method, Mapping):
            continue
        method_id = str(method.get("id") or method.get("kind") or "").strip()
        if method_id == normalized:
            return str(method.get("kind") or method_id).strip().lower() in {"oauth", "device_code"}
    return normalized.lower() in {"oauth", "device_code"}


def _oauth_binding_changes(binding: Mapping[str, Any]) -> dict[str, Any]:
    changes: dict[str, Any] = {
        "oauth_profile_id": None,
        "oauth_account_policy": None,
    }
    changes.update(dict(binding))
    return changes


class AIManagerOperationService:
    """Prepare, fingerprint, validate, and stage one canonical manager operation."""

    def __init__(
        self,
        *,
        db: Any,
        user_id: UUID | str,
        current_ai_id: UUID | str | None,
        config: Any,
        storage: StorageService | None = None,
        request_metadata: Mapping[str, Any] | None = None,
    ):
        self.db = db
        self.user_id = _uuid(user_id, field="user_id", code="missing_user_id")
        self.current_ai_id = coerce_uuid(current_ai_id)
        self.config = config
        self.storage = storage or StorageService()
        self.request_metadata = dict(request_metadata) if isinstance(request_metadata, Mapping) else None
        self._resolved: dict[str, dict[str, Any]] = {}
        self._profile_materialization_tracker = AIManagerProfileMaterializationTracker()

    async def compensate_uncommitted_side_effects(self) -> list[str]:
        """Remove filesystem artifacts staged by a mutation that did not commit."""

        return await self._profile_materialization_tracker.compensate()

    def mark_mutation_committed(self) -> None:
        """Release compensation ownership after the surrounding DB commit succeeds."""

        self._profile_materialization_tracker.clear()

    async def prepare_plan_operation(self, args: Mapping[str, Any]) -> dict[str, Any]:
        operation_name = str(args.get("operation") or "").strip().lower()
        if operation_name not in {"create", "update"}:
            raise AIManagerOperationError("operation must be create or update.")
        target_scope = str(args.get("target_scope") or "self").strip().lower()
        if target_scope not in {"self", "user_owned"}:
            raise AIManagerOperationError("target_scope must be self or user_owned.")
        if target_scope == "self" and args.get("target_ai_id") is not None:
            raise AIManagerOperationError(
                "self uses the trusted runtime AI identity and rejects target_ai_id.",
                code="ai_manager_target_unavailable",
            )

        spec_value = args.get("spec")
        if not isinstance(spec_value, Mapping):
            raise AIManagerOperationError("spec must be an object.")
        unexpected_spec = sorted(set(spec_value) - {"profile", "processor", "graph_mode"})
        if unexpected_spec:
            raise AIManagerOperationError("Unexpected spec fields: " + ", ".join(unexpected_spec))

        processor_input = spec_value.get("processor")
        if (isinstance(processor_input, Mapping)
                and _DIRECT_CONNECTION_FIELDS & processor_input.keys()
                and (operation_name != "create" or str(args.get("action") or "").lower() == "provision")):
            if is_siwc_processor_spec(processor_input):
                raise AIManagerOperationError(
                    "SIWC connections require create through separate plan and apply actions.",
                    code="ai_manager_siwc_connection_invalid",
                )
            raise AIManagerOperationError(
                "Custom connections require create through separate plan and apply actions.",
                code="ai_manager_custom_connection_invalid",
            )

        operation: dict[str, Any] = {
            "action": "create_ai" if operation_name == "create" else "update_ai",
            "operation": operation_name,
            "target_scope": target_scope,
            "spec": {},
        }
        target_ai = None
        target_ai_id: UUID | None = None
        if operation_name == "create":
            # Only one graph mode exists, so an omitted value is unambiguous.
            # Demanding the caller restate the sole legal value is pure friction.
            graph_mode = str(spec_value.get("graph_mode") or "simple").strip().lower()
            if graph_mode != "simple":
                raise AIManagerOperationError(
                    "create supports only graph_mode=simple.",
                    code="ai_manager_graph_mode_unsupported",
                )
            if args.get("processor_id") is not None or args.get("target_ai_id") is not None:
                raise AIManagerOperationError(
                    "create rejects existing target and processor identifiers.",
                    code="ai_manager_target_unavailable",
                )
            profile = await self._prepare_create_profile(spec_value.get("profile"))
            processor = await self._prepare_processor_spec(
                spec_value.get("processor"),
                existing_processor=None,
                create=True,
            )
            operation["spec"] = {"profile": profile, "processor": processor, "graph_mode": "simple"}
        else:
            if target_scope == "self":
                target_ai_id = self.current_ai_id
            else:
                target_ai_id = coerce_uuid(args.get("target_ai_id"))
            if target_ai_id is None:
                raise AIManagerOperationError(
                    "AI instance was not found or is not authorized.",
                    code="ai_manager_target_unavailable",
                )
            # target_ai_id stays on the operation record for apply re-verification,
            # but self scope must reach the resolver as the trusted runtime identity
            # alone: resolve_owned_ai refuses self + explicit ID because that pair is
            # exactly how an untrusted caller would assert someone else's identity.
            target_ai, error = await resolve_owned_ai(
                db=self.db,
                user_id=self.user_id,
                current_ai_id=self.current_ai_id,
                target_ai_id=None if target_scope == "self" else target_ai_id,
                target_scope=target_scope,
            )
            if error is not None or target_ai is None:
                raise AIManagerOperationError(
                    "AI instance was not found or is not authorized.",
                    code="ai_manager_target_unavailable",
                )
            operation["target_ai_id"] = str(target_ai_id)

            profile_value = spec_value.get("profile")
            processor_value = spec_value.get("processor")
            if profile_value is not None:
                if not isinstance(profile_value, Mapping):
                    raise AIManagerOperationError("spec.profile must be an object.")
                profile_fields = await build_profile_update_fields(
                    ai_instance=target_ai,
                    changes=profile_value,
                    storage=self.storage,
                    materialize_images=False,
                )
                if profile_fields:
                    operation["spec"]["profile"] = profile_fields

            if processor_value is not None:
                processor_id = coerce_uuid(args.get("processor_id"))
                if processor_id is None:
                    # A simple single-processor graph has exactly one possible
                    # target, so infer it instead of forcing a lookup round-trip.
                    candidates = list(graph_processor_ids(target_ai))
                    if len(candidates) == 1:
                        processor_id = candidates[0]
                if processor_id is None:
                    raise AIManagerOperationError(
                        "processor_id is required when the target AI has more than one processor.",
                        code="ai_manager_processor_selection_required",
                    )
                existing_processor = await self._resolve_owned_graph_processor(target_ai, processor_id)
                operation["processor_id"] = str(processor_id)
                operation["spec"]["processor"] = await self._prepare_processor_spec(
                    processor_value,
                    existing_processor=existing_processor,
                    create=False,
                )

            if not operation["spec"]:
                raise AIManagerOperationError(
                    "update requires at least one effective profile or processor change.",
                    code="ai_manager_update_noop",
                )

        return operation

    async def _prepare_create_profile(self, value: Any) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            raise AIManagerOperationError("create requires spec.profile.")
        unexpected = sorted(set(value) - _PROFILE_FIELDS)
        if unexpected:
            raise AIManagerOperationError("Unexpected profile fields: " + ", ".join(unexpected))
        if value.get("patches") is not None:
            raise AIManagerOperationError("create does not accept profile patches.")
        name = _text(value.get("name"), required=True, field="profile.name")
        profile: dict[str, Any] = {
            "name": name,
            "category": normalize_category_path(value.get("category", UNCATEGORIZED_CATEGORY)),
        }
        for field in ("description", "purpose"):
            if field in value:
                profile[field] = _text(value.get(field))
        if "profile_image_url" in value:
            should_apply, image = _normalize_profile_image(value.get("profile_image_url"))
            if should_apply:
                profile["profile_image_url"] = image
        return profile

    async def _prepare_processor_spec(
        self,
        value: Any,
        *,
        existing_processor: Any | None,
        create: bool,
    ) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            raise AIManagerOperationError("spec.processor must be an object.")
        unexpected = sorted(set(value) - _PROCESSOR_FIELDS)
        if unexpected:
            raise AIManagerOperationError("Unexpected processor fields: " + ", ".join(unexpected))
        for field in _UNSUPPORTED_REFS:
            if field in value:
                raise AIManagerOperationError(
                    f"{field} is not supported because no stable owner resolver exists.",
                    code="ai_manager_ref_unsupported",
                )

        current = _current_config(existing_processor)
        prepared: dict[str, Any] = {}
        if create:
            prepared["name"] = _text(value.get("name"), required=True, field="processor.name")
            processor_type = str(value.get("processor_type") or "").strip().lower()
            if processor_type != "llm":
                raise AIManagerOperationError("create processor_type must be llm.")
            prepared["processor_type"] = "llm"
        else:
            if "name" in value:
                prepared["name"] = _text(value.get("name"), required=True, field="processor.name")
            if "processor_type" in value:
                processor_type = str(value.get("processor_type") or "").strip().lower()
                current_type = str(getattr(existing_processor, "processor_type", "") or "").strip().lower()
                if processor_type != current_type:
                    raise AIManagerOperationError(
                        "AI Manager v1 does not change processor_type.",
                        code="ai_manager_processor_type_change_denied",
                    )
                prepared["processor_type"] = current_type

        for field in TOKEN_FIELDS:
            if field not in value:
                continue
            if not create and str(getattr(existing_processor, "processor_type", "")).lower() != "llm":
                raise AIManagerOperationError(f"processor.{field} requires an LLM processor.")
            try:
                prepared[field] = normalize_token_setting(field, value[field])
            except ValueError as exc:
                raise AIManagerOperationError(str(exc)) from exc

        for field in ("description",):
            if field in value:
                prepared[field] = _text(value.get(field))
        if "category" in value:
            prepared["category"] = normalize_category_path(value.get("category"))
        elif create:
            prepared["category"] = UNCATEGORIZED_CATEGORY

        provider_requested = "provider_ref" in value
        model_requested = "model_ref" in value
        auth_requested = "auth_mode" in value
        selection_requested = any(field in value for field in ("reasoning_effort", "native_tool_names"))
        selected_manifest: dict[str, Any] = {}
        selected_model_info: dict[str, Any] = {}
        selected_model = ""
        siwc_requested = is_siwc_processor_spec(value)
        if siwc_requested:
            account, selected_model = _siwc_selection(value)
            prepared.update(provider=SIWC_PROVIDER, model=selected_model, siwc_account_id=str(account))
        elif _DIRECT_CONNECTION_FIELDS & value.keys():
            if (not create or value.get("provider") != "custom"
                    or {"provider_ref", "model_ref", "auth_mode"} & value.keys()):
                raise AIManagerOperationError(
                    "Custom connection requires provider=custom, explicit model and no catalog refs or auth_mode.",
                    code="ai_manager_custom_connection_invalid",
                )
            try:
                prepared.update(
                    provider="custom",
                    model=normalize_custom_model(value.get("model")),
                    custom_connection=normalize_custom_connection(value.get("custom_connection")),
                )
            except ManagedCustomConnectionError as exc:
                raise AIManagerOperationError(str(exc), code="ai_manager_custom_connection_invalid") from exc
            selected_model = prepared["model"]
            selected_manifest = load_provider_manifest("custom", "llm") or {}
            selected_model_info = _user_defined_capability_model_info(selected_manifest, None)
        elif MANAGED_CONNECTION_KEY in current and (provider_requested or model_requested or auth_requested):
            raise AIManagerOperationError(
                "The managed custom connection cannot be changed through catalog refs.",
                code="ai_manager_custom_connection_invalid",
            )
        elif create or provider_requested or model_requested or auth_requested or selection_requested:
            provider = _visible_provider_id(
                value.get("provider_ref") if provider_requested or create else current.get("provider")
            )
            model_input = value.get("model_ref") if model_requested or create else current.get("model")
            current_provider = str(current.get("provider") or "").strip()
            manifest = load_provider_manifest(provider, "llm") or {}
            selected_auth = value.get("auth_mode") if auth_requested else None
            if selected_auth is None and not create and provider == current_provider:
                selected_auth = current.get("auth_mode") or current.get("auth_method")
            selected_auth = _manifest_auth_mode(manifest, selected_auth)
            _manifest, selected_manifest, selected_model, auth_mode = _manifest_model(
                provider,
                model_input,
                auth_mode=selected_auth,
            )
            selected_model_info = _user_defined_capability_model_info(
                selected_manifest,
                next(
                    (
                        dict(item)
                        for item in (selected_manifest.get("supported_models") or [])
                        if isinstance(item, Mapping) and str(item.get("id") or "").strip() == selected_model
                    ),
                    {},
                ),
            )
            if create or provider_requested or model_requested or auth_requested:
                prepared["provider_ref"] = provider
                prepared["model_ref"] = selected_model
                if auth_mode is not None:
                    prepared["auth_mode"] = auth_mode

        if "reasoning_profile" in value:
            prepared["reasoning_profile"] = _canonical_reasoning(value.get("reasoning_profile"))
        if "reasoning_effort" in value:
            prepared["reasoning_effort"] = _manifest_reasoning_effort(
                selected_manifest,
                model=selected_model,
                model_info=selected_model_info,
                value=value.get("reasoning_effort"),
            )
        if "native_tool_names" in value:
            prepared["native_tool_names"] = _manifest_native_tool_names(
                selected_manifest,
                model=selected_model,
                model_info=selected_model_info,
                value=value.get("native_tool_names"),
            )

        if "filter_refs" in value:
            raw_filters = value.get("filter_refs")
            if not isinstance(raw_filters, list):
                raise AIManagerOperationError("filter_refs must be a list.")
            resolved = await resolve_perception_pipeline_refs(
                self.db,
                user_id=self.user_id,
                pipeline_input=raw_filters,
            )
            if len(set(resolved)) != len(resolved):
                raise AIManagerOperationError(
                    "filter_refs resolved to duplicate filter IDs.",
                    code="ai_manager_filter_refs_duplicate",
                )
            prepared["filter_refs"] = [str(item) for item in resolved]

        if not siwc_requested and ("tool_names" in value or create):
            from kait_os_main.services.connector_profiles.presets import EXPOSURE_KEY, default_contents

            snapshot_default = await default_contents(self.db, self.user_id) if create and "tool_names" not in value else None
            if snapshot_default is not None:
                # Freeze the selected safe snapshot in the prepared operation;
                # later edits to the user default do not change a pending plan.
                prepared["connector_preset_snapshot"] = snapshot_default["connector_configs"]
                if EXPOSURE_KEY in snapshot_default:
                    prepared["connector_preset_exposure"] = snapshot_default[EXPOSURE_KEY]
            raw_tools = (
                value.get("tool_names")
                if "tool_names" in value
                else (snapshot_default["allowed_tools"] if snapshot_default is not None else list(AI_MANAGER_DEFAULT_ALLOWED_TOOLS))
            )
            if not isinstance(raw_tools, list):
                raise AIManagerOperationError("tool_names must be a list.")
            valid, invalid = await split_valid_invalid_allowed_tools(
                raw_tools,
                db=self.db,
                user_id=self.user_id,
                include_native_tools=False,
            )
            if invalid:
                raise AIManagerOperationError(
                    "Unavailable or provider-native tools were requested: " + ", ".join(invalid),
                    code="ai_manager_tools_unavailable",
                )
            if len(valid) != len({str(item).strip() for item in raw_tools if str(item).strip()}):
                raise AIManagerOperationError(
                    "tool_names aliases converged to duplicate canonical tools.",
                    code="ai_manager_tool_alias_duplicate",
                )
            prepared["tool_names"] = valid

        if "skill_names" in value:
            raw_skills = value.get("skill_names")
            if not isinstance(raw_skills, list):
                raise AIManagerOperationError("skill_names must be a list.")
            snapshot = await resolved_ai_manager_skill_catalog(
                db=self.db,
                user_id=self.user_id,
                request_metadata=self.request_metadata,
                allowed_skill_names=raw_skills,
            )
            names: list[str] = []
            for raw_name in raw_skills:
                try:
                    requested_name = normalize_skill_name(str(raw_name))
                except ValueError as exc:
                    raise AIManagerOperationError(
                        "A requested Skill name is invalid.",
                        code="ai_manager_skills_unavailable",
                    ) from exc
                skill = snapshot.skills.get(requested_name)
                if skill is None:
                    raise AIManagerOperationError(
                        "A requested Skill is not available in the resolved authenticated Skill catalog.",
                        code="ai_manager_skills_unavailable",
                    )
                canonical_name = str(skill.name)
                if canonical_name in names:
                    raise AIManagerOperationError(
                        "skill_names resolved to duplicate canonical Skills.",
                        code="ai_manager_skill_refs_duplicate",
                    )
                names.append(canonical_name)
            prepared["skill_names"] = names

        if not prepared:
            raise AIManagerOperationError("processor update contains no supported fields.")
        return prepared

    async def resolve_siwc_smoke_target(self, receipt: Mapping[str, Any]) -> UUID:
        """Revalidate the current single-processor route against its applied SIWC receipt."""
        operation = receipt.get("operation") or {}
        spec = (operation.get("spec") or {}).get("processor")
        if operation.get("operation") != "create" or not is_siwc_processor_spec(spec):
            raise AIManagerOperationError("Smoke requires an applied SIWC creation plan.",
                                          code="ai_manager_siwc_connection_invalid")
        account, model = _siwc_selection(spec)
        result = receipt.get("result") or {}
        target = coerce_uuid(result.get("ai_instance_id"))
        processor_ids = result.get("processor_ids") or []
        processor_id = coerce_uuid(processor_ids[0]) if len(processor_ids) == 1 else None
        unavailable = AIManagerOperationError(
            "The applied SIWC smoke target is no longer available with its approved processor selection.",
            code="ai_manager_siwc_target_changed",
        )
        if target is None or processor_id is None:
            raise unavailable
        ai, _ = await resolve_owned_ai(db=self.db, user_id=self.user_id, current_ai_id=None,
                                       target_ai_id=target, target_scope="user_owned")
        graph = getattr(ai, "cognitive_pipeline", None)
        if not graph or graph != result.get("cognitive_pipeline"):
            raise unavailable
        processor = await self._resolve_owned_graph_processor(ai, processor_id)
        current = _current_config(processor)
        if (getattr(processor, "processor_type", None) != "llm" or current.get("provider") != SIWC_PROVIDER
                or current.get("model") != model or current.get("siwc_account_id") != str(account)
                or getattr(processor, "allowed_tools", None)):
            raise unavailable
        await _check_siwc_selection(self.user_id, account, model)
        return target

    async def _resolve_owned_graph_processor(self, ai_instance: Any, processor_id: UUID) -> Any:
        if processor_id not in graph_processor_ids(ai_instance):
            raise AIManagerOperationError(
                "The processor was not found or is not authorized.",
                code="ai_manager_processor_unavailable",
            )
        processors = await crud_cognitive_architecture.get_processor_units_batch(
            db=self.db,
            processor_ids=[processor_id],
            user_id=self.user_id,
        )
        processor = next((item for item in processors if coerce_uuid(item.processor_id) == processor_id), None)
        if processor is None:
            raise AIManagerOperationError(
                "The processor was not found or is not authorized.",
                code="ai_manager_processor_unavailable",
            )
        return processor

    async def load_state(self, operation: Mapping[str, Any]) -> dict[str, Any]:
        op = dict(operation)
        operation_name = str(op.get("operation") or "").strip().lower()
        spec = op.get("spec") if isinstance(op.get("spec"), Mapping) else {}
        self._resolved.pop(canonical_digest(op), None)
        issues: list[str] = []
        ai_instance = None
        processor = None

        if operation_name == "update":
            target_scope = str(op.get("target_scope") or "self").strip().lower()
            target_id = coerce_uuid(op.get("target_ai_id"))
            if target_scope == "self" and target_id != self.current_ai_id:
                # A self-scope plan may only name the trusted runtime identity;
                # anything else is a tampered operation, not a scope switch.
                target_id = None
            if target_id is not None:
                ai_instance, _error = await resolve_owned_ai(
                    db=self.db,
                    user_id=self.user_id,
                    current_ai_id=self.current_ai_id,
                    # Same delivery rule as plan: self resolves from the trusted
                    # runtime identity, never from an explicit ID.
                    target_ai_id=None if target_scope == "self" else target_id,
                    target_scope=target_scope,
                )
            if ai_instance is None:
                issues.append("AI instance was not found or is not authorized.")
            elif spec.get("processor") is not None:
                processor_id = coerce_uuid(op.get("processor_id"))
                if processor_id is None:
                    issues.append("processor_id is required for processor updates.")
                else:
                    try:
                        processor = await self._resolve_owned_graph_processor(ai_instance, processor_id)
                    except AIManagerOperationError:
                        issues.append("The processor was not found or is not authorized.")

        processor_spec = spec.get("processor") if isinstance(spec.get("processor"), Mapping) else None
        resolved_processor = await self._resolve_processor_selection(
            processor_spec,
            existing_processor=processor,
            issues=issues,
        ) if processor_spec is not None else None

        profile_state: dict[str, Any] | None = None
        profile_changes = spec.get("profile") if isinstance(spec.get("profile"), Mapping) else None
        if ai_instance is not None:
            profile_state = {
                "ai_instance_id": str(ai_instance.ai_instance_id),
                "owner_user_id": str(ai_instance.user_id),
                "name": ai_instance.name,
                "description": ai_instance.description,
                "purpose": getattr(ai_instance, "purpose", None),
                "category": ai_instance.category,
                "profile_image_url": getattr(ai_instance, "profile_image_url", None),
                "graph_processor_ids": [str(item) for item in graph_processor_ids(ai_instance)],
            }
            if profile_changes is not None:
                try:
                    await build_profile_update_fields(
                        ai_instance=ai_instance,
                        changes=profile_changes,
                        storage=self.storage,
                        materialize_images=False,
                    )
                except Exception as exc:
                    issues.append(f"profile update is no longer valid: {exc}")

        image_state = await self._profile_image_state(profile_changes, issues)
        state = {
            "owner_user_id": str(self.user_id),
            "target_scope": str(op.get("target_scope") or "self"),
            "operation_digest": canonical_digest(op),
            "policy": _policy_snapshot(self.config),
            "profile": profile_state,
            "processor": resolved_processor.get("state") if resolved_processor else None,
            "profile_image_asset": image_state,
        }
        self._resolved[canonical_digest(op)] = {
            "issues": list(issues),
            "ai_instance": ai_instance,
            "processor": processor,
            "processor_resolution": resolved_processor,
            "profile_changes": dict(profile_changes) if profile_changes is not None else None,
        }
        return state

    async def _profile_image_state(self, profile: Mapping[str, Any] | None, issues: list[str]) -> dict[str, Any] | None:
        if not isinstance(profile, Mapping) or "profile_image_url" not in profile:
            return None
        image = profile.get("profile_image_url")
        asset_id = profile_image_asset_id(image if isinstance(image, str) else None)
        if asset_id is None:
            return {"kind": "external_or_empty", "value": image}
        try:
            stat = await self.storage.get_asset_stat(asset_id)
            return {
                "kind": "image_search_asset",
                "asset_id": asset_id,
                "size": stat.get("size") if isinstance(stat, Mapping) else None,
            }
        except Exception:
            issues.append("The selected image-search asset is not available for materialization.")
            return {"kind": "image_search_asset", "asset_id": asset_id, "available": False}

    async def _resolve_processor_selection(
        self,
        spec: Mapping[str, Any],
        *,
        existing_processor: Any | None,
        issues: list[str],
    ) -> dict[str, Any]:
        current = _current_config(existing_processor)
        siwc_requested = is_siwc_processor_spec(spec)
        siwc_account: UUID | None = None
        siwc_ready = False
        managed_request = "custom_connection" in spec
        managed = (managed_request or MANAGED_CONNECTION_KEY in current) and not siwc_requested
        provider = str(spec.get("provider") if managed_request else (spec.get("provider_ref") or current.get("provider") or "")).strip()
        model = str(spec.get("model") if managed_request else (spec.get("model_ref") or current.get("model") or "")).strip()
        connection: dict[str, str] | None = None
        managed_ready = False
        if siwc_requested:
            provider = SIWC_PROVIDER
            try:
                siwc_account, model = _siwc_selection(spec)
                await _check_siwc_selection(self.user_id, siwc_account, model)
                siwc_ready = True
            except AIManagerOperationError as exc:
                issues.append(str(exc))
        elif managed:
            try:
                if provider != "custom" or {"provider_ref", "model_ref", "auth_mode"} & spec.keys():
                    raise ManagedCustomConnectionError("Managed custom provider selection is invalid.")
                model = normalize_custom_model(spec.get("model") if managed_request else current.get("model"))
                marker = current.get(MANAGED_CONNECTION_KEY)
                if managed_request:
                    connection_source = spec["custom_connection"]
                elif isinstance(marker, Mapping) and marker.get("owner_user_id") == str(self.user_id):
                    connection_source = marker.get("connection")
                else:
                    raise ManagedCustomConnectionError("Managed custom connection owner is invalid.")
                connection = normalize_custom_connection(connection_source)
                await check_custom_connection(self.db, self.user_id, connection)
                managed_ready = True
            except ManagedCustomConnectionError as exc:
                issues.append(str(exc))
        manifest = {}
        if not siwc_requested:
            manifest = load_provider_manifest(provider, "llm") if provider else None
            visible_provider_ids = {
                str(item.get("provider") or item.get("name") or "").strip()
                for item in list_providers_by_type("llm")
            }
            if not provider or provider not in visible_provider_ids or not manifest:
                issues.append("The selected provider is not in the visible LLM catalog.")
                manifest = {}
        auth_mode = str(spec.get("auth_mode") or current.get("auth_mode") or current.get("auth_method") or "").strip()
        if not auth_mode and manifest:
            auth_mode = str(manifest.get("auth_default") or "").strip()
        methods = [item for item in (manifest.get("auth_methods") or []) if isinstance(item, Mapping)]
        declared_auth = {str(item.get("id") or item.get("kind") or "").strip() for item in methods}
        if not managed and methods and auth_mode not in declared_auth:
            issues.append("The selected authentication method is not declared by the provider manifest.")
        resolved_manifest = resolve_provider_manifest_for_auth_mode(
            manifest,
            auth_mode=auth_mode or None,
            load_manifest=lambda provider_name: load_provider_manifest(provider_name, "llm"),
        ).manifest
        supported_models = {
            str(item.get("id") or "").strip(): item
            for item in (resolved_manifest.get("supported_models") or [])
            if isinstance(item, Mapping)
        }
        if not (managed or siwc_requested) and (not model or model not in supported_models):
            # A user-defined endpoint provider accepts any OpenAI-compatible model id;
            # only a closed catalog may reject an unlisted model at readiness time.
            # This is the same contract as _manifest_model, which the plan path also
            # enforces; leaving it closed here blocked the owner's live model twice.
            if not model or str(resolved_manifest.get("api_endpoint") or "").strip().lower() != "user_defined":
                issues.append("The selected model is not compatible with the selected authentication method.")
        availability = (
            await build_provider_availability_index(self.db, self.user_id, [provider])
            if provider and not (managed or siwc_requested)
            else {}
        )
        readiness = ({"status": "available" if (managed_ready or siwc_ready) else "setup_required"}
                     if managed or siwc_requested else availability.get(provider.lower(), {}))
        ready_auth = [str(item) for item in (readiness.get("auth") or [])]
        oauth_binding: dict[str, Any] | None = None
        if managed or siwc_requested:
            auth_mode = ""
        elif provider and auth_mode and _oauth_auth_mode(manifest, auth_mode):
            current_provider = str(current.get("provider") or "").strip()
            current_auth_mode = str(current.get("auth_mode") or current.get("auth_method") or "").strip()
            selection_changed = (
                existing_processor is None
                or provider != current_provider
                or auth_mode != current_auth_mode
            )
            has_binding = bool(
                current.get("oauth_profile_id")
                or current.get("oauth_profile")
                or isinstance(current.get("oauth_account_policy"), Mapping)
            )
            should_materialize = selection_changed or not has_binding
            preview_config = {} if should_materialize else current
            oauth_binding = await preview_oauth_account_binding(
                db=self.db,
                user_id=self.user_id,
                provider=provider,
                auth_mode=auth_mode,
                model=model or None,
                processor_config=preview_config,
                auto_materialize=should_materialize,
            )
            if not bool(oauth_binding.get("ready")):
                issues.append(str(oauth_binding.get("issue") or "The selected OAuth account binding is not ready."))
        elif methods and (not auth_mode or auth_mode not in ready_auth):
            issues.append("The selected provider authentication method is not ready.")
        elif not methods and readiness.get("status") != "available":
            issues.append("The selected provider is not ready.")

        filter_ids = spec.get("filter_refs") if "filter_refs" in spec else list(getattr(existing_processor, "perception_pipeline", None) or [])
        parsed_filters = [coerce_uuid(item) for item in (filter_ids or [])]
        if any(item is None for item in parsed_filters) or len(set(parsed_filters)) != len(parsed_filters):
            issues.append("The selected context filter references are invalid or duplicate.")
            parsed_filters = [item for item in parsed_filters if item is not None]
        filters = await crud_context_filter.get_filters_bulk(self.db, parsed_filters)
        by_filter_id = {coerce_uuid(item.filter_id): item for item in filters}
        filter_state: list[dict[str, Any]] = []
        for filter_id in parsed_filters:
            item = by_filter_id.get(filter_id)
            if item is None or (item.user_id is not None and coerce_uuid(item.user_id) != self.user_id):
                issues.append("A selected context filter is missing or outside authenticated ownership.")
                continue
            filter_state.append(
                {
                    "filter_id": str(item.filter_id),
                    "owner_user_id": str(item.user_id) if item.user_id is not None else None,
                    "name": item.name,
                    "filter_type": item.filter_type,
                }
            )

        tool_names = spec.get("tool_names") if "tool_names" in spec else list(getattr(existing_processor, "allowed_tools", None) or [])
        valid_tools, invalid_tools = await split_valid_invalid_allowed_tools(
            list(tool_names or []),
            db=self.db,
            user_id=self.user_id,
            include_native_tools=False,
        )
        if invalid_tools:
            issues.append("Unavailable or provider-native tools are present: " + ", ".join(invalid_tools))

        current_skills = current.get("skills") if isinstance(current.get("skills"), Mapping) else {}
        skill_names = spec.get("skill_names") if "skill_names" in spec else list(current_skills.get("allowed_skills") or [])
        skills: list[Any] = []
        # An unrelated edit must preserve existing bindings, even if a catalog
        # entry was removed since they were saved. Explicit replacements remain strict.
        if skill_names and (existing_processor is None or "skill_names" in spec):
            try:
                skill_snapshot = await resolved_ai_manager_skill_catalog(
                    db=self.db,
                    user_id=self.user_id,
                    request_metadata=self.request_metadata,
                    allowed_skill_names=skill_names,
                )
            except Exception:
                skill_snapshot = None
                issues.append("The resolved Skill catalog is unavailable.")
            if skill_snapshot is not None:
                for name in skill_names:
                    try:
                        canonical_name = normalize_skill_name(str(name))
                    except ValueError:
                        issues.append("A selected Skill name is invalid.")
                        continue
                    skill = skill_snapshot.skills.get(canonical_name)
                    if skill is None:
                        issues.append("A selected Skill is missing from the resolved authenticated catalog.")
                        continue
                    skills.append(skill)

        reasoning = spec.get("reasoning_profile", current.get("reasoning_profile"))
        canonical_reasoning = None
        if reasoning is not None:
            canonical_reasoning = ReasoningMapper._normalize_profile(reasoning)
            if canonical_reasoning is None:
                issues.append("The selected reasoning profile is no longer supported.")

        model_info = _user_defined_capability_model_info(
            resolved_manifest,
            supported_models.get(model) if isinstance(supported_models.get(model), Mapping) else {},
        )
        reasoning_effort = spec.get("reasoning_effort")
        if reasoning_effort is None:
            nested_reasoning = current.get("reasoning") if isinstance(current.get("reasoning"), Mapping) else {}
            reasoning_effort = nested_reasoning.get("effort") or current.get("reasoning_effort")
        if reasoning_effort is not None:
            try:
                reasoning_effort = _manifest_reasoning_effort(
                    resolved_manifest,
                    model=model,
                    model_info=model_info,
                    value=reasoning_effort,
                )
            except AIManagerOperationError as exc:
                issues.append(str(exc))
                reasoning_effort = None

        selected_activation = _manifest_native_activation_map(
            resolved_manifest,
            model=model,
            model_info=model_info,
        )
        current_activation: dict[str, str] = {}
        if existing_processor is not None and current.get("provider") and current.get("model"):
            current_manifest = load_provider_manifest(str(current.get("provider")), "llm") or {}
            current_auth = current.get("auth_mode") or current.get("auth_method") or current_manifest.get("auth_default")
            current_resolved = resolve_provider_manifest_for_auth_mode(
                current_manifest,
                auth_mode=str(current_auth) if current_auth else None,
                load_manifest=lambda provider_name: load_provider_manifest(provider_name, "llm"),
            ).manifest
            current_model = str(current.get("model") or "").strip()
            current_models = {
                str(item.get("id") or "").strip(): item
                for item in (current_resolved.get("supported_models") or [])
                if isinstance(item, Mapping)
            }
            current_model_info = current_models.get(current_model)
            if isinstance(current_model_info, Mapping):
                current_activation = _manifest_native_activation_map(
                    current_resolved,
                    model=current_model,
                    model_info=current_model_info,
                )
        current_native_tool_names = [
            name for name, key in current_activation.items() if bool(current.get(key))
        ]
        native_tool_names = spec.get("native_tool_names", current_native_tool_names)
        if existing_processor is None or "native_tool_names" in spec:
            try:
                native_tool_names = _manifest_native_tool_names(
                    resolved_manifest,
                    model=model,
                    model_info=model_info,
                    value=list(native_tool_names or []),
                )
            except AIManagerOperationError as exc:
                issues.append(str(exc))
                native_tool_names = []

        concrete: dict[str, Any] = {}
        for field in ("name", "description", "processor_type", "category"):
            if field in spec:
                concrete[field] = spec.get(field)
        config_changes: dict[str, Any] = {}
        if existing_processor is None:
            config_changes.update(AI_MANAGER_DEFAULT_LLM_CONFIG)
            if "connector_preset_snapshot" in spec:
                from kait_os_main.services.connector_profiles.presets import (
                    EXPOSURE_KEY,
                    PROCESSOR_CONFIG_KEY,
                    normalize,
                )

                tool_names = spec.get("tool_names", [])
                snapshot = normalize({
                    "allowed_tools": tool_names,
                    "connector_configs": spec["connector_preset_snapshot"],
                    EXPOSURE_KEY: spec.get("connector_preset_exposure"),
                }, set(tool_names))["contents"]
                config_changes[PROCESSOR_CONFIG_KEY] = snapshot["connector_configs"]
                if EXPOSURE_KEY in snapshot:
                    config_changes[EXPOSURE_KEY] = snapshot[EXPOSURE_KEY]
        selection_fields_changed = any(field in spec for field in ("provider_ref", "model_ref", "auth_mode"))
        if existing_processor is None or selection_fields_changed:
            config_changes.update({"provider": provider, "model": model})
            if auth_mode:
                config_changes["auth_mode"] = auth_mode
        if siwc_ready:
            config_changes.update(siwc_account_id=str(siwc_account), streaming_enabled=True, enable_tool_recursion=False)
        if managed_request and connection is not None:
            config_changes[MANAGED_CONNECTION_KEY] = {
                "owner_user_id": str(self.user_id),
                "connection": connection,
            }
        if oauth_binding is not None and bool(oauth_binding.get("ready")):
            selected_binding = dict(oauth_binding.get("config") or {})
            current_binding = {
                key: current.get(key)
                for key in ("oauth_profile_id", "oauth_account_policy")
                if current.get(key) is not None
            }
            if existing_processor is None or selection_fields_changed or selected_binding != current_binding:
                config_changes.update(_oauth_binding_changes(selected_binding))
        if "reasoning_profile" in spec:
            config_changes["reasoning_profile"] = canonical_reasoning
        if "reasoning_effort" in spec:
            config_changes["reasoning"] = {"effort": reasoning_effort}
        if "native_tool_names" in spec:
            for activation_key in sorted(set(current_activation.values()) | set(selected_activation.values())):
                config_changes[activation_key] = any(
                    selected_activation.get(native_name) == activation_key
                    for native_name in native_tool_names
                )
        if "skill_names" in spec:
            config_changes["skills"] = {
                "enabled": bool(skill_names),
                "allowed_skills": [str(item.name) for item in skills],
            }
        requested_tokens = {field: spec[field] for field in TOKEN_FIELDS if field in spec}
        token_state: dict[str, Any] | None = None
        current_policy = None
        if requested_tokens:
            raw = getattr(existing_processor, "config", None)
            raw = raw if isinstance(raw, dict) else {}
            if existing_processor is not None:
                current_policy = token_settings_projection(raw)
            config_changes.update(requested_tokens)
            try:
                # Same JSONB merge and validation as the ProcessorUnit write owner.
                merged = safe_deep_merge(raw, config_changes, field_name="config")
                validated = validate_processor_config(merged, "llm").model_dump(
                    exclude_none=True, exclude_unset=True,
                )
            except ValueError:
                issues.append("The resulting LLM processor configuration is invalid.")
            else:
                token_state = token_settings_projection(validated)
                for field, requested in requested_tokens.items():
                    if any(token_state[k].get(field) != requested for k in ("stored", "effective")):
                        issues.append(f"processor.{field} is shadowed by an existing processor setting.")
        if config_changes:
            concrete["config"] = config_changes
        if existing_processor is None or "filter_refs" in spec:
            concrete["perception_pipeline"] = parsed_filters
        if existing_processor is None or "tool_names" in spec:
            concrete["allowed_tools"] = valid_tools

        current_state = None
        if existing_processor is not None:
            current_state = {
                "processor_id": str(existing_processor.processor_id),
                "owner_user_id": str(existing_processor.user_id),
                "name": existing_processor.name,
                "description": existing_processor.description,
                "processor_type": existing_processor.processor_type,
                "category": existing_processor.category,
                "provider": current.get("provider"),
                "model": current.get("model"),
                "auth_mode": current.get("auth_mode") or current.get("auth_method"),
                "reasoning_profile": current.get("reasoning_profile"),
                "reasoning_effort": (
                    current.get("reasoning", {}).get("effort")
                    if isinstance(current.get("reasoning"), Mapping)
                    else current.get("reasoning_effort")
                ),
                "native_tool_names": current_native_tool_names,
                "skills": current_skills,
                "filter_ids": [str(item) for item in (getattr(existing_processor, "perception_pipeline", None) or [])],
                "tool_names": list(getattr(existing_processor, "allowed_tools", None) or []),
            }

        return {
            "concrete": concrete,
            "state": {
                "current": current_state,
                **({"current_token_settings": current_policy, "selected_token_settings": token_state}
                   if requested_tokens else {}),
                "selected": {
                    "provider": provider,
                    "model": model,
                    "manifest_version": manifest.get("version") if isinstance(manifest, Mapping) else None,
                    "auth_default": manifest.get("auth_default") if isinstance(manifest, Mapping) else None,
                    "auth_mode": auth_mode or None,
                    "readiness_status": readiness.get("status"),
                    **({"custom_connection": connection} if managed else {}),
                    **({"siwc_account_id": str(siwc_account)} if siwc_account is not None else {}),
                    "ready_auth": ready_auth,
                    **(
                        {"oauth_account_selection": oauth_binding.get("selection")}
                        if oauth_binding is not None
                        else {}
                    ),
                    "filters": filter_state,
                    "tools": valid_tools,
                    "skills": [_selected_skill_state(item) for item in skills],
                    "reasoning_profile": canonical_reasoning,
                    **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {}),
                    **(
                        {"native_tool_names": native_tool_names}
                        if native_tool_names or "native_tool_names" in spec
                        else {}
                    ),
                },
            },
        }

    def check_readiness(self, operation: Mapping[str, Any], _state: Any) -> dict[str, Any]:
        resolved = self._resolved.get(canonical_digest(operation)) or {}
        issues = [str(item) for item in (resolved.get("issues") or []) if str(item).strip()]
        return {"ready": not issues, "issues": issues}

    async def mutate(
        self, operation: Mapping[str, Any], *, on_mutation_start: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        key = canonical_digest(operation)
        resolved = self._resolved.get(key)
        if resolved is None:
            await self.load_state(operation)
            resolved = self._resolved[key]
        issues = list(resolved.get("issues") or [])
        if issues:
            raise AIManagerOperationError(
                "AI Manager operation is not ready: " + "; ".join(issues),
                code="ai_manager_operation_not_ready",
            )

        op = dict(operation)
        spec = op.get("spec") if isinstance(op.get("spec"), Mapping) else {}
        operation_name = str(op.get("operation") or "").strip().lower()
        if operation_name == "create":
            processor_resolution = resolved.get("processor_resolution") or {}
            concrete_processor = dict(processor_resolution.get("concrete") or {})
            concrete_config = concrete_processor.get("config")
            concrete_config = dict(concrete_config) if isinstance(concrete_config, Mapping) else {}
            provider = str(concrete_config.get("provider") or "").strip()
            auth_mode = str(concrete_config.get("auth_mode") or concrete_config.get("auth_method") or "").strip()
            if MANAGED_CONNECTION_KEY in concrete_config:
                try:
                    await check_custom_connection(
                        self.db, self.user_id, concrete_config[MANAGED_CONNECTION_KEY]["connection"],
                    )
                except ManagedCustomConnectionError as exc:
                    raise AIManagerOperationError(str(exc), code="ai_manager_operation_not_ready") from exc
            if provider == SIWC_PROVIDER:
                account, model = _siwc_selection(spec["processor"])
                await _check_siwc_selection(self.user_id, account, model)
            if provider and auth_mode and _oauth_auth_mode(load_provider_manifest(provider, "llm") or {}, auth_mode):
                fresh_binding = await preview_oauth_account_binding(
                    db=self.db,
                    user_id=self.user_id,
                    provider=provider,
                    auth_mode=auth_mode,
                    model=str(concrete_config.get("model") or "").strip() or None,
                    processor_config=concrete_config,
                    auto_materialize=False,
                )
                if not bool(fresh_binding.get("ready")):
                    raise AIManagerOperationError(
                        str(fresh_binding.get("issue") or "The selected OAuth account binding is no longer ready."),
                        code="ai_manager_operation_not_ready",
                    )
            if on_mutation_start is not None:
                on_mutation_start()
            profile = dict(spec.get("profile") or {})
            image = profile.get("profile_image_url")
            if isinstance(image, str):
                profile["profile_image_url"] = await materialize_profile_image_url(
                    image,
                    storage=self.storage,
                    tracker=self._profile_materialization_tracker,
                )
            assembly = await AIManagerAssemblyService(self.db).assemble_from_scratch(
                user_id=self.user_id,
                spec={"ai": profile, "processor": concrete_processor},
            )
            result = assembly.as_dict()
            result["lifecycle"] = [
                *[
                    lifecycle_change(resource_type="processor", action="created", resource_id=item)
                    for item in assembly.processor_ids
                ],
                lifecycle_change(
                    resource_type="ai_instance",
                    action="created",
                    resource_id=assembly.ai_instance_id,
                ),
            ]
            return result

        ai_instance = resolved.get("ai_instance")
        if ai_instance is None:
            raise AIManagerOperationError(
                "AI instance was not found or is not authorized.",
                code="ai_manager_target_unavailable",
            )
        if on_mutation_start is not None:
            on_mutation_start()
        result: dict[str, Any] = {"ai_instance_id": str(ai_instance.ai_instance_id), "lifecycle": []}
        profile_changes = resolved.get("profile_changes")
        if isinstance(profile_changes, Mapping):
            profile_result = await stage_profile_update(
                db=self.db,
                ai_instance=ai_instance,
                changes=profile_changes,
                storage=self.storage,
                materialization_tracker=self._profile_materialization_tracker,
            )
            result["profile"] = profile_result.as_dict()
            if profile_result.changed:
                result["lifecycle"].append(
                    lifecycle_change(
                        resource_type="ai_instance",
                        action="updated",
                        resource_id=ai_instance.ai_instance_id,
                    )
                )

        processor = resolved.get("processor")
        processor_resolution = resolved.get("processor_resolution")
        if processor is not None and isinstance(processor_resolution, Mapping):
            processor_result = await AIManagerProcessorMutationService(self.db).stage_update(
                user_id=self.user_id,
                ai_instance=ai_instance,
                processor_id=processor.processor_id,
                changes=processor_resolution.get("concrete") or {},
            )
            result.update(processor_result.as_dict())
            result["lifecycle"].append(
                lifecycle_change(
                    resource_type="processor",
                    action="updated",
                    resource_id=processor.processor_id,
                )
            )
        return result


__all__ = [
    "AIManagerOperationError",
    "AIManagerOperationService",
]
