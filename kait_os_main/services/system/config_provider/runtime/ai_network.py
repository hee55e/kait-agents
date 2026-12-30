"""
AI Network Config Provider

Purpose:
- Parse AI_NETWORK_CONFIG (JSON) into AINetworkConnectorConfig
- Support hot-reloading by resolving config at runtime (no restart required)

Resolution order:
1) request context overrides (ai_network_config / ai_network_config_json)
2) user env (DB) key: AI_NETWORK_CONFIG
3) process env var: AI_NETWORK_CONFIG
4) defaults
"""

from __future__ import annotations

import os
from typing import Any

from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.utils.db_session_state import is_db_session_usable

from ..contracts import (
    DEFAULT_AI_NETWORK_DANGEROUS_ACTIONS,

    AI_NETWORK_MAX_CONCURRENT_DELEGATIONS_HARD_CAP,
    AI_NETWORK_MAX_DELEGATION_DEPTH_HARD_CAP,
    AI_NETWORK_PARSED_ATTACHMENT_CHARS_MAXIMUM,
    VALID_AI_NETWORK_ATTACHMENT_MODES,
    VALID_AI_NETWORK_EXECUTION_MODES,
    VALID_AI_NETWORK_FIELDS,
    VALID_AI_NETWORK_SCAN_MODES,
    AINetworkConnectorConfig,
    AINetworkDelegationConfig,
    AINetworkFetchConfig,
    AINetworkScanConfig,
)
from .common import (
    as_mapping as _as_mapping,
    coerce_enum_list as _coerce_enum_list,
    coerce_enum_value as _coerce_enum_value,
    coerce_int as _coerce_int,
    coerce_optional_bool as _coerce_optional_bool,
    coerce_str_list as _coerce_str_list,
    merge_tool_execution_context as _merge_tool_execution_context,
)
from ..core import (
    coerce_user_identifier,
    get_cached_user_env_value,
    normalize_action_policies,
)

_AI_NETWORK_CONFIG_ENV_KEY = "AI_NETWORK_CONFIG"


def _parse_scan_config(value: Any) -> AINetworkScanConfig:
    source = _as_mapping(value)
    defaults = AINetworkScanConfig()
    return AINetworkScanConfig(
        enabled=coerce_bool_value(source.get("enabled", defaults.enabled), default=defaults.enabled),
        allowed_modes=_coerce_enum_list(
            source.get("allowed_modes"),
            allowed=VALID_AI_NETWORK_SCAN_MODES,
            default=defaults.allowed_modes,
        ),
        max_results_limit=_coerce_int(
            source.get("max_results_limit", source.get("max_results", defaults.max_results_limit)),
            default=defaults.max_results_limit,
            minimum=1,
            maximum=200,
        ),
        description_max_chars_limit=_coerce_int(
            source.get("description_max_chars_limit", source.get("description_max_chars", defaults.description_max_chars_limit)),
            default=defaults.description_max_chars_limit,
            minimum=1,
            maximum=2000,
        ),
        allowed_fields=_coerce_enum_list(
            source.get("allowed_fields"),
            allowed=VALID_AI_NETWORK_FIELDS,
            default=defaults.allowed_fields,
        ),
        allowed_match_fields=_coerce_enum_list(
            source.get("allowed_match_fields"),
            allowed=VALID_AI_NETWORK_FIELDS,
            default=defaults.allowed_match_fields,
        ),
        include_capability_details=coerce_bool_value(
            source.get("include_capability_details", defaults.include_capability_details),
            default=defaults.include_capability_details,
        ),
        allowed_category_prefixes=_coerce_str_list(source.get("allowed_category_prefixes")),
    )


def _resolve_default_execution_mode(*, requested_default: Any, allowed_modes: list[str]) -> str:
    default_mode = _coerce_enum_value(
        requested_default,
        allowed=VALID_AI_NETWORK_EXECUTION_MODES,
        default=AINetworkDelegationConfig().default_execution_mode,
    ) or AINetworkDelegationConfig().default_execution_mode
    if allowed_modes and default_mode not in allowed_modes:
        return allowed_modes[0]
    return default_mode


def _resolve_default_attachment_mode(*, requested_default: Any, allowed_modes: list[str]) -> str:
    default_mode = _coerce_enum_value(
        requested_default,
        allowed=VALID_AI_NETWORK_ATTACHMENT_MODES,
        default=AINetworkDelegationConfig().default_attachment_mode,
    ) or AINetworkDelegationConfig().default_attachment_mode
    if allowed_modes and default_mode not in allowed_modes:
        return allowed_modes[0]
    return default_mode


