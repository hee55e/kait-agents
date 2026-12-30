"""AI Manager runtime policy helpers.

This module consumes AI_MANAGER_CONFIG for the canonical ai_manager action tool
and the ai_profile, agent_create, and ai_create compatibility primitives.
Session/corpus/tool-manager policy remains owned by their own native connectors.
"""

from __future__ import annotations

from typing import Any

from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService, HITLInterrupt
from kait_os_main.services.system.config_provider import (
    AIManagerConnectorConfig,
    get_ai_manager_policy_for_action,
    load_ai_manager_config,
)
from kait_os_main.services.system.config_provider.core import (
    category_allowed_by_prefixes as _category_allowed_by_prefixes,
)
from kait_os_main.tools.handlers.common.hitl_preapproval import is_hitl_preapproved

PROFILE_UPDATE_FIELDS = {"name", "description", "purpose", "category", "profile_image_url"}
CREATION_ACTIONS = {"agent_create", "ai_create"}
CANONICAL_ACTIONS = {"catalog", "plan", "apply", "inspect", "test", "handshake", "provision", "verify"}
MUTATING_ACTIONS = {"apply", "test", "provision", "verify", "ai_profile_update", "agent_create", "ai_create"}


def _error(message: str, error_code: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"error": message, "error_code": error_code}
    payload.update({key: value for key, value in extra.items() if value is not None})
    return payload


def _is_hitl_preapproved(
    context: dict[str, Any],
    tool_name: str,
    action: str,
    *,
    approval_args: dict[str, Any] | None = None,
) -> bool:
    if isinstance(approval_args, dict) and ApprovalPolicyService().is_active_exact_action_approved(
        tool_name,
        approval_args,
        context,
    ):
        return True
    return is_hitl_preapproved(context, tool_name, action=action, allow_action_tokens=True)


def _normalize_action(action: Any) -> str:
    return str(action or "").strip().lower()


def category_allowed_by_prefixes(category: Any, prefixes: list[str]) -> bool:
    return _category_allowed_by_prefixes(category, prefixes, normalize_separators=True)


def canonical_profile_update_fields(args: dict[str, Any]) -> list[str]:
    """Return the real profile fields targeted by direct values or text patches.

    Field policy is an authorization boundary, so a patch must not bypass the
    same allow/ask/deny decision applied to a direct replacement.
    """

    fields = {field for field in PROFILE_UPDATE_FIELDS if field in args}
    patches = args.get("patches")
    if isinstance(patches, list):
        for patch in patches:
            if not isinstance(patch, dict):
                continue
            raw_field = patch.get("field") if "field" in patch else patch.get("target")
            field = str(raw_field or "").strip()
            if field in PROFILE_UPDATE_FIELDS:
                fields.add(field)
    return sorted(fields)


def _profile_update_fields(args: dict[str, Any]) -> list[str]:
    """Compatibility alias for callers/tests using the previous private helper."""

    return canonical_profile_update_fields(args)


def _nested_arg(args: dict[str, Any], key: str) -> Any:
    if key in args:
        return args.get(key)
    profile = args.get("profile")
    if isinstance(profile, dict) and key in profile:
        return profile.get(key)
    config = args.get("config")
    if isinstance(config, dict) and key in config:
        return config.get(key)
    return None


def _field_policy(config: AIManagerConnectorConfig, field: str) -> str:
    return str(config.profile.field_policies.get(field, "deny") or "deny").strip().lower()


