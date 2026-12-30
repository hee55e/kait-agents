"""
Tool Manager Config Provider

Purpose:
- Parse TOOL_MANAGER_CONFIG (JSON) into ToolManagerConnectorConfig
- Keep native-tool-manager policy separate from manifest/action-surface metadata

Resolution order:
1) request context overrides (tool_manager_config / tool_manager_config_json)
2) user env (DB) key: TOOL_MANAGER_CONFIG
3) process env var: TOOL_MANAGER_CONFIG
4) defaults
"""

from __future__ import annotations

import os
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.utils.db_session_state import is_db_session_usable

from ..contracts import (
    DEFAULT_TOOL_MANAGER_DANGEROUS_ACTIONS,
    VALID_TOOL_MANAGER_ACTIONS,
    VALID_TOOL_MANAGER_READINESS_FILTER_MODES,
    VALID_TOOL_MANAGER_RUNTIME_AUTH_PROBE_MODES,
    VALID_TOOL_MANAGER_SCOPES,
    ToolManagerBindingConfig,
    ToolManagerConnectorConfig,
    ToolManagerDeletionConfig,
    ToolManagerDiscoveryConfig,
    ToolManagerEnvConfig,
)
from .common import (
    as_mapping as _as_mapping,
    coerce_delimited_enum_list as _coerce_enum_list,
    coerce_delimited_str_list as _coerce_str_list,
    coerce_enum_value as _coerce_enum_value,
    coerce_int as _coerce_int,
    merge_tool_execution_context as _merge_tool_execution_context,
)
from ..core import (
    coerce_user_identifier,
    get_cached_user_env_value,
    normalize_action_policies,
)

_TOOL_MANAGER_CONFIG_ENV_KEY = "TOOL_MANAGER_CONFIG"


def _parse_discovery_config(value: Any) -> ToolManagerDiscoveryConfig:
    source = _as_mapping(value)
    defaults = ToolManagerDiscoveryConfig()
    allowed_scopes = _coerce_enum_list(
        source.get("allowed_scopes"),
        allowed=VALID_TOOL_MANAGER_SCOPES,
        default=defaults.allowed_scopes,
    )
    default_scope = _coerce_enum_value(
        source.get("default_scope", defaults.default_scope),
        allowed=VALID_TOOL_MANAGER_SCOPES,
        default=defaults.default_scope,
    ) or defaults.default_scope
    if allowed_scopes and default_scope not in allowed_scopes:
        default_scope = allowed_scopes[0]
    return ToolManagerDiscoveryConfig(
        enabled=coerce_bool_value(source.get("enabled", defaults.enabled), default=defaults.enabled),
        allowed_scopes=allowed_scopes,
        default_scope=default_scope,
        allowed_category_prefixes=_coerce_str_list(source.get("allowed_category_prefixes")),
        max_list_limit=_coerce_int(
            source.get("max_list_limit", source.get("max_results", defaults.max_list_limit)),
            default=defaults.max_list_limit,
            minimum=1,
            maximum=200,
        ),
        max_categories_limit=_coerce_int(
            source.get("max_categories_limit", defaults.max_categories_limit),
            default=defaults.max_categories_limit,
            minimum=1,
            maximum=200,
        ),
        allow_include_definition=coerce_bool_value(
            source.get("allow_include_definition", defaults.allow_include_definition),
            default=defaults.allow_include_definition,
        ),
        allow_include_implementation=coerce_bool_value(
            source.get("allow_include_implementation", defaults.allow_include_implementation),
            default=defaults.allow_include_implementation,
        ),
    )


def _parse_binding_config(value: Any) -> ToolManagerBindingConfig:
    source = _as_mapping(value)
    defaults = ToolManagerBindingConfig()
    return ToolManagerBindingConfig(
        enabled=coerce_bool_value(source.get("enabled", defaults.enabled), default=defaults.enabled),
        allow_bind=coerce_bool_value(source.get("allow_bind", defaults.allow_bind), default=defaults.allow_bind),
        allow_unbind=coerce_bool_value(source.get("allow_unbind", defaults.allow_unbind), default=defaults.allow_unbind),
        max_batch_targets=_coerce_int(
            source.get("max_batch_targets", defaults.max_batch_targets),
            default=defaults.max_batch_targets,
            minimum=1,
            maximum=50,
        ),
        allowed_tool_category_prefixes=_coerce_str_list(source.get("allowed_tool_category_prefixes")),
        allowed_processor_ids=_coerce_str_list(source.get("allowed_processor_ids")),
    )