def resolve_ai_network_attachment_mode(
    config: AINetworkConnectorConfig | None,
    requested_mode: Any = None,
    *,
    frozen: bool = False,
) -> tuple[str | None, str | None]:
    """Resolve one public attachment transport mode from the AI Network config owner.

    ``frozen`` is reserved for queue rows whose enqueue-time effective mode must
    survive a later deployment/default change.  Explicit administrative force
    still applies only before the row is persisted.
    """

    delegation = getattr(config or AINetworkConnectorConfig(), "delegation", None)
    if delegation is None:
        delegation = AINetworkDelegationConfig()

    normalized_requested = str(requested_mode or "").strip().lower().replace("-", "_")
    if normalized_requested and normalized_requested not in VALID_AI_NETWORK_ATTACHMENT_MODES:
        return None, "invalid_attachment_mode"

    if frozen:
        effective_mode = normalized_requested or "inline"
        if effective_mode not in VALID_AI_NETWORK_ATTACHMENT_MODES:
            return None, "invalid_attachment_mode"
        return effective_mode, None

    allowed_modes = list(getattr(delegation, "allowed_attachment_modes", []) or [])
    forced_mode = str(getattr(delegation, "force_attachment_mode", None) or "").strip().lower()
    effective_mode = (
        forced_mode
        or normalized_requested
        or str(getattr(delegation, "default_attachment_mode", "reference_first") or "reference_first").strip().lower()
    )

    if effective_mode not in VALID_AI_NETWORK_ATTACHMENT_MODES:
        return None, "invalid_attachment_mode"
    if allowed_modes and effective_mode not in allowed_modes:
        return None, "ai_network_attachment_mode_denied"
    return effective_mode, None


