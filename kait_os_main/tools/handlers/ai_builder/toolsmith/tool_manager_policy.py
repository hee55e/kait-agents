"""Tool Manager runtime policy helpers.

This module is the toolsmith-side consumer of TOOL_MANAGER_CONFIG. The config
provider owns parsing/resolution; this module owns handler enforcement and output
projection for the native-tool-manager surface.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.permissions.approval_policy import HITLInterrupt
from kait_os_main.services.system.config_provider import (
    ToolManagerConnectorConfig,
    get_tool_manager_policy_for_action,
    load_tool_manager_config,
)
from kait_os_main.services.system.config_provider.core import (
    category_allowed_by_prefixes as _category_allowed_by_prefixes,
)
from kait_os_main.tools.handlers.common.coercion import coerce_bool
from kait_os_main.tools.handlers.common.hitl_preapproval import is_hitl_preapproved

from .contracts import TS_VALIDATION_FAILED

logger = logging.getLogger(__name__)

READ_ONLY_ACTIONS = {"list", "categories", "tree", "info", "check_env", "env_keys", "processor_tools"}
DISCOVERY_ACTIONS = {"list", "categories", "tree", "info"}
BINDING_ACTIONS = {"bind", "unbind", "processor_tools"}
ENV_ACTIONS = {"check_env", "env_keys"}
MUTATING_ACTIONS = {"bind", "unbind", "delete"}
TOOL_MANAGER_DEFAULT_LIST_LIMIT = 50
TOOL_MANAGER_MAX_LIST_LIMIT = 200
TOOL_MANAGER_DEFAULT_CATEGORIES_LIMIT = 20
TOOL_MANAGER_MAX_CATEGORIES_LIMIT = 200
TOOL_MANAGER_MAX_CURSOR = 1_000_000


def _error(message: str, error_code: str = TS_VALIDATION_FAILED, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"error": message, "error_code": error_code}
    payload.update({key: value for key, value in extra.items() if value is not None})
    return payload


def _is_hitl_preapproved(context: dict[str, Any], tool_name: str, action: str) -> bool:
    return is_hitl_preapproved(context, tool_name, action=action, allow_action_tokens=True)


def _normalize_action(action: Any) -> str:
    return str(action or "").strip().lower()


def category_allowed_by_prefixes(category: Any, prefixes: list[str]) -> bool:
    return _category_allowed_by_prefixes(category, prefixes, normalize_separators=True)


def env_category_allowed(category: Any, allowed_categories: list[str]) -> bool:
    normalized_allowed = [str(item).strip() for item in allowed_categories if str(item).strip()]
    if not normalized_allowed:
        return True
    normalized_category = str(category or "").strip() or "custom"
    return normalized_category in normalized_allowed


def _parse_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    if value in (None, ""):
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"value must be an integer between {minimum} and {maximum}")
    if value < minimum or value > maximum:
        raise ValueError(f"value must be between {minimum} and {maximum}")
    return value


def _validate_int_range(
    value: Any,
    *,
    field: str,
    minimum: int,
    maximum: int,
) -> dict[str, Any] | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        return _error(
            f"{field} must be an integer between {minimum} and {maximum}.",
            field=field,
            expected=f"integer {minimum}..{maximum}",
            received=value,
        )
    if value < minimum or value > maximum:
        return _error(
            f"{field} must be between {minimum} and {maximum}.",
            field=field,
            expected=f"{minimum}..{maximum}",
            received=value,
            minimum=minimum,
            maximum=maximum,
        )
    return None


def _normalize_processor_id(value: Any) -> str:
    if isinstance(value, UUID):
        return str(value)
    return str(value or "").strip()


def _processor_scope_error(config: ToolManagerConnectorConfig, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any] | None:
    allowed = [str(item).strip() for item in config.binding.allowed_processor_ids if str(item).strip()]
    if not allowed:
        return None
    requested = _normalize_processor_id(params.get("processor_id") or context.get("processor_id"))
    if not requested:
        return _error(
            "TOOL_MANAGER_CONFIG requires processor_id to match allowed_processor_ids.",
            "tool_manager_processor_scope_denied",
        )
    if requested not in set(allowed):
        return _error(
            "TOOL_MANAGER_CONFIG denied this processor_id for tool manager binding/inspection.",
            "tool_manager_processor_scope_denied",
            processor_id=requested,
        )
    return None


async def enforce_tool_manager_action_policy(
    *,
    action: str,
    params: dict[str, Any] | None,
    context: dict[str, Any] | None,
    tool_name: str = "tool_manager",
) -> tuple[ToolManagerConnectorConfig, dict[str, Any] | None]:
    params = params if isinstance(params, dict) else {}
    context = context if isinstance(context, dict) else {}
    action = _normalize_action(action)
    config = await load_tool_manager_config(context)
    if bool(context.get("_tool_manager_policy_already_enforced")):
        return config, None

    policy = get_tool_manager_policy_for_action(config, action)
    if policy == "deny":
        return config, _error(
            f"TOOL_MANAGER_CONFIG denied action '{action}'.",
            "tool_manager_policy_denied",
            action=action,
        )
    if policy == "ask" and not _is_hitl_preapproved(context, tool_name, action):
        raise HITLInterrupt(
            tool_name=tool_name,
            skeleton_args={"action": action, **dict(params)},
            reason=f"TOOL_MANAGER_CONFIG requires approval for action '{action}'.",
            risk_level="high" if action in MUTATING_ACTIONS else "medium",
        )

    feature_error = validate_tool_manager_feature_policy(action=action, params=params, context=context, config=config)
    return config, feature_error


def validate_tool_manager_feature_policy(
    *,
    action: str,
    params: dict[str, Any],
    context: dict[str, Any],
    config: ToolManagerConnectorConfig,
) -> dict[str, Any] | None:
    action = _normalize_action(action)
    if action in DISCOVERY_ACTIONS:
        if not config.discovery.enabled:
            return _error("TOOL_MANAGER_CONFIG disabled discovery actions.", "tool_manager_discovery_disabled")
        if action in {"list", "tree"}:
            limit_error = _validate_int_range(
                params.get("limit"),
                field="limit",
                minimum=1,
                maximum=int(config.discovery.max_list_limit),
            )
            if limit_error is not None:
                return limit_error
        elif action == "categories":
            limit_error = _validate_int_range(
                params.get("limit"),
                field="limit",
                minimum=1,
                maximum=int(config.discovery.max_categories_limit),
            )
            if limit_error is not None:
                return limit_error
        requested_scope = str(params.get("scope") or config.discovery.default_scope or "all").strip().lower()
        if action in {"list", "tree"} and requested_scope not in set(config.discovery.allowed_scopes):
            return _error(
                f"TOOL_MANAGER_CONFIG denied scope '{requested_scope}'.",
                "tool_manager_scope_denied",
                scope=requested_scope,
            )
        requested_category = str(params.get("category") or "").strip()
        if requested_category and not category_allowed_by_prefixes(
            requested_category,
            config.discovery.allowed_category_prefixes,
        ):
            return _error(
                "TOOL_MANAGER_CONFIG denied this tool category.",
                "tool_manager_category_denied",
                category=requested_category,
            )
        if action == "list" and coerce_bool(params.get("include_definition"), default=False) and not config.discovery.allow_include_definition:
            return _error(
                "TOOL_MANAGER_CONFIG denied include_definition.",
                "tool_manager_include_definition_denied",
            )
        if action == "info" and coerce_bool(params.get("include_implementation"), default=False) and not config.discovery.allow_include_implementation:
            return _error(
                "TOOL_MANAGER_CONFIG denied include_implementation.",
                "tool_manager_include_implementation_denied",
            )

    if action in BINDING_ACTIONS:
        if not config.binding.enabled:
            return _error("TOOL_MANAGER_CONFIG disabled binding actions.", "tool_manager_binding_disabled")
        if action == "bind" and not config.binding.allow_bind:
            return _error("TOOL_MANAGER_CONFIG disabled bind.", "tool_manager_bind_disabled")
        if action == "unbind" and not config.binding.allow_unbind:
            return _error("TOOL_MANAGER_CONFIG disabled unbind.", "tool_manager_unbind_disabled")
        if action in {"bind", "unbind"}:
            targets: list[str] = []
            if str(params.get("tool_name") or "").strip():
                targets.append(str(params.get("tool_name")).strip())
            raw_tool_names = params.get("tool_names")
            if isinstance(raw_tool_names, list):
                for item in raw_tool_names:
                    name = str(item or "").strip()
                    if name and name not in targets:
                        targets.append(name)
            if len(targets) > int(config.binding.max_batch_targets):
                return _error(
                    "TOOL_MANAGER_CONFIG denied this bind/unbind batch size.",
                    "tool_manager_batch_limit_denied",
                    max_batch_targets=int(config.binding.max_batch_targets),
                    received=len(targets),
                )
        processor_error = _processor_scope_error(config, params, context)
        if processor_error is not None:
            return processor_error

    if action == "delete":
        if not config.delete.enabled or not config.delete.allow_delete:
            return _error("TOOL_MANAGER_CONFIG disabled delete.", "tool_manager_delete_disabled")

    if action in ENV_ACTIONS:
        if not config.env.enabled:
            return _error("TOOL_MANAGER_CONFIG disabled env actions.", "tool_manager_env_disabled")
        if action == "check_env" and not config.env.check_env_enabled:
            return _error("TOOL_MANAGER_CONFIG disabled check_env.", "tool_manager_check_env_disabled")
        if action == "env_keys" and not config.env.env_keys_enabled:
            return _error("TOOL_MANAGER_CONFIG disabled env_keys.", "tool_manager_env_keys_disabled")
        requested_category = str(params.get("category") or "").strip()
        if action == "env_keys" and requested_category and not env_category_allowed(requested_category, config.env.allowed_env_categories):
            return _error(
                "TOOL_MANAGER_CONFIG denied this env category.",
                "tool_manager_env_category_denied",
                category=requested_category,
            )

    return None


def apply_tool_manager_request_policy(
    *,
    action: str,
    params: dict[str, Any],
    config: ToolManagerConnectorConfig,
) -> dict[str, Any]:
    action = _normalize_action(action)
    payload = dict(params)

    if action in {"list", "tree"}:
        if not payload.get("scope"):
            payload["scope"] = config.discovery.default_scope
        payload["limit"] = _parse_int(
            payload.get("limit"),
            default=TOOL_MANAGER_DEFAULT_LIST_LIMIT,
            minimum=1,
            maximum=config.discovery.max_list_limit,
        )
        readiness_actions = {str(item).strip().lower() for item in config.env.readiness_filter_actions}
        if action in {"list", "tree"} and config.env.readiness_filter != "off" and action in readiness_actions:
            payload["include_env_keys"] = True
        if not config.discovery.allow_include_definition:
            payload["include_definition"] = False
    elif action == "categories":
        payload["limit"] = _parse_int(
            payload.get("limit"),
            default=TOOL_MANAGER_DEFAULT_CATEGORIES_LIMIT,
            minimum=1,
            maximum=config.discovery.max_categories_limit,
        )
    elif action == "info":
        if not config.discovery.allow_include_implementation:
            payload["include_implementation"] = False
    elif action == "check_env":
        if config.env.force_runtime_auth_probe:
            payload["runtime_auth_probe"] = config.env.force_runtime_auth_probe
        elif payload.get("runtime_auth_probe") in (None, ""):
            payload["runtime_auth_probe"] = config.env.default_runtime_auth_probe

    return payload


async def load_available_env_key_set(context: dict[str, Any] | None) -> set[str] | None:
    if not isinstance(context, dict):
        return None
    cache = context.get("_user_env_cache")
    if isinstance(cache, dict):
        return {str(key) for key, value in cache.items() if str(key).strip() and value not in (None, "")}

    db = context.get("db")
    user_id = context.get("user_id")
    if not db or not user_id:
        return None
    if isinstance(user_id, str):
        try:
            user_id = UUID(user_id)
        except ValueError:
            return None
    try:
        from kait_os_main.core.runtime import service_ports

        env_data = await type(service_ports.get_user_env_service()).list_env(db, user_id, include_secrets=False)
        return {str(var.get("key")) for var in env_data.get("variables", []) if isinstance(var, dict) and var.get("key")}
    except Exception:
        return None


def _redact_env_key_list(values: Any, *, reveal: bool) -> list[str]:
    if not isinstance(values, list):
        return []
    normalized = [str(item).strip() for item in values if str(item).strip()]
    if reveal:
        return normalized
    return ["<redacted>" for _ in normalized]


def evaluate_tool_env_readiness(
    *,
    tool: dict[str, Any],
    available_env_keys: set[str] | None,
    reveal_env_key_names: bool,
) -> dict[str, Any]:
    required_keys = [str(item).strip() for item in tool.get("required_env_keys", []) if str(item).strip()]
    if available_env_keys is None:
        status = "unknown" if required_keys else "usable"
        available: list[str] = []
        missing = required_keys
    else:
        available = sorted(set(required_keys) & available_env_keys)
        missing = sorted(set(required_keys) - available_env_keys)
        status = "usable" if not missing else "env_missing"
    return {
        "is_usable": status == "usable",
        "status": status,
        "required_env_keys": _redact_env_key_list(required_keys, reveal=reveal_env_key_names),
        "available_env_keys": _redact_env_key_list(available, reveal=reveal_env_key_names),
        "missing_env_keys": _redact_env_key_list(missing, reveal=reveal_env_key_names),
    }


def _tool_visible_by_readiness(*, readiness: dict[str, Any], mode: str) -> bool:
    status = str(readiness.get("status") or "unknown")
    if mode in {"off", "annotate"}:
        return True
    if mode == "hide_unusable":
        return status != "env_missing"
    if mode == "require_usable":
        return status == "usable"
    return True


async def apply_tool_rows_policy(
    *,
    tools: list[Any],
    context: dict[str, Any] | None,
    config: ToolManagerConnectorConfig,
    action: str = "list",
) -> tuple[list[Any], dict[str, Any]]:
    available_env_keys = await load_available_env_key_set(context)
    filtered: list[Any] = []
    hidden_count = 0
    env_evaluated_count = 0
    readiness_actions = {str(item).strip().lower() for item in config.env.readiness_filter_actions}
    normalized_action = str(action or "").strip().lower()
    readiness_mode = str(config.env.readiness_filter or "off") if normalized_action in readiness_actions else "off"
    reveal = bool(config.env.reveal_env_key_names)

    for item in tools:
        if not isinstance(item, dict):
            filtered.append(item)
            continue
        category = item.get("category")
        if not category_allowed_by_prefixes(category, config.discovery.allowed_category_prefixes):
            hidden_count += 1
            continue
        row = dict(item)
        if readiness_mode != "off":
            readiness = evaluate_tool_env_readiness(
                tool=row,
                available_env_keys=available_env_keys,
                reveal_env_key_names=reveal,
            )
            row["env_readiness"] = readiness
            env_evaluated_count += 1
            if not _tool_visible_by_readiness(readiness=readiness, mode=readiness_mode):
                hidden_count += 1
                continue
        if not reveal:
            for key in ("required_env_keys", "required_env"):
                if key in row:
                    row[key] = _redact_env_key_list(row.get(key), reveal=False)
        filtered.append(row)

    return filtered, {
        "hidden_count": hidden_count,
        "env_evaluated_count": env_evaluated_count,
        "readiness_filter": readiness_mode,
        "env_context_available": available_env_keys is not None,
        "reveal_env_key_names": reveal,
    }


async def apply_list_result_policy(
    *,
    result: dict[str, Any],
    context: dict[str, Any] | None,
    config: ToolManagerConnectorConfig,
    action: str = "list",
) -> dict[str, Any]:
    if not isinstance(result.get("tools"), list):
        return result
    original_count = len(result["tools"])
    tools, meta = await apply_tool_rows_policy(tools=result["tools"], context=context, config=config, action=action)
    updated = dict(result)
    updated["tools"] = tools
    updated["count"] = len(tools)
    if "visible_count" in updated:
        updated["visible_count"] = len(tools)
    updated["tool_manager_policy"] = {
        **meta,
        "input_count": original_count,
        "output_count": len(tools),
    }
    return updated



async def resolve_tool_category_for_policy(*, tool_name: str, context: dict[str, Any] | None) -> str | None:
    requested = str(tool_name or "").strip()
    if not requested:
        return None
    try:
        from kait_os_main.tools.lazy_tool_registry import lazy_registry
        from kait_os_main.tools.tool_aliases import canonicalize_tool_name
        from kait_os_main.tools.tool_visibility import is_public_tool_metadata

        metadata_registry = getattr(lazy_registry, "metadata_registry", {}) or {}
        for candidate in (requested, canonicalize_tool_name(requested)):
            metadata = metadata_registry.get(candidate)

            if metadata is not None and not is_public_tool_metadata(metadata):
                return None
            category = getattr(metadata, "category", None) if metadata is not None else None
            if category:
                return str(category)
    except Exception as exc:
        logger.warning(
            "Tool category registry lookup failed closed for %s: %s",
            requested,
            type(exc).__name__,
        )

    if not isinstance(context, dict) or not context.get("db") or not context.get("user_id"):
        return None
    user_id = context.get("user_id")
    if isinstance(user_id, str):
        try:
            user_id = UUID(user_id)
        except ValueError:
            return None
    try:
        from kait_os_main.crud.user import get_user_tool_by_name

        user_tool = await get_user_tool_by_name(context["db"], user_id, requested)
        if user_tool is not None:
            return str(getattr(user_tool, "category", None) or "") or None
    except Exception as exc:
        logger.warning(
            "Tool category database lookup failed closed for %s: %s",
            requested,
            type(exc).__name__,
        )
        return None
    return None

def redact_env_payload(value: Any, *, reveal: bool) -> Any:
    if reveal:
        return value
    if isinstance(value, list):
        return [redact_env_payload(item, reveal=reveal) for item in value]
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            if key in {"key", "required_keys", "required_env_keys", "required_env", "available_keys", "available_env_keys", "missing_keys", "missing_env_keys"}:
                if isinstance(item, list):
                    redacted[key] = _redact_env_key_list(item, reveal=False)
                elif isinstance(item, str):
                    redacted[key] = "<redacted>"
                else:
                    redacted[key] = item
            elif key == "accepted_legacy_env_fallbacks_by_action" and isinstance(item, dict):
                redacted[key] = {
                    action: {
                        "<redacted>": _redact_env_key_list(
                            [
                                fallback
                                for fallbacks in mapping.values()
                                if isinstance(fallbacks, list)
                                for fallback in fallbacks
                            ],
                            reveal=False,
                        )
                    }
                    if isinstance(mapping, dict)
                    else redact_env_payload(mapping, reveal=False)
                    for action, mapping in item.items()
                }
            elif key in {
                "required_keys_by_action",
                "required_env_keys_by_action",
                "available_keys_by_action",
                "available_env_keys_by_action",
                "missing_keys_by_action",
                "missing_env_keys_by_action",
            } and isinstance(item, dict):
                redacted[key] = {
                    action: _redact_env_key_list(keys, reveal=False) if isinstance(keys, list) else redact_env_payload(keys, reveal=False)
                    for action, keys in item.items()
                }
            else:
                redacted[key] = redact_env_payload(item, reveal=reveal)
        return redacted
    return value
