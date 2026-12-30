"""Dedicated Tool Manager handler surface.

This module owns the management-oriented Toolsmith entrypoint:
- list / tree / categories / info
- bind / unbind / delete
- check_env / env_keys / processor_tools

It is intentionally split from the authoring-focused `toolsmith` workflow path
so management and authoring do not remain fused in one monolith.
"""

from __future__ import annotations

import difflib
from typing import Any, Iterable

from .contracts import (
    TS_INTERNAL_ERROR,
    TS_TOOL_NOT_FOUND,
    TS_VALIDATION_FAILED,
    toolsmith_public_handler,
    unwrap_toolsmith_data,
    with_action,
)
from .tool_manager_policy import (
    TOOL_MANAGER_DEFAULT_CATEGORIES_LIMIT,
    TOOL_MANAGER_DEFAULT_LIST_LIMIT,
    TOOL_MANAGER_MAX_CATEGORIES_LIMIT,
    TOOL_MANAGER_MAX_CURSOR,
    TOOL_MANAGER_MAX_LIST_LIMIT,
    apply_list_result_policy,
    apply_tool_manager_request_policy,
    category_allowed_by_prefixes,
    enforce_tool_manager_action_policy,
    redact_env_payload,
    resolve_tool_category_for_policy,
)
from .workflow_helpers import _parse_positive_int

_TOOL_MANAGER_ACTIONS: tuple[str, ...] = (
    "list",
    "categories",
    "tree",
    "info",
    "bind",
    "unbind",
    "delete",
    "check_env",
    "env_keys",
    "processor_tools",
)

_TOOL_MANAGER_MAX_BATCH_TARGETS = 50
_TOOL_MANAGER_SHARED_KEYS: frozenset[str] = frozenset({"action", "trace_id", "request_id", "execution_id"})
_TOOL_MANAGER_ACTION_KEYS: dict[str, frozenset[str]] = {
    "list": frozenset(
        {
            "scope",
            "category",
            "query",
            "search_in",
            "limit",
            "include_inputs",
            "include_env_keys",
            "profile",
            "group",
            "include_inactive",
            "include_definition",
            "advanced_mode",
            "processor_id",
        }
    ),
    "categories": frozenset({"include_tool_count", "limit", "cursor"}),
    "tree": frozenset({"scope", "category", "profile", "group", "limit", "include_inactive", "advanced_mode"}),
    "info": frozenset({"tool_name", "include_implementation"}),
    "bind": frozenset({"tool_name", "tool_names", "processor_id"}),
    "unbind": frozenset({"tool_name", "tool_names", "processor_id"}),
    "delete": frozenset({"tool_name", "tool_id"}),
    "check_env": frozenset({"tool_name", "tool_names", "runtime_auth_probe"}),
    "env_keys": frozenset({"category"}),
    "processor_tools": frozenset({"processor_id", "include_info", "profile", "advanced_mode"}),
}


def _pick(source: dict[str, Any], keys: Iterable[str]) -> dict[str, Any]:
    return {key: source[key] for key in keys if key in source}



async def _apply_tool_manager_envelope_policy(
    envelope: Any,
    *,
    action: str,
    context: dict[str, Any] | None,
    config: Any,
) -> Any:
    if not isinstance(envelope, dict) or envelope.get("success") is not True:
        return envelope
    data = envelope.get("data")
    if not isinstance(data, dict):
        return envelope

    updated_data = data
    if action in {"list", "tree"}:
        if "tool_manager_policy" in data:
            return envelope
        updated_data = await apply_list_result_policy(result=data, context=context, config=config, action=action)
    elif action == "categories" and isinstance(data.get("categories"), list):
        original = [row for row in data.get("categories", []) if isinstance(row, dict)]
        filtered = [
            row
            for row in original
            if category_allowed_by_prefixes(row.get("name"), getattr(config.discovery, "allowed_category_prefixes", []))
        ]
        updated_data = dict(data)
        updated_data["categories"] = filtered
        updated_data["count"] = len(filtered)
        updated_data["tool_manager_policy"] = {
            "category_filter_applied": bool(getattr(config.discovery, "allowed_category_prefixes", [])),
            "input_count": len(original),
            "output_count": len(filtered),
            "hidden_count": max(0, len(original) - len(filtered)),
        }
    elif action in {"info", "check_env", "env_keys"} and not bool(getattr(config.env, "reveal_env_key_names", True)):
        updated_data = redact_env_payload(data, reveal=False)
        if isinstance(updated_data, dict):
            updated_data.setdefault("tool_manager_policy", {})
            if isinstance(updated_data["tool_manager_policy"], dict):
                updated_data["tool_manager_policy"]["env_key_names_redacted"] = True

    if updated_data is data:
        return envelope
    wrapped = dict(envelope)
    wrapped["data"] = updated_data
    return wrapped