def _parse_delegation_config(value: Any) -> AINetworkDelegationConfig:
    source = _as_mapping(value)
    defaults = AINetworkDelegationConfig()
    allowed_modes = _coerce_enum_list(
        source.get("allowed_execution_modes"),
        allowed=VALID_AI_NETWORK_EXECUTION_MODES,
        default=defaults.allowed_execution_modes,
    )
    default_mode = _resolve_default_execution_mode(
        requested_default=source.get("default_execution_mode", defaults.default_execution_mode),
        allowed_modes=allowed_modes,
    )
    force_mode = _coerce_enum_value(
        source.get("force_execution_mode"),
        allowed=VALID_AI_NETWORK_EXECUTION_MODES,
        default=None,
    )
    if force_mode is not None and allowed_modes and force_mode not in allowed_modes:
        force_mode = None

    allowed_attachment_modes = _coerce_enum_list(
        source.get("allowed_attachment_modes"),
        allowed=VALID_AI_NETWORK_ATTACHMENT_MODES,
        default=defaults.allowed_attachment_modes,
    )
    default_attachment_mode = _resolve_default_attachment_mode(
        requested_default=source.get("default_attachment_mode", defaults.default_attachment_mode),
        allowed_modes=allowed_attachment_modes,
    )
    force_attachment_mode = _coerce_enum_value(
        source.get("force_attachment_mode"),
        allowed=VALID_AI_NETWORK_ATTACHMENT_MODES,
        default=None,
    )
    if (
        force_attachment_mode is not None
        and allowed_attachment_modes
        and force_attachment_mode not in allowed_attachment_modes
    ):
        force_attachment_mode = None

    max_attachment_count = _coerce_int(
        source.get("max_attachment_count", defaults.max_attachment_count),
        default=defaults.max_attachment_count,
        minimum=1,
        maximum=100,
    )
    max_attachment_bytes_per_file = _coerce_int(
        source.get("max_attachment_bytes_per_file", defaults.max_attachment_bytes_per_file),
        default=defaults.max_attachment_bytes_per_file,
        minimum=1024,
        maximum=50 * 1024 * 1024,
    )
    max_total_attachment_bytes = _coerce_int(
        source.get("max_total_attachment_bytes", defaults.max_total_attachment_bytes),
        default=defaults.max_total_attachment_bytes,
        minimum=1024,
        maximum=1024 * 1024 * 1024,
    )
    max_inline_attachment_bytes = _coerce_int(
        source.get("max_inline_attachment_bytes", defaults.max_inline_attachment_bytes),
        default=defaults.max_inline_attachment_bytes,
        minimum=1024,
        maximum=max_total_attachment_bytes,
    )
    max_parsed_attachment_chars = _coerce_int(
        source.get("max_parsed_attachment_chars", defaults.max_parsed_attachment_chars),
        default=defaults.max_parsed_attachment_chars,
        minimum=1000,
        maximum=AI_NETWORK_PARSED_ATTACHMENT_CHARS_MAXIMUM,
    )

    return AINetworkDelegationConfig(
        enabled=coerce_bool_value(source.get("enabled", defaults.enabled), default=defaults.enabled),
        allowed_execution_modes=allowed_modes,
        default_execution_mode=default_mode,
        force_execution_mode=force_mode,
        default_sync_timeout_seconds=_coerce_int(
            source.get("default_sync_timeout_seconds", defaults.default_sync_timeout_seconds),
            default=defaults.default_sync_timeout_seconds,
            minimum=1,
            maximum=3600,
        ),
        max_sync_timeout_seconds=_coerce_int(
            source.get("max_sync_timeout_seconds", defaults.max_sync_timeout_seconds),
            default=defaults.max_sync_timeout_seconds,
            minimum=1,
            maximum=3600,
        ),
        active_tool_sync_wait_cap_seconds=_coerce_int(
            source.get("active_tool_sync_wait_cap_seconds", defaults.active_tool_sync_wait_cap_seconds),
            default=defaults.active_tool_sync_wait_cap_seconds,
            minimum=0,
            maximum=600,
        ),
        default_wait_forever=coerce_bool_value(source.get("default_wait_forever", defaults.default_wait_forever), default=defaults.default_wait_forever),
        force_wait_forever=_coerce_optional_bool(source.get("force_wait_forever")),
        default_auto_continue_on_incomplete=coerce_bool_value(
            source.get("default_auto_continue_on_incomplete", defaults.default_auto_continue_on_incomplete),
            default=defaults.default_auto_continue_on_incomplete,
        ),
        force_auto_continue_on_incomplete=_coerce_optional_bool(source.get("force_auto_continue_on_incomplete")),
        max_auto_continue_attempts=_coerce_int(
            source.get("max_auto_continue_attempts", defaults.max_auto_continue_attempts),
            default=defaults.max_auto_continue_attempts,
            minimum=1,
            maximum=10,
        ),
        allowed_attachment_modes=allowed_attachment_modes,
        default_attachment_mode=default_attachment_mode,
        force_attachment_mode=force_attachment_mode,
        max_attachment_count=max_attachment_count,
        max_attachment_bytes_per_file=max_attachment_bytes_per_file,
        max_total_attachment_bytes=max_total_attachment_bytes,
        max_inline_attachment_bytes=max_inline_attachment_bytes,
        max_parsed_attachment_chars=max_parsed_attachment_chars,
        allowed_target_category_prefixes=_coerce_str_list(source.get("allowed_target_category_prefixes")),
        max_delegation_depth=_coerce_int(
            source.get("max_delegation_depth", defaults.max_delegation_depth),
            default=defaults.max_delegation_depth,
            minimum=1,
            maximum=AI_NETWORK_MAX_DELEGATION_DEPTH_HARD_CAP,
        ),
        max_concurrent_delegations=_coerce_int(
            source.get("max_concurrent_delegations", defaults.max_concurrent_delegations),
            default=defaults.max_concurrent_delegations,
            minimum=1,
            maximum=AI_NETWORK_MAX_CONCURRENT_DELEGATIONS_HARD_CAP,
        ),
    )


