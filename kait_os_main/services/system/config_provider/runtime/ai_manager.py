"""
AI Manager Config Provider

Purpose:
- Parse AI_MANAGER_CONFIG (JSON) into AIManagerConnectorConfig
- Keep native-ai-manager policy separate from manifest/action-surface metadata

Resolution order:
1) request context overrides (ai_manager_config / ai_manager_config_json)
2) user env (DB) key: AI_MANAGER_CONFIG
3) process env var: AI_MANAGER_CONFIG
4) defaults
"""

from __future__ import annotations

import os
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.utils.db_session_state import is_db_session_usable

from ..contracts import (
    DEFAULT_AI_MANAGER_DANGEROUS_ACTIONS,
    DEFAULT_AI_MANAGER_PROFILE_FIELD_POLICIES,
    VALID_AI_MANAGER_ACTIONS,
    VALID_AI_MANAGER_PROFILE_FIELDS,
    VALID_AI_MANAGER_TARGET_SCOPES,
    AIManagerConnectorConfig,
    AIManagerCreationConfig,
    AIManagerProfileConfig,
)
from .common import (
    as_mapping as _as_mapping,
    coerce_delimited_str_list as _coerce_str_list,
    coerce_enum_value as _coerce_enum_value,
    merge_tool_execution_context as _merge_tool_execution_context,
)
from ..core import (
    coerce_user_identifier,
    get_cached_user_env_value,
    normalize_action_policies,
)

_AI_MANAGER_CONFIG_ENV_KEY = "AI_MANAGER_CONFIG"


def _coerce_profile_field_list(value: Any, default: list[str]) -> list[str]:
    raw_items = _coerce_str_list(value)
    if value is None:
        raw_items = list(default)
    normalized: list[str] = []
    for item in raw_items:
        text = item.strip().lower()
        if text not in VALID_AI_MANAGER_PROFILE_FIELDS or text in normalized:
            continue
        normalized.append(text)
    return normalized


def _parse_profile_config(value: Any) -> AIManagerProfileConfig:
    source = _as_mapping(value)
    defaults = AIManagerProfileConfig()
    field_policies = normalize_action_policies(
        source.get("field_policies"),
        defaults=DEFAULT_AI_MANAGER_PROFILE_FIELD_POLICIES,
    )
    return AIManagerProfileConfig(
        enabled=coerce_bool_value(source.get("enabled", defaults.enabled), default=defaults.enabled),
        target_scope=_coerce_enum_value(
            source.get("target_scope", defaults.target_scope),
            allowed=VALID_AI_MANAGER_TARGET_SCOPES,
            default=defaults.target_scope,
        ),
        allowed_fields=_coerce_profile_field_list(source.get("allowed_fields"), defaults.allowed_fields),
        field_policies=field_policies,
    )


def _parse_creation_config(value: Any) -> AIManagerCreationConfig:
    source = _as_mapping(value)
    defaults = AIManagerCreationConfig()
    return AIManagerCreationConfig(
        enabled=coerce_bool_value(source.get("enabled", defaults.enabled), default=defaults.enabled),
        agent_create_enabled=coerce_bool_value(
            source.get("agent_create_enabled", defaults.agent_create_enabled),
            default=defaults.agent_create_enabled,
        ),
        ai_create_enabled=coerce_bool_value(
            source.get("ai_create_enabled", defaults.ai_create_enabled),
            default=defaults.ai_create_enabled,
        ),
        allowed_category_prefixes=_coerce_str_list(source.get("allowed_category_prefixes")),
        allowed_presets=_coerce_str_list(source.get("allowed_presets")),
        allow_system_prompt_override=coerce_bool_value(
            source.get("allow_system_prompt_override", defaults.allow_system_prompt_override),
            default=defaults.allow_system_prompt_override,
        ),
        allow_runtime_tools=coerce_bool_value(
            source.get("allow_runtime_tools", defaults.allow_runtime_tools),
            default=defaults.allow_runtime_tools,
        ),
        allow_provider_model_override=coerce_bool_value(
            source.get("allow_provider_model_override", defaults.allow_provider_model_override),
            default=defaults.allow_provider_model_override,
        ),
        allow_reasoning_override=coerce_bool_value(
            source.get("allow_reasoning_override", defaults.allow_reasoning_override),
            default=defaults.allow_reasoning_override,
        ),
        allow_active_processor_template=coerce_bool_value(
            source.get("allow_active_processor_template", defaults.allow_active_processor_template),
            default=defaults.allow_active_processor_template,
        ),
    )


def parse_ai_manager_config(value: Any) -> AIManagerConnectorConfig:
    if value is None:
        return AIManagerConnectorConfig()
    if isinstance(value, AIManagerConnectorConfig):
        return value

    source = _as_mapping(value)
    if not source:
        return AIManagerConnectorConfig()

    return AIManagerConnectorConfig(
        enabled=coerce_bool_value(source.get("enabled", True), default=True),
        dangerous_actions=normalize_action_policies(
            _as_mapping(source.get("dangerous_actions")),
            defaults=DEFAULT_AI_MANAGER_DANGEROUS_ACTIONS,
        ),
        profile=_parse_profile_config(source.get("profile")),
        creation=_parse_creation_config(source.get("creation")),
    )


async def load_ai_manager_config(context: dict[str, Any] | None = None) -> AIManagerConnectorConfig:
    context = _merge_tool_execution_context(context)

    if "ai_manager_config" in context:
        return parse_ai_manager_config(context.get("ai_manager_config"))

    if "ai_manager_config_json" in context:
        return parse_ai_manager_config(context.get("ai_manager_config_json"))

    cached_value = get_cached_user_env_value(context, _AI_MANAGER_CONFIG_ENV_KEY)
    if cached_value:
        return parse_ai_manager_config(cached_value)

    db = context.get("db")
    user_id = coerce_user_identifier(context.get("user_id"))

    if isinstance(db, AsyncSession) and user_id is not None and is_db_session_usable(db):
        try:
            from kait_os_main.services.system.user_env_service import get_user_env_service

            env_service = get_user_env_service()
            raw = await env_service.get_env(db=db, user_id=user_id, key=_AI_MANAGER_CONFIG_ENV_KEY)
            if raw:
                return parse_ai_manager_config(raw)
        except Exception:
            # A valid user-scoped DB context is the policy authority. Falling
            # back to process defaults could silently broaden a restrictive policy.
            raise

    env_value = os.getenv(_AI_MANAGER_CONFIG_ENV_KEY)
    if env_value:
        return parse_ai_manager_config(env_value)

    return AIManagerConnectorConfig()


def get_ai_manager_policy_for_action(config: AIManagerConnectorConfig | None, action: str) -> str:
    if config is None:
        config = AIManagerConnectorConfig()
    if not config.enabled:
        return "deny"
    normalized_action = str(action or "").strip().lower()
    if normalized_action not in VALID_AI_MANAGER_ACTIONS:
        return "deny"
    return normalize_action_policies(
        getattr(config, "dangerous_actions", None),
        defaults=DEFAULT_AI_MANAGER_DANGEROUS_ACTIONS,
    ).get(normalized_action, "deny")