async def _validate_tool_target_category_policy(
    *,
    tool_names: list[str],
    context: dict[str, Any] | None,
    config: Any,
) -> dict[str, Any] | None:
    prefixes = getattr(config.binding, "allowed_tool_category_prefixes", [])
    if not prefixes:
        return None
    denied: list[dict[str, Any]] = []
    for tool_name in tool_names:
        category = await resolve_tool_category_for_policy(tool_name=tool_name, context=context)
        if not category_allowed_by_prefixes(category, prefixes):
            denied.append({"tool_name": tool_name, "category": category})
    if not denied:
        return None
    return _validation_error(
        "TOOL_MANAGER_CONFIG denied one or more tool target categories",
        field="tool_name|tool_names",
        expected="tool categories matching binding.allowed_tool_category_prefixes",
        received=denied,
        hint="binding.allowed_tool_category_prefixes 정책에 맞는 도구만 bind/unbind할 수 있습니다.",
    )


def _normalize_action(raw_action: Any) -> str:
    action = str(raw_action or "").strip().lower()
    if not action:
        return ""
    return action


def _normalize_tool_manager_list_limit(raw_limit: Any) -> int:
    return _parse_positive_int(
        raw_limit,
        default=TOOL_MANAGER_DEFAULT_LIST_LIMIT,
        minimum=1,
        maximum=TOOL_MANAGER_MAX_LIST_LIMIT,
        field="limit",
    )


def _normalize_tool_manager_categories_limit(raw_limit: Any) -> int:
    return _parse_positive_int(
        raw_limit,
        default=TOOL_MANAGER_DEFAULT_CATEGORIES_LIMIT,
        minimum=1,
        maximum=TOOL_MANAGER_MAX_CATEGORIES_LIMIT,
        field="limit",
    )


def _normalize_tool_manager_cursor(raw_cursor: Any) -> int:
    return _parse_positive_int(
        raw_cursor,
        default=0,
        minimum=0,
        maximum=TOOL_MANAGER_MAX_CURSOR,
        field="cursor",
    )


def _suggest_tool_manager_tool_name(tool_name: Any) -> list[str]:
    requested = str(tool_name or "").strip()
    if not requested:
        return []

    candidates: set[str] = set()
    try:
        from kait_os_main.tools.lazy_tool_registry import lazy_registry

        metadata_registry = getattr(lazy_registry, "metadata_registry", {}) or {}
        categories = getattr(lazy_registry, "categories", {}) or {}
        from kait_os_main.tools.tool_visibility import is_public_tool_metadata

        candidates.update(
            str(name).strip()
            for name, metadata in metadata_registry.items()
            if str(name).strip() and is_public_tool_metadata(metadata)
        )
        for names in categories.values():
            if isinstance(names, (list, tuple, set)):
                candidates.update(
                    str(name).strip()
                    for name in names
                    if str(name).strip()
                    and is_public_tool_metadata(metadata_registry.get(str(name).strip()))
                )
    except Exception:
        return []

    return difflib.get_close_matches(requested, sorted(candidates), n=3, cutoff=0.6)


def _normalize_tool_name_targets(params: dict[str, Any]) -> list[str]:
    names: list[str] = []

    def _append(raw_name: Any) -> None:
        name = str(raw_name or "").strip()
        if name and name not in names:
            names.append(name)

    _append(params.get("tool_name"))
    raw_tool_names = params.get("tool_names")
    if isinstance(raw_tool_names, list):
        for raw_name in raw_tool_names:
            _append(raw_name)
    return names


def _has_explicit_tool_names_batch(params: dict[str, Any]) -> bool:
    return "tool_names" in params and isinstance(params.get("tool_names"), list)


def _tool_manager_success_envelope(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "success": True,
        "data": data,
        "meta": {"duration_ms": 0, "truncated": False, "warnings": []},
    }