def _parse_fetch_config(value: Any) -> AINetworkFetchConfig:
    source = _as_mapping(value)
    defaults = AINetworkFetchConfig()
    return AINetworkFetchConfig(
        enabled=coerce_bool_value(source.get("enabled", defaults.enabled), default=defaults.enabled),
        default_mark_seen=coerce_bool_value(source.get("default_mark_seen", defaults.default_mark_seen), default=defaults.default_mark_seen),
        force_mark_seen=_coerce_optional_bool(source.get("force_mark_seen")),
        default_wait_if_processing=coerce_bool_value(source.get("default_wait_if_processing", defaults.default_wait_if_processing), default=defaults.default_wait_if_processing),
        force_wait_if_processing=_coerce_optional_bool(source.get("force_wait_if_processing")),
        allow_request_cancel_if_processing=coerce_bool_value(
            source.get("allow_request_cancel_if_processing", defaults.allow_request_cancel_if_processing),
            default=defaults.allow_request_cancel_if_processing,
        ),
        default_wait_timeout_seconds=_coerce_int(
            source.get("default_wait_timeout_seconds", defaults.default_wait_timeout_seconds),
            default=defaults.default_wait_timeout_seconds,
            minimum=1,
            maximum=3600,
        ),
        max_wait_timeout_seconds=_coerce_int(
            source.get("max_wait_timeout_seconds", defaults.max_wait_timeout_seconds),
            default=defaults.max_wait_timeout_seconds,
            minimum=1,
            maximum=3600,
        ),
        active_tool_fetch_wait_cap_seconds=_coerce_int(
            source.get("active_tool_fetch_wait_cap_seconds", defaults.active_tool_fetch_wait_cap_seconds),
            default=defaults.active_tool_fetch_wait_cap_seconds,
            minimum=0,
            maximum=600,
        ),
        default_wait_forever=coerce_bool_value(source.get("default_wait_forever", defaults.default_wait_forever), default=defaults.default_wait_forever),
        force_wait_forever=_coerce_optional_bool(source.get("force_wait_forever")),
        default_auto_continue_on_incomplete=coerce_bool_value(
            source.get("default_auto_continue_on_incomplete", defaults.default_auto_continue_on_incomplete),
            default=defaults.default_auto_continue_on_incomplete,
        ),
        force_auto_continue_on_incomplete=_coerce_optional_bool(source.get("force_auto_continue_on_incomplete")),
        max_auto_continue_attempts=_coerce_int(
            source.get("max_auto_continue_attempts", defaults.max_auto_continue_attempts),
            default=defaults.max_auto_continue_attempts,
            minimum=1,
            maximum=10,
        ),
    )


def parse_ai_network_config(value: Any) -> AINetworkConnectorConfig:
    if value is None:
        return AINetworkConnectorConfig()
    if isinstance(value, AINetworkConnectorConfig):
        return value

    source = _as_mapping(value)
    if not source:
        return AINetworkConnectorConfig()

    return AINetworkConnectorConfig(
        enabled=coerce_bool_value(source.get("enabled", True), default=True),
        dangerous_actions=normalize_action_policies(
            _as_mapping(source.get("dangerous_actions")),
            defaults=DEFAULT_AI_NETWORK_DANGEROUS_ACTIONS,
        ),
        scan=_parse_scan_config(source.get("scan")),
        delegation=_parse_delegation_config(source.get("delegation")),
        fetch=_parse_fetch_config(source.get("fetch")),
    )


async def load_ai_network_config(context: dict[str, Any] | None = None) -> AINetworkConnectorConfig:
    context = _merge_tool_execution_context(context)

    if "ai_network_config" in context:
        return parse_ai_network_config(context.get("ai_network_config"))

    if "ai_network_config_json" in context:
        return parse_ai_network_config(context.get("ai_network_config_json"))

    cached_value = get_cached_user_env_value(context, _AI_NETWORK_CONFIG_ENV_KEY)
    if cached_value:
        return parse_ai_network_config(cached_value)

    db = context.get("db")
    user_id = coerce_user_identifier(context.get("user_id"))

    if db is not None and user_id is not None and is_db_session_usable(db):
        try:
            from kait_os_main.services.system.user_env_service import get_user_env_service

            env_service = get_user_env_service()
            raw = await env_service.get_env(db=db, user_id=user_id, key=_AI_NETWORK_CONFIG_ENV_KEY)
            if raw:
                return parse_ai_network_config(raw)
        except Exception:
            # A valid user-scoped DB context is the policy authority. Falling
            # back to process defaults could silently broaden a restrictive policy.
            raise

    env_value = os.getenv(_AI_NETWORK_CONFIG_ENV_KEY)
    if env_value:
        return parse_ai_network_config(env_value)

    return AINetworkConnectorConfig()


def get_ai_network_policy_for_action(config: AINetworkConnectorConfig | None, action: str) -> str:
    if config is None:
        config = AINetworkConnectorConfig()
    if not config.enabled:
        return "deny"
    return normalize_action_policies(
        getattr(config, "dangerous_actions", None),
        defaults=DEFAULT_AI_NETWORK_DANGEROUS_ACTIONS,
    ).get(action, "deny")
