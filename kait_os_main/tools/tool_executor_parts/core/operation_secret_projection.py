"""Operation-scoped attenuation for tool environment credentials."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping

from kait_os_main.core.runtime.env_alias_context import resolve_env_key_alias
from kait_os_main.tools.tool_context import (
    get_tool_execution_context,
    update_tool_execution_context,
)

logger = logging.getLogger(__name__)
_ENV_PATTERN = re.compile(r"\$\{env\.([^}]+)\}")
_ENV_SCAN_NODE_BUDGET = 20_000


def _template_keys(payload: object) -> list[str]:
    keys: list[str] = []
    stack = [payload]
    scanned = 0
    while stack:
        current = stack.pop()
        scanned += 1
        if scanned > _ENV_SCAN_NODE_BUDGET:
            raise ValueError("Environment projection scan exceeded the bounded node budget")
        if isinstance(current, str):
            for match in _ENV_PATTERN.finditer(current):
                key = match.group(1).strip()
                if key and key not in keys:
                    keys.append(key)
        elif isinstance(current, Mapping):
            stack.extend(current.values())
        elif isinstance(current, (list, tuple, set)):
            stack.extend(current)
    return keys


def _with_aliases(keys: list[str]) -> list[str]:
    projected = list(dict.fromkeys(keys))
    for key in list(projected):
        alias_key, was_aliased = resolve_env_key_alias(key)
        if was_aliased and alias_key not in projected:
            projected.append(alias_key)
    return projected


def _select_env(user_env: Mapping[str, str], keys: list[str]) -> dict[str, str]:
    return {
        key: str(user_env[key])
        for key in keys
        if key in user_env and user_env[key] not in (None, "")
    }


def normalize_env_keys(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for item in value if isinstance(item, str) and (text := item.strip())]


def resolve_operation_action(args: Mapping[str, object] | None) -> str:
    if not isinstance(args, Mapping):
        return ""
    action = str(args.get("action") or "").strip().lower()
    request = args.get("request")
    return action or (
        str(request.get("action") or "").strip().lower()
        if isinstance(request, Mapping)
        else ""
    )


def resolve_required_env_keys(
    *,
    manual: Mapping[str, object] | None,
    args: Mapping[str, object],
    env_keys: list[str],
) -> list[str]:
    if not isinstance(manual, Mapping):
        return list(env_keys)
    metadata = manual.get("metadata")
    required_by_action = (
        metadata.get("required_env_by_action")
        if isinstance(metadata, Mapping)
        else None
    )
    action = resolve_operation_action(args)
    if isinstance(required_by_action, Mapping) and required_by_action and action:
        scoped = required_by_action.get(action)
        return list(dict.fromkeys(normalize_env_keys(scoped))) if isinstance(scoped, list) else []
    return list(env_keys)


def resolve_accepted_env_fallbacks(
    *,
    manual: Mapping[str, object] | None,
    args: Mapping[str, object],
) -> dict[str, list[str]]:
    metadata = manual.get("metadata") if isinstance(manual, Mapping) else None
    fallback_by_action = (
        metadata.get("accepted_legacy_env_fallbacks_by_action")
        if isinstance(metadata, Mapping)
        else None
    )
    action_fallbacks = (
        fallback_by_action.get(resolve_operation_action(args))
        if isinstance(fallback_by_action, Mapping)
        else None
    )
    if not isinstance(action_fallbacks, Mapping):
        return {}
    normalized: dict[str, list[str]] = {}
    for raw_primary, raw_fallbacks in action_fallbacks.items():
        primary = str(raw_primary or "").strip()
        fallbacks = list(dict.fromkeys(normalize_env_keys(raw_fallbacks)))
        if primary and fallbacks:
            normalized[primary] = fallbacks
    return normalized


def resolve_effective_env_keys(
    *,
    manual: Mapping[str, object] | None,
    args: Mapping[str, object],
    env_keys: list[str],
) -> list[str]:
    effective = resolve_required_env_keys(manual=manual, args=args, env_keys=env_keys)
    fallbacks = resolve_accepted_env_fallbacks(manual=manual, args=args)
    return list(dict.fromkeys(effective + [fallback for key in effective for fallback in fallbacks.get(key, [])]))


def project_operation_secret_envs(
    *,
    args: Mapping[str, object],
    provider_config: Mapping[str, object],
    user_env: Mapping[str, str],
    effective_env_keys: list[str],
) -> tuple[dict[str, str], dict[str, str]]:
    """Return resolution and handler projections without copying ambient secrets."""

    handler_keys = _with_aliases(effective_env_keys + _template_keys(provider_config))
    operation_keys = _with_aliases(handler_keys + _template_keys(args))
    return _select_env(user_env, operation_keys), _select_env(user_env, handler_keys)


def publish_handler_secret_projection(operation_env: Mapping[str, str]) -> None:
    try:
        update_tool_execution_context(
            {"_operation_user_env_projection": dict(operation_env)}
        )
    except Exception as error:
        logger.debug("Failed to publish operation-scoped user env projection: %s", error)


def project_handler_execution_context(
    context: dict[str, object] | None,
) -> dict[str, object] | None:
    """Copy handler context while replacing the ambient env cache with its projection."""

    if not isinstance(context, dict):
        return context
    projected = dict(context)
    active_context = get_tool_execution_context()
    operation_env = active_context.get("_operation_user_env_projection")
    if isinstance(operation_env, dict):
        projected["_user_env_cache"] = dict(operation_env)
        projected["_user_env_cache_loaded"] = True
    else:
        projected.pop("_user_env_cache", None)
        projected.pop("_user_env_cache_loaded", None)
    return projected


__all__ = [
    "normalize_env_keys",
    "project_handler_execution_context",
    "project_operation_secret_envs",
    "publish_handler_secret_projection",
    "resolve_accepted_env_fallbacks",
    "resolve_effective_env_keys",
    "resolve_operation_action",
    "resolve_required_env_keys",
]