def _with_tool_name_mismatch_hint(envelope: dict[str, Any] | Any, *, tool_name: Any) -> dict[str, Any] | Any:
    if not isinstance(envelope, dict):
        return envelope
    if envelope.get("success") is True:
        return envelope
    if envelope.get("error_code") != TS_TOOL_NOT_FOUND:
        return envelope

    suggestions = _suggest_tool_manager_tool_name(tool_name)
    if not suggestions:
        return envelope

    suggestion_hint = f"Did you mean: {', '.join(suggestions)}"
    error_message = str(envelope.get("error_message") or envelope.get("error") or "Tool not found").strip()
    if suggestion_hint not in error_message:
        error_message = f"{error_message}. {suggestion_hint}"

    updated = dict(envelope)
    updated["error_message"] = error_message
    if "error" in updated and isinstance(updated.get("error"), str):
        updated["error"] = error_message

    data = updated.get("data")
    if not isinstance(data, dict):
        data = {} if data is None else {"value": data}
    data.setdefault("tool_name", str(tool_name or "").strip())
    data["suggestions"] = suggestions
    data["suggestion_available"] = True
    data["suggestion_hint"] = suggestion_hint
    updated["data"] = data
    return updated


def _build_tool_manager_batch_response(
    *,
    action: str,
    tool_names: list[str],
    operation_results: list[dict[str, Any]],
) -> dict[str, Any]:
    changed_count = 0
    unchanged_count = 0
    failed_count = 0
    items: list[dict[str, Any]] = []

    for requested_tool_name, env in zip(tool_names, operation_results, strict=False):
        env = _with_tool_name_mismatch_hint(env, tool_name=requested_tool_name)
        ok, data, error_code, error_message = unwrap_toolsmith_data(env if isinstance(env, dict) else {})
        data = data if isinstance(data, dict) else {}

        item: dict[str, Any] = {
            "tool_name": requested_tool_name,
            "ok": bool(ok),
            "changed": False,
        }
        for key in (
            "resolved_tool_name",
            "requested_tool_name",
            "processor_id",
            "result_code",
            "suggestions",
            "suggestion_hint",
        ):
            if key in data:
                item[key] = data[key]

        if ok:
            if action == "bind":
                already = bool(data.get("already_bound"))
                item["changed"] = not already
                item["status"] = "already_bound" if already else "bound"
            else:
                already = bool(data.get("already_unbound"))
                item["changed"] = not already
                item["status"] = "already_unbound" if already else "unbound"
            if item["changed"]:
                changed_count += 1
            else:
                unchanged_count += 1
        else:
            failed_count += 1
            item["status"] = "failed"
            item["error_code"] = error_code
            item["error_message"] = error_message

        items.append({key: value for key, value in item.items() if value is not None})

    return _tool_manager_success_envelope(
        {
            "operation": action,
            "batch_success": failed_count == 0,
            "count": len(items),
            "changed_count": changed_count,
            "unchanged_count": unchanged_count,
            "failed_count": failed_count,
            "items": items,
        }
    )


def _validation_error(message: str, *, field: str, expected: str, received: Any, hint: str) -> dict[str, Any]:
    return {
        "error": message,
        "error_code": TS_VALIDATION_FAILED,
        "error_detail": {
            "field": field,
            "expected": expected,
            "received": received,
            "hint": hint,
        },
    }


def _validate_tool_manager_action_params(action: str, params: dict[str, Any]) -> dict[str, Any] | None:
    tool_name = str(params.get("tool_name") or "").strip()
    tool_names = params.get("tool_names")
    tool_id = str(params.get("tool_id") or "").strip()

    if action == "info" and not tool_name:
        return _validation_error(
            "tool_name is required for info action",
            field="tool_name",
            expected="non-empty string",
            received=params.get("tool_name"),
            hint="info 액션에서는 tool_name을 반드시 지정하세요.",
        )

    if action in {"bind", "unbind"}:
        if "tool_names" in params and not isinstance(tool_names, list):
            return _validation_error(
                "tool_names must be an array of strings",
                field="tool_names",
                expected="array[string]",
                received=params.get("tool_names"),
                hint=f"{action} 액션에서 여러 도구를 처리하려면 tool_names 배열을 사용하세요.",
            )
        target_names = _normalize_tool_name_targets(params)
        if not target_names:
            return _validation_error(
                f"tool_name or non-empty tool_names is required for {action} action",
                field="tool_name|tool_names",
                expected="tool_name(string) or tool_names(non-empty array[string])",
                received={"tool_name": params.get("tool_name"), "tool_names": params.get("tool_names")},
                hint=f"{action} 액션에서는 tool_name 또는 tool_names를 지정하세요.",
            )
        if len(target_names) > _TOOL_MANAGER_MAX_BATCH_TARGETS:
            return _validation_error(
                f"too many tool_names for {action} action",
                field="tool_names",
                expected=f"at most {_TOOL_MANAGER_MAX_BATCH_TARGETS} tool names",
                received=len(target_names),
                hint=f"한 번의 {action} batch는 최대 {_TOOL_MANAGER_MAX_BATCH_TARGETS}개까지 처리합니다.",
            )

    if action == "delete" and bool(tool_name) == bool(tool_id):
        return _validation_error(
            "exactly one of tool_name or tool_id is required for delete action",
            field="tool_name|tool_id",
            expected="exactly one non-empty string",
            received={"tool_name": params.get("tool_name"), "tool_id": params.get("tool_id")},
            hint="delete 액션에서는 tool_name과 tool_id 중 정확히 하나만 지정하세요.",
        )

    if action == "check_env":
        has_tool_name = bool(tool_name)
        has_tool_names = isinstance(tool_names, list) and any(str(item).strip() for item in tool_names)
        if not has_tool_name and not has_tool_names:
            return _validation_error(
                "tool_name or non-empty tool_names is required for check_env action",
                field="tool_name|tool_names",
                expected="tool_name(string) or tool_names(non-empty array[string])",
                received={"tool_name": params.get("tool_name"), "tool_names": params.get("tool_names")},
                hint="check_env 액션에서는 tool_name 또는 tool_names를 지정하세요.",
            )

    return None