def _parse_env_config(value: Any) -> ToolManagerEnvConfig:
    source = _as_mapping(value)
    defaults = ToolManagerEnvConfig()
    return ToolManagerEnvConfig(
        enabled=coerce_bool_value(source.get("enabled", defaults.enabled), default=defaults.enabled),
        check_env_enabled=coerce_bool_value(
            source.get("check_env_enabled", defaults.check_env_enabled),
            default=defaults.check_env_enabled,
        ),
        env_keys_enabled=coerce_bool_value(
            source.get("env_keys_enabled", defaults.env_keys_enabled),
            default=defaults.env_keys_enabled,
        ),
        reveal_env_key_names=coerce_bool_value(
            source.get("reveal_env_key_names", defaults.reveal_env_key_names),
            default=defaults.reveal_env_key_names,
        ),
        allowed_env_categories=_coerce_str_list(source.get("allowed_env_categories")),
        default_runtime_auth_probe=_coerce_enum_value(
            source.get("default_runtime_auth_probe", defaults.default_runtime_auth_probe),
            allowed=VALID_TOOL_MANAGER_RUNTIME_AUTH_PROBE_MODES,
            default=defaults.default_runtime_auth_probe,
        ) or defaults.default_runtime_auth_probe,
        force_runtime_auth_probe=_coerce_enum_value(
            source.get("force_runtime_auth_probe"),
            allowed=VALID_TOOL_MANAGER_RUNTIME_AUTH_PROBE_MODES,
            default=None,
        ),
        readiness_filter=_coerce_enum_value(
            source.get("readiness_filter", defaults.readiness_filter),
            allowed=VALID_TOOL_MANAGER_READINESS_FILTER_MODES,
            default=defaults.readiness_filter,
        ) or defaults.readiness_filter,
        readiness_filter_actions=_coerce_enum_list(
            source.get("readiness_filter_actions"),
            allowed=VALID_TOOL_MANAGER_ACTIONS,
            default=defaults.readiness_filter_actions,
        ),
    )


def _parse_delete_config(value: Any) -> ToolManagerDeletionConfig:
    source = _as_mapping(value)
    defaults = ToolManagerDeletionConfig()
    return ToolManagerDeletionConfig(
        enabled=coerce_bool_value(source.get("enabled", defaults.enabled), default=defaults.enabled),
        allow_delete=coerce_bool_value(source.get("allow_delete", defaults.allow_delete), default=defaults.allow_delete),
    )


def parse_tool_manager_config(value: Any) -> ToolManagerConnectorConfig:
    if value is None:
        return ToolManagerConnectorConfig()
    if isinstance(value, ToolManagerConnectorConfig):
        return value

    source = _as_mapping(value)
    if not source:
        return ToolManagerConnectorConfig()

    return ToolManagerConnectorConfig(
        enabled=coerce_bool_value(source.get("enabled", True), default=True),
        dangerous_actions=normalize_action_policies(
            _as_mapping(source.get("dangerous_actions")),
            defaults=DEFAULT_TOOL_MANAGER_DANGEROUS_ACTIONS,
        ),
        discovery=_parse_discovery_config(source.get("discovery")),
        binding=_parse_binding_config(source.get("binding")),
        env=_parse_env_config(source.get("env")),
        delete=_parse_delete_config(source.get("delete")),
    )


async def load_tool_manager_config(context: dict[str, Any] | None = None) -> ToolManagerConnectorConfig:
    context = _merge_tool_execution_context(context)

    if "tool_manager_config" in context:
        return parse_tool_manager_config(context.get("tool_manager_config"))

    if "tool_manager_config_json" in context:
        return parse_tool_manager_config(context.get("tool_manager_config_json"))

    cached_value = get_cached_user_env_value(context, _TOOL_MANAGER_CONFIG_ENV_KEY)
    if cached_value:
        return parse_tool_manager_config(cached_value)

    db = context.get("db")
    user_id = coerce_user_identifier(context.get("user_id"))

    if isinstance(db, AsyncSession) and user_id is not None and is_db_session_usable(db):
        try:
            from kait_os_main.services.system.user_env_service import get_user_env_service

            env_service = get_user_env_service()
            raw = await env_service.get_env(db=db, user_id=user_id, key=_TOOL_MANAGER_CONFIG_ENV_KEY)
            if raw:
                return parse_tool_manager_config(raw)
        except Exception:
            # A valid user-scoped DB context is the policy authority. Falling
            # back to process defaults could silently broaden a restrictive policy.
            raise

    env_value = os.getenv(_TOOL_MANAGER_CONFIG_ENV_KEY)
    if env_value:
        return parse_tool_manager_config(env_value)

    return ToolManagerConnectorConfig()


def get_tool_manager_policy_for_action(config: ToolManagerConnectorConfig | None, action: str) -> str:
    if config is None:
        config = ToolManagerConnectorConfig()
    if not config.enabled:
        return "deny"
    normalized_action = str(action or "").strip().lower()
    return normalize_action_policies(
        getattr(config, "dangerous_actions", None),
        defaults=DEFAULT_TOOL_MANAGER_DANGEROUS_ACTIONS,
    ).get(normalized_action, "deny")