def _profile_policy_error(
    *,
    profile: dict[str, Any],
    gate_action: str,
    context: dict[str, Any],
    config: AIManagerConnectorConfig,
    tool_name: str,
    approval_args: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not config.profile.enabled:
        return _error("AI_MANAGER_CONFIG disabled profile management.", "ai_manager_profile_disabled")

    allowed_fields = set(config.profile.allowed_fields)
    for field in canonical_profile_update_fields(profile):
        if field not in allowed_fields:
            return _error(
                "AI_MANAGER_CONFIG denied this profile field.",
                "ai_manager_profile_field_denied",
                field=field,
            )
        field_policy = _field_policy(config, field)
        if field_policy == "deny":
            return _error(
                "AI_MANAGER_CONFIG denied this profile field.",
                "ai_manager_profile_field_denied",
                field=field,
            )
        if field_policy == "ask" and not _is_hitl_preapproved(
            context,
            tool_name,
            gate_action,
            approval_args=approval_args,
        ):
            raise HITLInterrupt(
                tool_name=tool_name,
                skeleton_args={"field": field, "profile": dict(profile)},
                reason=f"AI_MANAGER_CONFIG requires approval for profile field '{field}'.",
                risk_level="medium",
            )
    return None


def validate_canonical_ai_manager_target_scope_policy(
    *,
    args: dict[str, Any],
    config: AIManagerConnectorConfig,
) -> dict[str, Any] | None:
    requested_scope = str(args.get("target_scope") or "self").strip().lower()
    configured_scope = str(config.profile.target_scope or "self").strip().lower()
    if requested_scope == "user_owned" and configured_scope != "user_owned":
        return _error(
            "AI_MANAGER_CONFIG denied same-user target selection.",
            "ai_manager_target_scope_denied",
            target_scope=requested_scope,
        )
    return None


def validate_canonical_ai_manager_operation_policy(
    *,
    gate_action: str,
    operation: dict[str, Any],
    context: dict[str, Any],
    config: AIManagerConnectorConfig,
    tool_name: str,
    approval_args: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Validate one public desired-state operation at both plan and apply time."""

    scope_error = validate_canonical_ai_manager_target_scope_policy(args=operation, config=config)
    if scope_error is not None:
        return scope_error

    operation_name = str(operation.get("operation") or "").strip().lower()
    spec = operation.get("spec") if isinstance(operation.get("spec"), dict) else {}
    profile = spec.get("profile") if isinstance(spec.get("profile"), dict) else None
    processor = spec.get("processor") if isinstance(spec.get("processor"), dict) else None

    if operation_name == "create":
        if not config.creation.enabled:
            return _error("AI_MANAGER_CONFIG disabled AI creation.", "ai_manager_creation_disabled")
    elif operation_name == "update":
        if profile is not None:
            profile_error = _profile_policy_error(
                profile=profile,
                gate_action=gate_action,
                context=context,
                config=config,
                tool_name=tool_name,
                approval_args=approval_args,
            )
            if profile_error is not None:
                return profile_error
    else:
        return _error("Unsupported canonical AI Manager operation.", "ai_manager_operation_unsupported")

    if operation_name == "create":
        for candidate in (profile, processor):
            if not isinstance(candidate, dict):
                continue
            category = candidate.get("category")
            if category and not category_allowed_by_prefixes(category, config.creation.allowed_category_prefixes):
                return _error(
                    "AI_MANAGER_CONFIG denied this AI category.",
                    "ai_manager_category_denied",
                    category=str(category).strip(),
                )

    if processor is not None:
        connection_fields = {"provider", "model", "custom_connection", "siwc_account_id"} & processor.keys()
        if connection_fields and (operation_name != "create" or gate_action not in {"plan", "apply"}):
            if processor.get("provider") == "openai-siwc" or "siwc_account_id" in processor:
                return _error("SIWC requires separate create plan and apply actions.", "ai_manager_siwc_connection_invalid")
            return _error(
                "Custom connections require create through separate plan and apply actions.",
                "ai_manager_custom_connection_invalid",
            )
        if connection_fields or any(key in processor for key in ("provider_ref", "model_ref", "auth_mode", "auth_ref")):
            if not config.creation.allow_provider_model_override:
                return _error(
                    "AI_MANAGER_CONFIG disabled provider/model/auth selection.",
                    "ai_manager_provider_model_override_denied",
                )
        if processor.get("reasoning_profile") is not None or processor.get("reasoning_effort") is not None:
            if not config.creation.allow_reasoning_override:
                return _error(
                    "AI_MANAGER_CONFIG disabled reasoning selection.",
                    "ai_manager_reasoning_override_denied",
                )
        if processor.get("reasoning_profile") is not None:
            allowed_presets = {str(item).strip() for item in config.creation.allowed_presets if str(item).strip()}
            requested_preset = str(processor.get("reasoning_profile") or "").strip()
            if allowed_presets and requested_preset not in allowed_presets:
                return _error(
                    "AI_MANAGER_CONFIG denied this reasoning preset.",
                    "ai_manager_reasoning_preset_denied",
                    preset=requested_preset,
                )
        if any(key in processor for key in ("tool_names", "native_tool_names")):
            if not config.creation.allow_runtime_tools:
                return _error(
                    "AI_MANAGER_CONFIG disabled runtime or provider-native tool assignment.",
                    "ai_manager_runtime_tools_denied",
                )

    return None


async def enforce_ai_manager_action_policy(
    *,
    action: str,
    args: dict[str, Any] | None,
    context: dict[str, Any] | None,
    tool_name: str,
    validate_features: bool = True,
) -> tuple[AIManagerConnectorConfig, dict[str, Any] | None]:
    args = args if isinstance(args, dict) else {}
    context = context if isinstance(context, dict) else {}
    action = _normalize_action(action)
    config = await load_ai_manager_config(context)

    policy = get_ai_manager_policy_for_action(config, action)
    if policy == "deny":
        return config, _error(
            f"AI_MANAGER_CONFIG denied action '{action}'.",
            "ai_manager_policy_denied",
            action=action,
        )
    if policy == "ask" and not _is_hitl_preapproved(
        context,
        tool_name,
        action,
        approval_args=args,
    ):
        raise HITLInterrupt(
            tool_name=tool_name,
            skeleton_args=dict(args),
            reason=f"AI_MANAGER_CONFIG requires approval for action '{action}'.",
            risk_level="high" if action in MUTATING_ACTIONS else "medium",
        )

    if not validate_features:
        return config, None

    feature_error = validate_ai_manager_feature_policy(
        action=action,
        args=args,
        context=context,
        config=config,
        tool_name=tool_name,
    )
    return config, feature_error


def validate_ai_manager_feature_policy(
    *,
    action: str,
    args: dict[str, Any],
    context: dict[str, Any],
    config: AIManagerConnectorConfig,
    tool_name: str,
) -> dict[str, Any] | None:
    action = _normalize_action(action)

    if action in CANONICAL_ACTIONS - {"catalog", "apply", "handshake", "provision"}:
        scope_error = validate_canonical_ai_manager_target_scope_policy(args=args, config=config)
        if scope_error is not None:
            return scope_error

    if action in {"plan", "provision"}:
        canonical_error = validate_canonical_ai_manager_operation_policy(
            gate_action=action,
            operation=args,
            context=context,
            config=config,
            tool_name=tool_name,
            approval_args=args,
        )
        if canonical_error is not None:
            return canonical_error

    if action in {"ai_profile_read", "ai_profile_update"}:
        if not config.profile.enabled:
            return _error("AI_MANAGER_CONFIG disabled ai_profile.", "ai_manager_profile_disabled")
        unsupported_target_keys = [key for key in ("target_ai_id", "ai_instance_id") if key in args]
        if unsupported_target_keys:
            return _error(
                "ai_profile currently supports only the current execution context's own AI profile; target AI selection is not implemented.",
                "ai_manager_profile_target_unsupported",
                target_keys=unsupported_target_keys,
            )
        # The legacy ai_profile primitive remains self-only even when the
        # canonical manager is configured for same-user targets.
        if action == "ai_profile_update":
            allowed_fields = set(config.profile.allowed_fields)
            for field in _profile_update_fields(args):
                if field not in allowed_fields:
                    return _error(
                        "AI_MANAGER_CONFIG denied this ai_profile field.",
                        "ai_manager_profile_field_denied",
                        field=field,
                    )
                field_policy = _field_policy(config, field)
                if field_policy == "deny":
                    return _error(
                        "AI_MANAGER_CONFIG denied this ai_profile field.",
                        "ai_manager_profile_field_denied",
                        field=field,
                    )
                if field_policy == "ask" and not _is_hitl_preapproved(
                    context,
                    tool_name,
                    action,
                    approval_args=args,
                ):
                    raise HITLInterrupt(
                        tool_name=tool_name,
                        skeleton_args={"field": field, **dict(args)},
                        reason=f"AI_MANAGER_CONFIG requires approval for ai_profile field '{field}'.",
                        risk_level="medium",
                    )

    if action in CREATION_ACTIONS:
        if not config.creation.enabled:
            return _error("AI_MANAGER_CONFIG disabled AI creation.", "ai_manager_creation_disabled")
        if action == "agent_create" and not config.creation.agent_create_enabled:
            return _error("AI_MANAGER_CONFIG disabled agent_create.", "ai_manager_agent_create_disabled")
        if action == "ai_create" and not config.creation.ai_create_enabled:
            return _error("AI_MANAGER_CONFIG disabled ai_create.", "ai_manager_ai_create_disabled")
        category = _nested_arg(args, "category")
        if category and not category_allowed_by_prefixes(category, config.creation.allowed_category_prefixes):
            return _error(
                "AI_MANAGER_CONFIG denied this AI category.",
                "ai_manager_category_denied",
                category=str(category).strip(),
            )
        if action == "agent_create" and not config.creation.allow_active_processor_template:
            return _error(
                "AI_MANAGER_CONFIG disabled active-processor template agent creation.",
                "ai_manager_active_processor_template_denied",
            )

    return None