def _collect_tool_manager_unsupported_fields(action: str, params: dict[str, Any]) -> list[str]:
    allowed = set(_TOOL_MANAGER_SHARED_KEYS)
    allowed.update(_TOOL_MANAGER_ACTION_KEYS.get(action, frozenset()))
    return sorted(str(key) for key in params.keys() if key not in allowed)


def _unsupported_action_fields_error(action: str, unsupported_fields: list[str]) -> dict[str, Any]:
    allowed = sorted(set(_TOOL_MANAGER_SHARED_KEYS) | set(_TOOL_MANAGER_ACTION_KEYS.get(action, frozenset())))
    return {
        "error": f"unsupported arguments for tool_manager action '{action}': {', '.join(unsupported_fields)}",
        "error_code": TS_VALIDATION_FAILED,
        "error_detail": {
            "field": "action_arguments",
            "expected": f"allowed fields for action '{action}'",
            "received": unsupported_fields,
            "allowed_fields": allowed,
            "hint": "Send only fields owned by the selected action.",
        },
        "unsupported_fields": unsupported_fields,
        "allowed_fields": allowed,
    }


def _validate_delete_target_policy(tool_name: str) -> dict[str, Any] | None:
    if not tool_name:
        return None
    try:
        from kait_os_main.tools.lazy_tool_registry import lazy_registry

        if lazy_registry.resolve_tool_name(tool_name):
            return _validation_error(
                "system tools cannot be deleted",
                field="tool_name",
                expected="user-defined tool name",
                received=tool_name,
                hint="delete 액션에서는 사용자 생성 도구만 삭제할 수 있습니다.",
            )
    except Exception:
        return None
    return None


@toolsmith_public_handler(default_error_code=TS_INTERNAL_ERROR)
async def handle_tool_manager(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    params = dict(params or {})
    context = context if isinstance(context, dict) else {}
    from .binding import bind_tool_to_processor, get_processor_tools, unbind_tool_from_processor
    from .creation import delete_user_tool
    from .discovery import (
        check_env_available,
        get_tool_info,
        list_tool_categories,
        list_tool_tree,
        list_tools,
        list_user_env_keys,
    )

    action = _normalize_action(params.get("action"))
    if action not in _TOOL_MANAGER_ACTIONS:
        return {
            "error": (
                "action must be one of "
                "list|categories|tree|info|bind|unbind|delete|check_env|env_keys|processor_tools"
            ),
            "error_code": TS_VALIDATION_FAILED,
            "allowed_actions": list(_TOOL_MANAGER_ACTIONS),
        }
    unsupported_fields = _collect_tool_manager_unsupported_fields(action, params)
    if unsupported_fields:
        return _unsupported_action_fields_error(action, unsupported_fields)
    validation_error = _validate_tool_manager_action_params(action, params)
    if validation_error is not None:
        return validation_error

    config, policy_error = await enforce_tool_manager_action_policy(
        action=action,
        params=params,
        context=context,
    )
    if policy_error is not None:
        return policy_error
    context = dict(context)
    context["_tool_manager_policy_already_enforced"] = True
    params = apply_tool_manager_request_policy(action=action, params=params, config=config)

    if action in {"bind", "unbind"}:
        target_category_error = await _validate_tool_target_category_policy(
            tool_names=_normalize_tool_name_targets(params),
            context=context,
            config=config,
        )
        if target_category_error is not None:
            return target_category_error

    if action == "list":
        payload = _pick(
            params,
            (
                "scope",
                "category",
                "query",
                "search_in",
                "limit",
                "include_inputs",
                "include_env_keys",
                "profile",
                "group",
                "include_inactive",
                "include_definition",
                "advanced_mode",
                "processor_id",
            ),
        )
        if "scope" not in payload:
            payload["scope"] = "all"
        if "include_env_keys" not in payload:
            payload["include_env_keys"] = False
        payload["limit"] = _normalize_tool_manager_list_limit(params.get("limit"))
        env = await list_tools(payload, context)
        env = await _apply_tool_manager_envelope_policy(env, action=action, context=context, config=config)
        return with_action(env, action)

    if action == "categories":
        payload = _pick(params, ("include_tool_count", "limit", "cursor"))
        payload["limit"] = _normalize_tool_manager_categories_limit(params.get("limit"))
        payload["cursor"] = _normalize_tool_manager_cursor(params.get("cursor"))
        env = await list_tool_categories(payload, context)
        env = await _apply_tool_manager_envelope_policy(env, action=action, context=context, config=config)
        return with_action(env, action)

    if action == "tree":
        payload = _pick(
            params,
            ("scope", "category", "profile", "group", "limit", "include_inactive", "advanced_mode"),
        )
        if "scope" not in payload:
            payload["scope"] = "all"
        payload["limit"] = _normalize_tool_manager_list_limit(params.get("limit"))
        env = await list_tool_tree(payload, context)
        env = await _apply_tool_manager_envelope_policy(env, action=action, context=context, config=config)
        return with_action(env, action)

    if action == "info":
        payload = _pick(params, ("tool_name", "include_implementation"))
        env = await get_tool_info(payload, context)
        env = _with_tool_name_mismatch_hint(env, tool_name=payload.get("tool_name"))
        env = await _apply_tool_manager_envelope_policy(env, action=action, context=context, config=config)
        return with_action(env, action)

    if action == "bind":
        tool_names = _normalize_tool_name_targets(params)
        if _has_explicit_tool_names_batch(params):
            operation_results = []
            for tool_name in tool_names:
                payload = {"tool_name": tool_name}
                if params.get("processor_id"):
                    payload["processor_id"] = params["processor_id"]
                operation_results.append(await bind_tool_to_processor(payload, context))
            env = _build_tool_manager_batch_response(
                action=action,
                tool_names=tool_names,
                operation_results=operation_results,
            )
            return with_action(env, action)

        payload = _pick(params, ("tool_name", "processor_id"))
        env = await bind_tool_to_processor(payload, context)
        env = _with_tool_name_mismatch_hint(env, tool_name=payload.get("tool_name"))
        return with_action(env, action)

    if action == "unbind":
        tool_names = _normalize_tool_name_targets(params)
        if _has_explicit_tool_names_batch(params):
            operation_results = []
            for tool_name in tool_names:
                payload = {"tool_name": tool_name}
                if params.get("processor_id"):
                    payload["processor_id"] = params["processor_id"]
                operation_results.append(await unbind_tool_from_processor(payload, context))
            env = _build_tool_manager_batch_response(
                action=action,
                tool_names=tool_names,
                operation_results=operation_results,
            )
            return with_action(env, action)

        payload = _pick(params, ("tool_name", "processor_id"))
        env = await unbind_tool_from_processor(payload, context)
        env = _with_tool_name_mismatch_hint(env, tool_name=payload.get("tool_name"))
        return with_action(env, action)

    if action == "delete":
        policy_error = _validate_delete_target_policy(str(params.get("tool_name") or "").strip())
        if policy_error is not None:
            return policy_error
        payload = _pick(params, ("tool_name", "tool_id"))
        env = await delete_user_tool(payload, context)
        return with_action(env, action)

    if action == "check_env":
        payload = _pick(params, ("tool_name", "tool_names", "runtime_auth_probe"))
        env = await check_env_available(payload, context)
        env = await _apply_tool_manager_envelope_policy(env, action=action, context=context, config=config)
        return with_action(env, action)

    if action == "env_keys":
        payload = _pick(params, ("category",))
        env = await list_user_env_keys(payload, context)
        env = await _apply_tool_manager_envelope_policy(env, action=action, context=context, config=config)
        return with_action(env, action)

    payload = _pick(params, ("processor_id", "include_info", "profile", "advanced_mode"))
    env = await get_processor_tools(payload, context)
    return with_action(env, action)


__all__ = ["handle_tool_manager"]
