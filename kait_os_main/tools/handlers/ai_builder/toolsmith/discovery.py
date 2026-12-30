"""
Toolsmith Discovery - 도구 발견 및 탐색 모듈

시스템 도구 카테고리 조회, 카테고리 내 도구 검색, 도구 상세 정보 조회,
사용자 환경변수 키 조회 기능을 제공합니다.

에이전트가 필요한 도구를 스스로 찾고 사용 가능 여부를 판단할 수 있도록 지원합니다.

사용 흐름 예시:
1. list_tool_categories() → 카테고리 목록 확인
2. list_tools(scope="system", category="search") → 검색 관련 도구 확인
3. check_env_available(tool_name="serper_search") → 사용 가능 여부 확인
4. bind_tool_to_processor(tool_name="serper_search") → 도구 바인딩
"""

import asyncio
import json
import logging
import os
import re
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx

from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.core.runtime import service_ports
from kait_os_main.core.system import path_provider as app_paths
from kait_os_main.tools.utcp_locator import resolve_utcp_category_dir
from kait_os_main.utils.text_truncation import truncate_text_middle

from .apply_contract import build_apply_usage_hints
from .contracts import (
    TS_DB_UNAVAILABLE,
    TS_INTERNAL_ERROR,
    TS_TOOL_NOT_FOUND,
    TS_VALIDATION_FAILED,
    toolsmith_public_handler,
    unwrap_toolsmith_data,
)
from .shared_context import get_context_with_fallback
from .tool_manager_policy import (
    TOOL_MANAGER_DEFAULT_LIST_LIMIT,
    TOOL_MANAGER_MAX_LIST_LIMIT,
    apply_tool_rows_policy,
    apply_tool_manager_request_policy,
    category_allowed_by_prefixes,
    enforce_tool_manager_action_policy,
    redact_env_payload,
)

logger = logging.getLogger(__name__)
_SEARCH_IN_ALLOWED: frozenset[str] = frozenset({"name", "description", "category"})
_SEARCH_IN_DEFAULT: tuple[str, ...] = ("name", "description")
_ENV_KEY_FILE_CACHE: dict[str, tuple[float, tuple[str, ...]]] = {}
_TOOL_CATEGORY_DEFAULT_LIMIT = 20
_TOOL_CATEGORY_MAX_LIMIT = 200
_TOOL_CATEGORY_MAX_CURSOR = 1_000_000
_TOOL_LIST_INTERNAL_FETCH_LIMIT = 1_000_000


def _get_categories_dir() -> Path:
    """UTCP 카테고리 디렉토리 경로 반환"""
    base_dir = app_paths.get_package_root()
    return base_dir / "utcp" / "categories"


def _load_category_info(category_path: Path) -> dict[str, Any] | None:
    """category.json 파일에서 카테고리 정보 로드"""
    category_json = category_path / "category.json"
    if category_json.exists():
        try:
            with open(category_json, encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.debug(f"Failed to load category.json from {category_path}: {e}")
    return None


def _extract_env_patterns(obj: Any, env_keys: set[str]):
    """재귀적으로 ${env.XXX} 패턴 추출"""
    pattern = r"\$\{env\.([A-Z_][A-Z0-9_]*)\}"

    if isinstance(obj, str):
        matches = re.findall(pattern, obj)
        env_keys.update(matches)
    elif isinstance(obj, dict):
        for value in obj.values():
            _extract_env_patterns(value, env_keys)
    elif isinstance(obj, list):
        for item in obj:
            _extract_env_patterns(item, env_keys)


def _normalize_env_key_list(raw_value: Any) -> list[str]:
    if not isinstance(raw_value, list):
        return []

    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_value:
        if not isinstance(item, str):
            continue
        key = item.strip()
        if key and key not in seen:
            seen.add(key)
            normalized.append(key)
    return normalized


def _normalize_required_env_by_action(raw_value: Any) -> dict[str, list[str]]:
    if not isinstance(raw_value, dict):
        return {}

    normalized: dict[str, list[str]] = {}
    for raw_action, raw_keys in raw_value.items():
        action = str(raw_action or "").strip()
        if not action:
            continue
        keys = _normalize_env_key_list(raw_keys)
        if keys:
            normalized[action] = keys
    return normalized


def _normalize_accepted_legacy_env_fallbacks_by_action(
    raw_value: Any,
) -> dict[str, dict[str, list[str]]]:
    if not isinstance(raw_value, dict):
        return {}

    normalized: dict[str, dict[str, list[str]]] = {}
    for raw_action, raw_mapping in raw_value.items():
        action = str(raw_action or "").strip()
        if not action or not isinstance(raw_mapping, dict):
            continue
        action_mapping: dict[str, list[str]] = {}
        for raw_primary, raw_fallbacks in raw_mapping.items():
            primary = str(raw_primary or "").strip()
            fallbacks = _normalize_env_key_list(raw_fallbacks)
            if primary and fallbacks:
                action_mapping[primary] = fallbacks
        if action_mapping:
            normalized[action] = action_mapping
    return normalized


def _extract_declared_actions(inputs_schema: Any, required_env_by_action: dict[str, list[str]]) -> list[str]:
    declared_actions: list[str] = []
    seen: set[str] = set()

    def _add_action(raw_value: Any) -> None:
        if not isinstance(raw_value, str):
            return
        action = raw_value.strip()
        if action and action not in seen:
            seen.add(action)
            declared_actions.append(action)

    if isinstance(inputs_schema, dict):
        properties = inputs_schema.get("properties")
        if isinstance(properties, dict):
            action_schema = properties.get("action")
            if isinstance(action_schema, dict):
                for item in action_schema.get("enum", []):
                    _add_action(item)
                _add_action(action_schema.get("const"))

        branches = inputs_schema.get("oneOf")
        if isinstance(branches, list):
            for branch in branches:
                if not isinstance(branch, dict):
                    continue
                branch_properties = branch.get("properties")
                if not isinstance(branch_properties, dict):
                    continue
                action_schema = branch_properties.get("action")
                if isinstance(action_schema, dict):
                    for item in action_schema.get("enum", []):
                        _add_action(item)
                    _add_action(action_schema.get("const"))

    for action in required_env_by_action:
        _add_action(action)

    return declared_actions


def _build_action_scoped_usability_payload(
    *,
    required_env_keys: list[str],
    required_env_by_action: dict[str, list[str]],
    accepted_legacy_env_fallbacks_by_action: dict[str, dict[str, list[str]]] | None = None,
    declared_actions: list[str],
    available_env_keys: set[str],
) -> dict[str, Any] | None:
    if not required_env_by_action:
        return None

    accepted_fallbacks = accepted_legacy_env_fallbacks_by_action or {}
    required_set = set(required_env_keys)
    action_scoped_keys = {key for keys in required_env_by_action.values() for key in keys}
    global_required_keys = required_set - action_scoped_keys
    actions = list(declared_actions) if declared_actions else list(required_env_by_action.keys())
    accepted_fallback_keys = {
        fallback
        for action_mapping in accepted_fallbacks.values()
        for fallbacks in action_mapping.values()
        for fallback in fallbacks
    }
    available_required_keys = sorted((required_set | accepted_fallback_keys) & available_env_keys)
    missing_global_keys = sorted(global_required_keys - available_env_keys)

    usable_actions: list[str] = []
    blocked_actions: list[str] = []
    missing_env_keys_by_action: dict[str, list[str]] = {}

    for action in actions:
        action_required_keys = global_required_keys | set(required_env_by_action.get(action, []))
        action_fallbacks = accepted_fallbacks.get(action, {})
        action_missing_keys = sorted(
            key
            for key in action_required_keys
            if key not in available_env_keys
            and not any(fallback in available_env_keys for fallback in action_fallbacks.get(key, []))
        )
        if action_missing_keys:
            blocked_actions.append(action)
            missing_env_keys_by_action[action] = action_missing_keys
        else:
            usable_actions.append(action)

    if blocked_actions and usable_actions:
        status = "partially_usable"
        is_usable = True
        missing_env_keys = missing_global_keys
    elif blocked_actions:
        status = "env_missing"
        is_usable = False
        missing_env_keys = sorted(required_set - available_env_keys)
    else:
        status = "usable"
        is_usable = True
        missing_env_keys = missing_global_keys

    return {
        "is_usable": is_usable,
        "available_env_keys": available_required_keys,
        "missing_env_keys": missing_env_keys,
        "status": status,
        "usable_actions": usable_actions,
        "blocked_actions": blocked_actions,
        "missing_env_keys_by_action": missing_env_keys_by_action,
    }


def _parse_tool_category_limit(value: Any) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(value)
    except Exception:
        parsed = _TOOL_CATEGORY_DEFAULT_LIMIT
    return max(1, min(_TOOL_CATEGORY_MAX_LIMIT, parsed))


def _parse_tool_category_cursor(value: Any) -> int:
    try:
        parsed = int(value)
    except Exception:
        parsed = 0
    return max(0, min(_TOOL_CATEGORY_MAX_CURSOR, parsed))


def _extract_env_keys_from_file(file_path: str | None) -> list[str]:
    """도구 정의 파일에서 필요한 환경변수 키 추출"""
    if not file_path:
        return []

    normalized_path = os.path.abspath(file_path)
    try:
        stat = os.stat(normalized_path)
    except OSError:
        return []

    cached = _ENV_KEY_FILE_CACHE.get(normalized_path)
    if cached and cached[0] == stat.st_mtime:
        return list(cached[1])

    try:
        with open(normalized_path, encoding="utf-8") as f:
            data = json.load(f)

        env_keys: set[str] = set()

        declared_env_keys = data.get("env_keys")
        if isinstance(declared_env_keys, list):
            for item in declared_env_keys:
                if isinstance(item, str):
                    key = item.strip()
                    if key:
                        env_keys.add(key)

        provider = data.get("tool_provider", {})
        _extract_env_patterns(provider, env_keys)

        inputs = data.get("inputs", {})
        _extract_env_patterns(inputs, env_keys)

        sorted_env_keys = tuple(sorted(key for key in env_keys if isinstance(key, str) and key))
        _ENV_KEY_FILE_CACHE[normalized_path] = (stat.st_mtime, sorted_env_keys)
        return list(sorted_env_keys)

    except Exception:
        _ENV_KEY_FILE_CACHE[normalized_path] = (stat.st_mtime, tuple())
        return []


def _extract_tool_group(file_path: str | None, category: str) -> str | None:
    """도구 정의 파일 경로에서 카테고리 내부 그룹(core/sub 등) 추출"""
    if not file_path:
        return None

    try:
        categories_dir = _get_categories_dir().resolve()
        category_root = (categories_dir / category).resolve()
        file_obj = Path(file_path).resolve()
        rel = file_obj.relative_to(category_root)
        if len(rel.parts) >= 2:
            return str(rel.parts[0]).strip()
    except Exception:
        return None

    return None


def _build_provider_summary(provider: dict[str, Any]) -> dict[str, Any]:
    provider_type = str(provider.get("provider_type", "native")).strip() or "native"
    summary: dict[str, Any] = {"provider_type": provider_type}

    if provider_type == "http":
        summary["method"] = provider.get("http_method") or provider.get("method") or "GET"
        summary["url_template"] = provider.get("url_template") or provider.get("url")
    elif provider_type == "native":
        implementation = provider.get("implementation", {})
        if isinstance(implementation, dict):
            summary["implementation_type"] = implementation.get("type", "python")
        if provider.get("handler"):
            summary["handler"] = provider.get("handler")
        if provider.get("module"):
            summary["module"] = provider.get("module")
        if provider.get("function"):
            summary["function"] = provider.get("function")
    elif provider_type == "llm":
        summary["model"] = provider.get("model")
        if provider.get("temperature") is not None:
            summary["temperature"] = provider.get("temperature")
    elif provider_type == "cli":
        summary["command_name"] = provider.get("command_name")
        summary["param_style"] = provider.get("param_style")
    elif provider_type == "terminal":
        summary["actions"] = ["spawn", "send", "send_key", "read", "close", "list", "resize", "export_buffer"]
    elif provider_type == "graphql":
        summary["url"] = provider.get("url")
        summary["query"] = provider.get("query")
    elif provider_type == "grpc":
        summary["host"] = provider.get("host")
        summary["service"] = provider.get("service")
        summary["method"] = provider.get("method")
    elif provider_type == "mcp":
        summary["server_name"] = provider.get("server_name")
        summary["tool_name"] = provider.get("tool_name")
    elif provider_type == "websocket":
        summary["url"] = provider.get("url")
    elif provider_type in {"tcp", "udp"}:
        summary["host"] = provider.get("host")
        summary["port"] = provider.get("port")

    return summary


def _parse_limit(raw_limit: Any, *, default: int = 100, max_limit: int = 500) -> int:
    try:
        value = int(raw_limit)
    except (TypeError, ValueError):
        value = default
    value = max(1, value)
    return min(value, max_limit)


def _normalize_search_in(raw_value: Any) -> tuple[str, ...]:
    if isinstance(raw_value, str):
        candidates = [part.strip().lower() for part in re.split(r"[,/|]+", raw_value) if part.strip()]
    elif isinstance(raw_value, list):
        candidates = [str(part).strip().lower() for part in raw_value if str(part).strip()]
    else:
        return _SEARCH_IN_DEFAULT

    normalized: list[str] = []
    for candidate in candidates:
        if candidate in _SEARCH_IN_ALLOWED and candidate not in normalized:
            normalized.append(candidate)
    return tuple(normalized) if normalized else _SEARCH_IN_DEFAULT


def _canonicalize_category(value: str | None) -> str:
    """카테고리 비교를 위한 canonical key (/ 구분) 생성"""
    if not isinstance(value, str):
        return ""
    normalized = value.strip().lower()
    if not normalized:
        return ""
    parts = [part for part in re.split(r"[/.]+", normalized) if part]
    return "/".join(parts)


def _category_matches(candidate: str | None, requested: str | None, *, include_descendants: bool = True) -> bool:
    requested_key = _canonicalize_category(requested)
    if not requested_key:
        return True

    candidate_key = _canonicalize_category(candidate)
    if not candidate_key:
        return False
    if candidate_key == requested_key:
        return True
    return include_descendants and candidate_key.startswith(f"{requested_key}/")


def _is_toolsmith_category(value: str | None) -> bool:
    """toolsmith 카테고리 경로를 접두 경로에 무관하게 판별."""
    category_key = _canonicalize_category(value)
    if not category_key:
        return False
    return category_key == "toolsmith" or category_key.endswith("/toolsmith")


def _collect_system_categories(lazy_registry) -> list[str]:

    from kait_os_main.tools.tool_visibility import is_public_tool_metadata
    categories: set[str] = set()

    for metadata in lazy_registry.metadata_registry.values():

        if not is_public_tool_metadata(metadata):
            continue
        category_key = _canonicalize_category(getattr(metadata, "category", None))
        if category_key:
            categories.add(category_key)

    for category in lazy_registry.categories.keys():
        category_key = _canonicalize_category(category)
        if category_key:
            categories.add(category_key)

    return sorted(categories)


def _score_match(
    name: str,
    description: str,
    query: str,
    *,
    category: str = "",
    search_in: tuple[str, ...] = _SEARCH_IN_DEFAULT,
) -> tuple[int, str] | None:
    if not query:
        return 10, "all"

    name_lower = name.lower()
    description_lower = description.lower()
    category_lower = category.lower()
    query_lower = query.lower()
    scopes = set(search_in) or set(_SEARCH_IN_DEFAULT)

    if "name" in scopes and name_lower == query_lower:
        return 0, "exact_name"
    if "name" in scopes and name_lower.startswith(query_lower):
        return 1, "prefix"
    if "name" in scopes and query_lower in name_lower:
        return 2, "name"
    if "description" in scopes and query_lower in description_lower:
        return 3, "description"
    if "category" in scopes and query_lower in category_lower:
        return 4, "category"
    return None


def _strip_rank(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: value for key, value in item.items() if key != "_rank"} for item in items]


def _extract_env_keys_from_definition(definition: dict[str, Any]) -> list[str]:
    env_keys: set[str] = set()
    if not isinstance(definition, dict):
        return []

    declared_keys = definition.get("env_keys")
    if isinstance(declared_keys, list):
        env_keys.update(str(item) for item in declared_keys if isinstance(item, str))

    _extract_env_patterns(definition.get("tool_provider", {}), env_keys)
    _extract_env_patterns(definition.get("inputs", {}), env_keys)
    return sorted(key for key in env_keys if key)


def _build_category_profile_context(
    *,
    category_info: dict[str, Any] | None,
    requested_profile: str,
    requested_group: str,
) -> dict[str, Any]:
    available_profiles: list[str] = []
    profile_tools: list[str] = []
    tool_tiers: dict[str, str] = {}
    default_profile = "full"
    explicit_profile = bool(requested_profile)
    normalized_profile = requested_profile

    if isinstance(category_info, dict):
        raw_tiers = category_info.get("tool_tiers")
        if isinstance(raw_tiers, dict):
            tool_tiers = {str(key): str(value) for key, value in raw_tiers.items()}

        raw_profiles = category_info.get("profiles")
        if isinstance(raw_profiles, dict):
            if normalized_profile == "core" and "agent_minimal" in raw_profiles:
                normalized_profile = "agent_minimal"
            elif normalized_profile == "full" and "agent_extended" in raw_profiles:
                normalized_profile = "agent_extended"

            available_profiles = sorted(raw_profiles.keys())
            if "agent_minimal" in raw_profiles:
                default_profile = "agent_minimal"
            elif "core" in raw_profiles:
                default_profile = "core"
            elif "agent_extended" in raw_profiles:
                default_profile = "agent_extended"
            elif "full" in raw_profiles:
                default_profile = "full"
            elif available_profiles:
                default_profile = available_profiles[0]

            if not normalized_profile:
                if requested_group and "agent_extended" in raw_profiles:
                    normalized_profile = "agent_extended"
                elif requested_group and "full" in raw_profiles:
                    normalized_profile = "full"
                else:
                    normalized_profile = default_profile

            profile_obj = raw_profiles.get(normalized_profile)
            if profile_obj is None and normalized_profile:
                return {
                    "error": f"Unsupported profile '{normalized_profile}'",
                    "available_profiles": available_profiles,
                }
            if isinstance(profile_obj, dict):
                raw_tools = profile_obj.get("tools", [])
                if isinstance(raw_tools, list):
                    profile_tools = [str(name) for name in raw_tools if isinstance(name, str) and name.strip()]

    if not normalized_profile:
        if requested_group and not explicit_profile and "agent_extended" in available_profiles:
            normalized_profile = "agent_extended"
        elif requested_group and not explicit_profile and "full" in available_profiles:
            normalized_profile = "full"
        else:
            normalized_profile = default_profile

    return {
        "available_profiles": available_profiles,
        "profile_tools": profile_tools,
        "tool_tiers": tool_tiers,
        "profile": normalized_profile,
    }


def _list_system_tools_by_category(
    *,
    category: str,
    include_inputs: bool,
    include_env_keys: bool,
    requested_profile: str,
    requested_group: str,
    query: str,
    limit: int,
    search_in: tuple[str, ...],
) -> dict[str, Any]:
    from kait_os_main.tools.lazy_tool_registry import lazy_registry

    normalized_category = _canonicalize_category(category)
    if not normalized_category:
        return {"category": category, "error": "category is required"}

    categories_dir = _get_categories_dir()
    category_dir = resolve_utcp_category_dir(normalized_category, categories_root=categories_dir)
    category_info = _load_category_info(category_dir) if category_dir is not None else None
    profile_ctx = _build_category_profile_context(
        category_info=category_info,
        requested_profile=requested_profile,
        requested_group=requested_group,
    )
    if profile_ctx.get("error"):
        return {
            "category": normalized_category,
            "error": profile_ctx["error"],
            "available_profiles": profile_ctx.get("available_profiles", []),
        }

    from kait_os_main.tools.tool_visibility import is_public_tool_metadata

    tool_names = [
        name
        for name, metadata in lazy_registry.metadata_registry.items()
        if is_public_tool_metadata(metadata)
        and _category_matches(getattr(metadata, "category", None), normalized_category, include_descendants=True)
    ]

    if not tool_names:
        # Backward-compat fallback: deprecated category index만 있는 경우 보완
        for cat_key, names in lazy_registry.categories.items():
            if _category_matches(cat_key, normalized_category, include_descendants=True):
                tool_names.extend(names)

    if not tool_names:
        return {
            "category": normalized_category,
            "error": f"Category '{normalized_category}' not found or empty",
            "available_categories": _collect_system_categories(lazy_registry)[:20],
        }

    profile_tools = profile_ctx.get("profile_tools", [])
    selected_names: list[str]
    tool_name_set = set(tool_names)
    if profile_tools:
        ordered = [name for name in profile_tools if name in tool_name_set]
        if profile_ctx.get("profile") in {"full", "agent_extended"}:
            selected_names = ordered + sorted(tool_name_set - set(ordered))
        else:
            selected_names = ordered
    else:
        selected_names = sorted(tool_name_set)

    all_groups: set[str] = set()
    ranked_items: list[dict[str, Any]] = []
    query_text = query.strip().lower()

    for tool_name in selected_names:
        metadata = lazy_registry.metadata_registry.get(tool_name)
        if not metadata:
            continue

        description = metadata.description or "No description available"
        item: dict[str, Any] = {
            "name": metadata.name,
            "description": description,
            "category": metadata.category or normalized_category,
            "source": "system",
        }

        group = _extract_tool_group(metadata.file_path, normalized_category)
        if group:
            all_groups.add(group)
            if requested_group and requested_group != group.lower():
                continue
            item["group"] = group
        elif requested_group:
            continue

        tier = profile_ctx.get("tool_tiers", {}).get(metadata.name)
        if tier:
            item["tier"] = tier

        if include_env_keys:
            env_keys = _extract_env_keys_from_file(metadata.file_path)
            if env_keys:
                item["required_env_keys"] = env_keys

        if include_inputs and metadata.inputs:
            item["inputs"] = metadata.inputs

        match = _score_match(
            metadata.name,
            description,
            query_text,
            category=str(item.get("category", "")),
            search_in=search_in,
        )
        if match is None:
            continue
        item["_rank"] = match[0]
        if query_text:
            item["match_type"] = match[1]
        ranked_items.append(item)

    ranked_items.sort(key=lambda row: (row.get("_rank", 10), str(row.get("name", ""))))
    total_matches = len(ranked_items)
    limited = ranked_items[:limit]

    response: dict[str, Any] = {
        "category": normalized_category,
        "tools": _strip_rank(limited),
        "count": len(limited),
        "total_matches": total_matches,
        "profile": profile_ctx.get("profile"),
    }
    available_profiles = profile_ctx.get("available_profiles", [])
    if available_profiles:
        response["available_profiles"] = available_profiles
    if all_groups:
        response["available_groups"] = sorted(all_groups)
    if requested_group:
        response["group"] = requested_group
    return response


def _list_system_tools_global(
    *,
    category_filter: str | None,
    allowed_category_prefixes: tuple[str, ...] = (),
    include_inputs: bool,
    include_env_keys: bool,
    query: str,
    limit: int,
    search_in: tuple[str, ...],
) -> dict[str, Any]:
    from kait_os_main.tools.lazy_tool_registry import lazy_registry

    ranked_items: list[dict[str, Any]] = []

    from kait_os_main.tools.tool_visibility import is_public_tool_metadata
    query_text = query.strip().lower()

    for name, metadata in lazy_registry.metadata_registry.items():
        category_name = str(metadata.category or "")

        if not is_public_tool_metadata(metadata):
            continue
        if category_filter and not _category_matches(category_name, category_filter, include_descendants=True):
            continue
        if (
            not category_filter
            and allowed_category_prefixes
            and not category_allowed_by_prefixes(category_name, list(allowed_category_prefixes))
        ):
            continue

        description = metadata.description or "No description available"
        match = _score_match(
            name,
            description,
            query_text,
            category=category_name,
            search_in=search_in,
        )
        if match is None:
            continue

        item: dict[str, Any] = {
            "name": name,
            "description": description,
            "category": category_name,
            "source": "system",
            "_rank": match[0],
        }
        if query_text:
            item["match_type"] = match[1]
        if include_env_keys:
            env_keys = _extract_env_keys_from_file(metadata.file_path)
            if env_keys:
                item["required_env_keys"] = env_keys
        if include_inputs and metadata.inputs:
            item["inputs"] = metadata.inputs
        ranked_items.append(item)

    ranked_items.sort(key=lambda row: (row.get("_rank", 10), str(row.get("name", ""))))
    total_matches = len(ranked_items)
    limited = ranked_items[:limit]
    return {"tools": _strip_rank(limited), "count": len(limited), "total_matches": total_matches}


async def _list_user_tools_core(
    *,
    context: dict[str, Any] | None,
    category_filter: str | None,
    allowed_category_prefixes: tuple[str, ...] = (),
    include_inactive: bool,
    include_definition: bool,
    include_env_keys: bool,
    query: str,
    limit: int,
    search_in: tuple[str, ...],
) -> dict[str, Any]:
    ctx = get_context_with_fallback(context)
    db = ctx.get("db")
    user_id = ctx.get("user_id")

    if not db:
        return {"error": "Database session not available", "error_code": TS_DB_UNAVAILABLE}
    if not user_id:
        return {"error": "user_id not available in context", "error_code": TS_VALIDATION_FAILED}

    if isinstance(user_id, str):
        try:
            user_id = UUID(user_id)
        except ValueError:
            return {"error": f"Invalid user_id format: {user_id}", "error_code": TS_VALIDATION_FAILED}

    try:
        from kait_os_main.crud.user import get_user_tools

        is_active_filter = None if include_inactive else True
        tools = await get_user_tools(db, user_id, category=category_filter, is_active=is_active_filter)
        ranked_items: list[dict[str, Any]] = []
        query_text = query.strip().lower()

        for tool in tools:
            definition = tool.definition or {}
            description = str(tool.description or "")
            tool_category = str(tool.category or "")
            if (
                not category_filter
                and allowed_category_prefixes
                and not category_allowed_by_prefixes(tool_category, list(allowed_category_prefixes))
            ):
                continue
            match = _score_match(
                str(tool.name or ""),
                description,
                query_text,
                category=tool_category,
                search_in=search_in,
            )
            if match is None:
                continue

            provider = definition.get("tool_provider", {})
            item: dict[str, Any] = {
                "tool_id": str(tool.tool_id),
                "name": tool.name,
                "display_name": tool.display_name,
                "description": description,
                "category": tool.category,
                "provider_type": provider.get("provider_type", "native"),
                "is_active": bool(tool.is_active),
                "created_at": tool.created_at.isoformat() if tool.created_at else None,
                "source": "user",
                "_rank": match[0],
            }
            if query_text:
                item["match_type"] = match[1]
            if include_env_keys:
                env_keys = _extract_env_keys_from_definition(definition)
                if env_keys:
                    item["required_env_keys"] = env_keys
            if include_definition:
                item["definition"] = definition
            ranked_items.append(item)

        ranked_items.sort(key=lambda row: (row.get("_rank", 10), str(row.get("name", ""))))
        total_matches = len(ranked_items)
        limited = ranked_items[:limit]
        return {"tools": _strip_rank(limited), "count": len(limited), "total_matches": total_matches}
    except Exception as exc:
        logger.error(f"[Toolsmith] Failed to list user tools: {exc}", exc_info=True)
        return {"error": "Failed to list user tools due to internal error", "error_code": TS_DB_UNAVAILABLE}


# =============================================================================
# 카테고리 및 도구 발견
# =============================================================================


@toolsmith_public_handler()
async def list_tool_categories(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """
    사용 가능한 모든 도구 카테고리 목록을 조회합니다.

    각 카테고리에는 관련 도구들이 그룹화되어 있습니다.
    카테고리를 먼저 확인한 후, list_tools(scope="system", category=...)로 도구를 조회하세요.

    Args:
        params:
            - include_tool_count: 각 카테고리의 도구 수 포함 여부 (기본: True)

    Returns:
        {
            "categories": [
                {"name": "utility", "display_name": "유틸리티", "description": "범용 유틸리티 도구들", "icon": "🔧", "tool_count": 15},
                {"name": "search", "display_name": "검색", "description": "웹 검색 및 데이터 조회", "icon": "🔍", "tool_count": 5},
                {"name": "filesystem", "display_name": "파일 시스템", "description": "파일 읽기/쓰기/검색", "icon": "📁", "tool_count": 8},
                ...
            ],
            "total_count": 12
        }

    Example:
        # 1단계: 카테고리 확인
        result = await list_tool_categories({})
        # → search 카테고리에 5개 도구 있음 확인

        # 2단계: 검색 카테고리 도구 조회
        result = await list_tools({"scope": "system", "category": "search"})
    """
    params = dict(params or {})
    context = context if isinstance(context, dict) else {}
    config, policy_error = await enforce_tool_manager_action_policy(
        action="categories",
        params=params,
        context=context,
        tool_name="list_tool_categories",
    )
    if policy_error is not None:
        return policy_error
    params = apply_tool_manager_request_policy(action="categories", params=params, config=config)
    include_tool_count = params.get("include_tool_count", True)
    limit = _parse_tool_category_limit(params.get("limit"))
    cursor = _parse_tool_category_cursor(params.get("cursor", 0))
    categories_dir = _get_categories_dir()

    if not categories_dir.exists():
        return {"error": "Categories directory not found", "categories": []}

    try:
        from kait_os_main.tools.lazy_tool_registry import lazy_registry

        category_info_map: dict[str, dict[str, Any]] = {}
        for category_json in categories_dir.rglob("category.json"):
            rel = category_json.parent.relative_to(categories_dir)
            physical_key = _canonicalize_category("/".join(rel.parts))
            info = _load_category_info(category_json.parent)
            logical_key = _canonicalize_category(info.get("name")) if isinstance(info, dict) else ""
            category_key = logical_key or physical_key
            if category_key and isinstance(info, dict):
                category_info_map[category_key] = info

        from kait_os_main.tools.tool_visibility import is_public_tool_metadata

        tool_count_by_category: dict[str, int] = {}
        for metadata in lazy_registry.metadata_registry.values():
            if not is_public_tool_metadata(metadata):
                continue
            category_key = _canonicalize_category(getattr(metadata, "category", None))
            if not category_key:
                continue
            tool_count_by_category[category_key] = tool_count_by_category.get(category_key, 0) + 1

        category_names = sorted(set(category_info_map.keys()) | set(tool_count_by_category.keys()))
        categories: list[dict[str, Any]] = []

        for category_name in category_names:
            category_info = category_info_map.get(category_name)
            display_name_fallback = category_name.split("/")[-1].replace("_", " ").title()
            cat_data = {
                "name": category_name,
                "display_name": category_info.get("display_name", display_name_fallback)
                if isinstance(category_info, dict)
                else display_name_fallback,
                "description": category_info.get("description", "") if isinstance(category_info, dict) else "",
                "icon": category_info.get("icon", "📁") if isinstance(category_info, dict) else "📁",
                "_order": int(category_info.get("order", 9999)) if isinstance(category_info, dict) else 9999,
            }

            if isinstance(category_info, dict):
                profiles = category_info.get("profiles")
                if isinstance(profiles, dict) and profiles:
                    profile_names = sorted(str(key) for key in profiles.keys())
                    cat_data["profiles"] = profile_names
                    if "agent_minimal" in profiles:
                        cat_data["default_profile"] = "agent_minimal"
                    elif "core" in profiles:
                        cat_data["default_profile"] = "core"
                    elif "agent_extended" in profiles:
                        cat_data["default_profile"] = "agent_extended"
                    elif "full" in profiles:
                        cat_data["default_profile"] = "full"
                    elif profile_names:
                        cat_data["default_profile"] = profile_names[0]

            if include_tool_count:
                cat_data["tool_count"] = int(tool_count_by_category.get(category_name, 0))

            categories.append(cat_data)

        categories.sort(key=lambda row: (int(row.get("_order", 9999)), str(row.get("name", ""))))
        for row in categories:
            row.pop("_order", None)

        if getattr(config.discovery, "allowed_category_prefixes", []):
            categories = [
                row
                for row in categories
                if category_allowed_by_prefixes(row.get("name"), config.discovery.allowed_category_prefixes)
            ]

        total_count = len(categories)
        start = min(cursor, total_count)
        if limit is None:
            paged_categories = categories[start:]
            next_cursor = None
        else:
            end = min(total_count, start + limit)
            paged_categories = categories[start:end]
            next_cursor = end if end < total_count else None

        payload = {
            "categories": paged_categories,
            "count": len(paged_categories),
            "total_count": total_count,
            "cursor": start,
            "limit": limit,
            "truncated": next_cursor is not None,
        }
        if next_cursor is not None:
            payload["next_cursor"] = next_cursor
        return payload

    except Exception as e:
        logger.error(f"[Toolsmith] Failed to list categories: {e}")
        return {"error": "Failed to list categories due to internal error", "error_code": TS_INTERNAL_ERROR, "categories": []}


async def _list_tools_core_response(
    params: dict[str, Any],
    context: dict[str, Any] = None,
    *,
    include_limit_diagnostics: bool = False,
    policy_config: Any | None = None,
    policy_action: str = "list",
) -> dict[str, Any]:
    scope = str(params.get("scope", "all")).strip().lower() or "all"
    if scope not in {"all", "system", "user"}:
        return {"error": "scope must be one of all|system|user", "error_code": TS_VALIDATION_FAILED}

    category_filter = str(params.get("category", "")).strip() or None
    system_category_filter = _canonicalize_category(category_filter) or None
    query = str(params.get("query", "")).strip()
    include_inputs = bool(params.get("include_inputs", False))
    include_env_keys = bool(params.get("include_env_keys", True))
    include_definition = bool(params.get("include_definition", False))
    include_inactive = bool(params.get("include_inactive", False))
    requested_profile = str(params.get("profile", "")).strip().lower()
    advanced_mode = bool(params.get("advanced_mode", False))
    requested_group = str(params.get("group", "")).strip().lower()
    search_in = _normalize_search_in(params.get("search_in"))
    allowed_category_prefixes: tuple[str, ...] = tuple(
        str(prefix).strip()
        for prefix in getattr(getattr(policy_config, "discovery", None), "allowed_category_prefixes", [])
        if str(prefix).strip()
    )
    limit = _parse_limit(
        params.get("limit", TOOL_MANAGER_DEFAULT_LIST_LIMIT),
        default=TOOL_MANAGER_DEFAULT_LIST_LIMIT,
        max_limit=TOOL_MANAGER_MAX_LIST_LIMIT,
    )
    effective_profile = requested_profile
    profile_override_warning: str | None = None

    if scope in {"all", "system"} and _is_toolsmith_category(system_category_filter):
        if not effective_profile:
            effective_profile = "full" if advanced_mode else "agent_minimal"
        elif not advanced_mode and effective_profile in {"full", "agent_extended"}:
            profile_override_warning = (
                "advanced_mode=false에서는 toolsmith full/agent_extended 프로파일이 노출되지 않아 agent_minimal로 강등되었습니다."
            )
            effective_profile = "agent_minimal"

    if (effective_profile or requested_group) and not system_category_filter:
        return {
            "error": "profile/group filters require category",
            "error_code": TS_VALIDATION_FAILED,
        }

    if effective_profile or requested_group:
        if scope == "user":
            return {
                "error": "profile/group filters are only available for system scope",
                "error_code": TS_VALIDATION_FAILED,
            }

    response: dict[str, Any] = {"scope": scope}
    combined_tools: list[dict[str, Any]] = []
    source_counts: dict[str, int] = {"system": 0, "user": 0}
    total_matches = 0
    bound_count: int | None = None
    bound_count_source: str | None = None

    if scope in {"all", "system"}:
        try:
            if category_filter:
                system_result = _list_system_tools_by_category(
                    category=system_category_filter or category_filter,
                    include_inputs=include_inputs,
                    include_env_keys=include_env_keys,
                    requested_profile=effective_profile,
                    requested_group=requested_group,
                    query=query,
                    limit=_TOOL_LIST_INTERNAL_FETCH_LIMIT,
                    search_in=search_in,
                )
            else:
                system_result = _list_system_tools_global(
                    category_filter=system_category_filter,
                    allowed_category_prefixes=allowed_category_prefixes,
                    include_inputs=include_inputs,
                    include_env_keys=include_env_keys,
                    query=query,
                    limit=_TOOL_LIST_INTERNAL_FETCH_LIMIT,
                    search_in=search_in,
                )
        except Exception as exc:
            logger.error(f"[Toolsmith] Failed to list system tools: {exc}", exc_info=True)
            system_result = {"error": "Failed to list system tools due to internal error", "error_code": TS_INTERNAL_ERROR}

        if system_result.get("error"):
            if scope == "system":
                error_payload = {"error": system_result["error"]}
                if system_result.get("error_code"):
                    error_payload["error_code"] = system_result["error_code"]
                if system_result.get("available_profiles"):
                    error_payload["available_profiles"] = system_result["available_profiles"]
                return error_payload
            response.setdefault("warnings", []).append(f"system_scope_error: {system_result['error']}")
        else:
            system_tools = list(system_result.get("tools", []))
            combined_tools.extend(system_tools)
            source_counts["system"] = len(system_tools)
            total_matches += int(system_result.get("total_matches", len(system_tools)))
            for key in ("category", "profile", "available_profiles", "available_groups", "group"):
                if key in system_result and key not in response:
                    response[key] = system_result[key]
            response["advanced_mode"] = advanced_mode
            response["effective_profile"] = system_result.get("profile") or effective_profile
            response["visible_count"] = len(system_tools)
            if profile_override_warning:
                response.setdefault("warnings", []).append(profile_override_warning)

    if scope in {"all", "user"}:
        user_result = await _list_user_tools_core(
            context=context,
            category_filter=category_filter,
            allowed_category_prefixes=allowed_category_prefixes,
            include_inactive=include_inactive,
            include_definition=include_definition,
            include_env_keys=include_env_keys,
            query=query,
            limit=_TOOL_LIST_INTERNAL_FETCH_LIMIT,
            search_in=search_in,
        )
        if user_result.get("error"):
            if scope == "user":
                error_payload = {"error": user_result["error"]}
                if user_result.get("error_code"):
                    error_payload["error_code"] = user_result["error_code"]
                return error_payload
            response.setdefault("warnings", []).append(f"user_scope_error: {user_result['error']}")
        else:
            user_tools = list(user_result.get("tools", []))
            combined_tools.extend(user_tools)
            source_counts["user"] = len(user_tools)
            total_matches += int(user_result.get("total_matches", len(user_tools)))

    policy_meta: dict[str, Any] | None = None
    if policy_config is not None:
        pre_policy_count = len(combined_tools)
        combined_tools, meta = await apply_tool_rows_policy(
            tools=combined_tools,
            context=context,
            config=policy_config,
            action=policy_action,
        )
        policy_meta = {
            **meta,
            "input_count": pre_policy_count,
            "output_count": len(combined_tools),
        }
        total_matches = len(combined_tools)
        source_counts = {"system": 0, "user": 0}
        for row in combined_tools:
            source = str(row.get("source") or "unknown").strip() or "unknown"
            source_counts[source] = source_counts.get(source, 0) + 1

    if scope == "all":
        combined_tools.sort(
            key=lambda row: (
                row.get("match_type", "all") != "exact_name",
                row.get("match_type", "all") != "prefix",
                str(row.get("name", "")),
                str(row.get("source", "")),
            )
        )
        combined_tools = combined_tools[:limit]
    else:
        combined_tools = combined_tools[:limit]

    response_category = category_filter
    if scope in {"all", "system"} and system_category_filter:
        response_category = system_category_filter

    if _is_toolsmith_category(system_category_filter) and scope in {"all", "system"}:
        processor_id = params.get("processor_id")
        if not processor_id and isinstance(context, dict):
            processor_id = context.get("processor_id")
        if processor_id:
            try:
                from .binding import get_processor_tools

                binding_env = await get_processor_tools(
                    {
                        "processor_id": processor_id,
                        "include_info": False,
                        "profile": effective_profile,
                        "advanced_mode": advanced_mode,
                    },
                    context,
                )
                ok, binding_data, _binding_error_code, _binding_error_message = unwrap_toolsmith_data(binding_env)
                if ok and isinstance(binding_data, dict):
                    bound_count = int(binding_data.get("bound_count", binding_data.get("count", 0)))
                    bound_count_source = "processor_binding"
            except Exception as exc:
                logger.debug("[Toolsmith] Failed to compute bound_count from processor context: %s", exc)

        if bound_count is None:
            bound_count = int(response.get("visible_count", len(combined_tools)))
            bound_count_source = "query_scope"

    response.update(
        {
            "search_in": list(search_in),
            "tools": combined_tools,
            "count": len(combined_tools),
            "total_matches": total_matches,
            "source_counts": source_counts,
            "bound_count": bound_count,
            "bound_count_source": bound_count_source,
            "truncated": total_matches > len(combined_tools),
            "omitted_count": max(0, total_matches - len(combined_tools)),
        }
    )
    # Visibility describes the returned page, not the pre-policy catalog.
    # total_matches/source_counts retain the admitted pre-pagination totals.
    if "visible_count" in response:
        response["visible_count"] = len(combined_tools)
    if response_category:
        response["category"] = response_category
    if query:
        response["query"] = query
    if include_limit_diagnostics:
        response["_available_count_before_limit"] = total_matches
        response["_omitted_count"] = max(0, total_matches - len(combined_tools))
        response["_truncated_by_limit"] = total_matches > len(combined_tools)
    if policy_meta is not None:
        response["tool_manager_policy"] = policy_meta
    return response


@toolsmith_public_handler()
async def list_tools(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """
    Toolsmith 표준 조회 도구.

    system/user/all 범위를 단일 인터페이스로 조회합니다.
    """
    params = dict(params or {})
    context = context if isinstance(context, dict) else {}
    config, policy_error = await enforce_tool_manager_action_policy(
        action="list",
        params=params,
        context=context,
        tool_name="list_tools",
    )
    if policy_error is not None:
        return policy_error
    params = apply_tool_manager_request_policy(action="list", params=params, config=config)
    result = await _list_tools_core_response(params, context, policy_config=config, policy_action="list")
    if result.get("error"):
        return result
    return result


def _shorten_tree_text(value: Any, *, max_chars: int = 88) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return ""
    if len(text) <= max_chars:
        return text
    return " ".join(truncate_text_middle(text, max_chars=max_chars).split())


def _build_tree_tool_row(tool: dict[str, Any]) -> dict[str, Any]:
    description = str(tool.get("description") or "").strip()
    row: dict[str, Any] = {
        "name": str(tool.get("name") or "").strip(),
        "description": description,
        "short_description": _shorten_tree_text(description),
        "source": str(tool.get("source") or "unknown").strip() or "unknown",
    }
    for key in ("category", "group", "tier", "provider_type", "is_active", "match_type"):
        if key in tool and tool.get(key) is not None:
            row[key] = tool[key]
    return row


def _build_tree_category_row(
    category_name: str,
    *,
    tools: list[dict[str, Any]],
    system_category_map: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    category_info = system_category_map.get(category_name, {})
    leaf_name = category_name.split("/")[-1] if category_name else ""
    display_name = str(category_info.get("display_name") or leaf_name.replace("_", " ").title()).strip()
    source_counts: dict[str, int] = {}
    for tool in tools:
        source = str(tool.get("source") or "unknown").strip() or "unknown"
        source_counts[source] = source_counts.get(source, 0) + 1

    row: dict[str, Any] = {
        "name": category_name,
        "display_name": display_name,
        "description": str(category_info.get("description") or "").strip(),
        "icon": str(category_info.get("icon") or "📁"),
        "tools": tools,
        "tool_count": len(tools),
        "source_counts": source_counts,
    }
    for key in ("profiles", "default_profile"):
        if key in category_info and category_info.get(key) is not None:
            row[key] = category_info[key]
    return row


def _render_tool_tree(
    *,
    categories: list[dict[str, Any]],
    scope: str,
    category: str | None,
    limit: int,
    truncated: bool,
) -> str:
    header_parts = [f"scope={scope}"]
    if category:
        header_parts.append(f"category={category}")
    if truncated:
        header_parts.append(f"truncated(limit={limit})")

    lines = [f"tools [{', '.join(header_parts)}]"]
    if not categories:
        lines.append("└── (no matching tools)")
        return "\n".join(lines)

    root: dict[str, Any] = {"segment": "", "category": None, "children": {}}
    for category_row in categories:
        current = root
        parts = [part for part in str(category_row.get("name") or "").split("/") if part]
        for part in parts:
            children = current.setdefault("children", {})
            current = children.setdefault(part, {"segment": part, "category": None, "children": {}})
        current["category"] = category_row

    def _render_node(node: dict[str, Any], prefix: str, is_last: bool) -> None:
        connector = "└── " if is_last else "├── "
        category_row = node.get("category")
        segment = str(node.get("segment") or "").strip()

        if isinstance(category_row, dict):
            label_parts = [segment]
            icon = str(category_row.get("icon") or "").strip()
            display_name = str(category_row.get("display_name") or "").strip()
            if icon:
                label_parts.append(icon)
            if display_name and display_name.lower() != segment.lower():
                label_parts.append(display_name)
            label = " ".join(part for part in label_parts if part)
            full_path = str(category_row.get("name") or "").strip()
            if full_path:
                label = f"{label} [{full_path}]"
            description = _shorten_tree_text(category_row.get("description"), max_chars=72)
            if description:
                label = f"{label} — {description}"
        else:
            label = segment

        lines.append(f"{prefix}{connector}{label}")
        child_prefix = f"{prefix}{'    ' if is_last else '│   '}"

        entries: list[tuple[str, Any]] = []
        child_nodes = sorted(
            (node.get("children") or {}).values(),
            key=lambda child: str(child.get("segment") or ""),
        )
        entries.extend(("category", child) for child in child_nodes)
        if isinstance(category_row, dict):
            entries.extend(("tool", tool) for tool in category_row.get("tools", []))

        for index, (entry_type, value) in enumerate(entries):
            entry_is_last = index == len(entries) - 1
            if entry_type == "category":
                _render_node(value, child_prefix, entry_is_last)
                continue

            tool_name = str(value.get("name") or "").strip() or "<unnamed>"
            source = str(value.get("source") or "unknown").strip() or "unknown"
            tool_label = f"{tool_name} [{source}]"
            short_description = str(value.get("short_description") or "").strip()
            if short_description:
                tool_label = f"{tool_label} — {short_description}"
            tool_connector = "└── " if entry_is_last else "├── "
            lines.append(f"{child_prefix}{tool_connector}{tool_label}")

    root_children = sorted((root.get("children") or {}).values(), key=lambda child: str(child.get("segment") or ""))
    for index, child in enumerate(root_children):
        _render_node(child, "", index == len(root_children) - 1)

    return "\n".join(lines)


@toolsmith_public_handler()
async def list_tool_tree(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """Render a category/tool hierarchy tree while preserving structured Toolsmith discovery data."""
    params = dict(params or {})
    context = context if isinstance(context, dict) else {}
    config, policy_error = await enforce_tool_manager_action_policy(
        action="tree",
        params=params,
        context=context,
        tool_name="list_tool_tree",
    )
    if policy_error is not None:
        return policy_error
    context = dict(context)
    context["_tool_manager_policy_already_enforced"] = True
    params = apply_tool_manager_request_policy(action="tree", params=params, config=config)
    payload: dict[str, Any] = {
        "scope": params.get("scope", "all"),
        "limit": params.get("limit", 100),
        "include_env_keys": False,
        "include_definition": False,
        "include_inputs": False,
        "include_inactive": bool(params.get("include_inactive", False)),
        "advanced_mode": bool(params.get("advanced_mode", False)),
    }
    for key in ("category", "profile", "group"):
        if key in params and params.get(key) is not None:
            payload[key] = params.get(key)

    list_result = await _list_tools_core_response(
        payload,
        context,
        include_limit_diagnostics=True,
        policy_config=config,
        policy_action="tree",
    )
    if list_result.get("error"):
        return list_result

    categories_env = await list_tool_categories({"include_tool_count": True}, context)
    categories_ok, categories_data, categories_error_code, categories_error_message = unwrap_toolsmith_data(categories_env)

    warnings = [str(item) for item in list_result.get("warnings", []) if str(item).strip()]
    system_category_map: dict[str, dict[str, Any]] = {}
    if categories_ok and isinstance(categories_data, dict):
        for row in categories_data.get("categories", []):
            if not isinstance(row, dict):
                continue
            category_name = _canonicalize_category(row.get("name"))
            if category_name:
                system_category_map[category_name] = row
    elif categories_error_message:
        metadata_warning = categories_error_message
        if categories_error_code:
            metadata_warning = f"{categories_error_code}: {metadata_warning}"
        warnings.append(f"tree_category_metadata_warning: {metadata_warning}")

    category_rows_by_name: dict[str, list[dict[str, Any]]] = {}
    for tool in list_result.get("tools", []):
        if not isinstance(tool, dict):
            continue
        category_name = _canonicalize_category(tool.get("category")) or str(tool.get("category") or "").strip() or "uncategorized"
        category_rows_by_name.setdefault(category_name, []).append(_build_tree_tool_row(tool))

    ordered_categories = sorted(category_rows_by_name.keys())
    category_rows = [
        _build_tree_category_row(
            category_name,
            tools=category_rows_by_name[category_name],
            system_category_map=system_category_map,
        )
        for category_name in ordered_categories
    ]

    available_count = int(
        list_result.get("_available_count_before_limit", list_result.get("count", len(list_result.get("tools", []))))
    )
    displayed_count = int(list_result.get("count", len(list_result.get("tools", []))))
    truncated = bool(list_result.get("_truncated_by_limit", False))
    omitted_count = int(list_result.get("_omitted_count", max(0, available_count - displayed_count)))
    response_category = list_result.get("category")
    response_scope = str(list_result.get("scope") or payload.get("scope") or "all")
    response_limit = _parse_limit(payload.get("limit", 100), default=100)
    response_category_text = response_category.strip() if isinstance(response_category, str) else None

    response: dict[str, Any] = {
        "scope": response_scope,
        "tree": _render_tool_tree(
            categories=category_rows,
            scope=response_scope,
            category=response_category_text or None,
            limit=response_limit,
            truncated=truncated,
        ),
        "categories": category_rows,
        "count": displayed_count,
        "total_matches": available_count,
        "category_count": len(category_rows),
        "source_counts": list_result.get("source_counts", {"system": 0, "user": 0}),
        "limit": response_limit,
        "truncated": truncated,
        "omitted_count": omitted_count,
    }
    if response_category_text:
        response["category"] = response_category_text
    for key in (
        "profile",
        "effective_profile",
        "available_profiles",
        "available_groups",
        "group",
        "advanced_mode",
        "bound_count",
        "bound_count_source",
        "tool_manager_policy",
    ):
        if key in list_result and list_result.get(key) is not None:
            response[key] = list_result[key]
    if warnings:
        response["warnings"] = warnings
    return response


def _normalize_tool_lookup_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _mcp_aliases_for_user_tool_definition(definition: dict[str, Any]) -> set[str]:
    aliases: set[str] = set()

    def add(value: Any) -> None:
        normalized = _normalize_tool_lookup_text(value)
        if normalized:
            aliases.add(normalized)

    metadata = definition.get("metadata") if isinstance(definition.get("metadata"), dict) else {}
    add(metadata.get("original_tool_name"))
    add(metadata.get("original_name"))

    provider = definition.get("tool_provider") if isinstance(definition.get("tool_provider"), dict) else {}
    provider_config = provider.get("config") if isinstance(provider.get("config"), dict) else {}
    add(provider_config.get("target_tool_name"))
    add(provider_config.get("tool_name"))
    return aliases


async def _get_user_tool_by_name_or_mcp_alias(*, ctx: dict[str, Any], tool_name: str, connector_id_hint: str | None):
    if not (ctx.get("db") and ctx.get("user_id")):
        return None

    from kait_os_main.crud.user import crud_user_tools, get_user_tool_by_name
    from kait_os_main.services.tools.allowed_tools_reconciler import get_user_tool_alias_map

    user_id = ctx["user_id"]
    if isinstance(user_id, str):
        user_id = UUID(user_id)

    user_tool = await get_user_tool_by_name(ctx["db"], user_id, tool_name)
    if user_tool:
        return user_tool

    alias_map = await get_user_tool_alias_map(ctx["db"], user_id)
    canonical_name = alias_map.get(tool_name)
    if canonical_name:
        user_tool = await get_user_tool_by_name(ctx["db"], user_id, canonical_name)
        if user_tool:
            return user_tool

    if not connector_id_hint:
        return None

    connector_tools = await crud_user_tools.get_user_tools(
        db=ctx["db"],
        user_id=user_id,
        connector_id=connector_id_hint,
        is_active=True,
    )
    matches = []
    for candidate_tool in connector_tools:
        definition = candidate_tool.definition if isinstance(candidate_tool.definition, dict) else {}
        aliases = _mcp_aliases_for_user_tool_definition(definition)
        if tool_name == candidate_tool.name or tool_name in aliases:
            matches.append(candidate_tool)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        logger.warning(
            "[Toolsmith] Ambiguous MCP alias '%s' for connector '%s': %s",
            tool_name,
            connector_id_hint,
            [getattr(tool, "name", None) for tool in matches],
        )
    return None


@toolsmith_public_handler()
async def get_tool_info(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """
    특정 도구의 상세 정보를 조회합니다.

    도구를 사용하기 전에 입력 파라미터, 출력 형식, 필요한 환경변수를 확인하세요.

    Args:
        params:
            - tool_name: 조회할 도구 이름 (필수)
            - include_implementation: 구현 세부정보 포함 여부 (기본: False)

    Returns:
        {
            "name": "serper_search",
            "display_name": "Serper Search",
            "description": "Google 검색 API를 통한 웹 검색",
            "version": "1.0.0",
            "category": "search",
            "inputs": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "검색 쿼리"},
                    "num_results": {"type": "integer", "default": 10}
                },
                "required": ["query"]
            },
            "outputs": {...},
            "required_env_keys": ["SERPER_API_KEY"],
            "provider_type": "http"
        }

    Example:
        # 도구 상세 정보 조회
        result = await get_tool_info({"tool_name": "serper_search"})

        # 구현 정보까지 포함
        result = await get_tool_info({"tool_name": "bash", "include_implementation": True})
    """
    params = dict(params or {})
    context = context if isinstance(context, dict) else {}
    config, policy_error = await enforce_tool_manager_action_policy(
        action="info",
        params=params,
        context=context,
        tool_name="get_tool_info",
    )
    if policy_error is not None:
        return policy_error
    params = apply_tool_manager_request_policy(action="info", params=params, config=config)

    tool_name = params.get("tool_name", "").strip()
    include_implementation = params.get("include_implementation", False)
    provider_type_hint = str(params.get("provider_type_hint", "")).strip()
    connector_id_hint = str(params.get("connector_id") or params.get("server_id") or params.get("serverId") or "").strip() or None
    skip_usability = bool(params.get("skip_usability", False))

    if not tool_name:
        return {"error": "tool_name is required", "error_code": TS_VALIDATION_FAILED}

    try:
        from kait_os_main.tools.lazy_tool_registry import lazy_registry

        full_data = lazy_registry.load_implementation(tool_name)
        source = "system"
        user_tool_id: str | None = None

        if not full_data:
            # UserTool 테이블에서도 검색한다. MCP는 canonical UserTool.name 외에
            # original/target MCP tool name이 UI와 legacy binding payload에 남을 수 있으므로
            # alias를 canonical name으로 수렴해 조회한다.
            ctx = get_context_with_fallback(context)
            user_tool = await _get_user_tool_by_name_or_mcp_alias(
                ctx=ctx,
                tool_name=tool_name,
                connector_id_hint=connector_id_hint,
            )
            if user_tool:
                full_data = user_tool.definition
                source = "user"
                user_tool_id = str(user_tool.tool_id)

        if not full_data:
            return {"error": f"Tool '{tool_name}' not found", "error_code": TS_TOOL_NOT_FOUND}

        result = {
            "name": full_data.get("name", tool_name),
            "display_name": full_data.get("display_name"),
            "description": full_data.get("description", ""),
            "version": full_data.get("version", "1.0.0"),
            "category": full_data.get("category"),
            "inputs": full_data.get("inputs", {}),
            "outputs": full_data.get("outputs", {}),
            "source": source,
        }
        if user_tool_id:
            result["tool_id"] = user_tool_id

        if not category_allowed_by_prefixes(
            result.get("category"),
            getattr(config.discovery, "allowed_category_prefixes", []),
        ):
            return {
                "error": "TOOL_MANAGER_CONFIG denied this tool category.",
                "error_code": TS_VALIDATION_FAILED,
                "category": result.get("category"),
            }

        provider = full_data.get("tool_provider", {})
        result["provider_type"] = provider.get("provider_type", "native")
        result["provider_summary"] = _build_provider_summary(provider)

        metadata = full_data.get("metadata") if isinstance(full_data.get("metadata"), dict) else {}
        required_env_by_action = _normalize_required_env_by_action(metadata.get("required_env_by_action"))
        accepted_legacy_env_fallbacks_by_action = _normalize_accepted_legacy_env_fallbacks_by_action(
            metadata.get("accepted_legacy_env_fallbacks_by_action")
        )
        declared_actions = _extract_declared_actions(result.get("inputs", {}), required_env_by_action)
        if required_env_by_action:
            result["required_env_keys_by_action"] = required_env_by_action
        if accepted_legacy_env_fallbacks_by_action:
            result["accepted_legacy_env_fallbacks_by_action"] = accepted_legacy_env_fallbacks_by_action

        env_keys: set[str] = set()
        env_keys.update(_normalize_env_key_list(full_data.get("env_keys")))
        _extract_env_patterns(provider, env_keys)
        for scoped_keys in required_env_by_action.values():
            env_keys.update(scoped_keys)
        if env_keys:
            required = sorted(env_keys)
            result["required_env_keys"] = required
            result["required_env"] = required
        else:
            result["required_env_keys"] = []
            result["required_env"] = []

        ctx = get_context_with_fallback(context)
        db = ctx.get("db")
        user_id = ctx.get("user_id")
        required_set = set(result.get("required_env_keys", []))

        if skip_usability:
            result["usability"] = {
                "is_usable": len(required_set) == 0,
                "available_env_keys": [],
                "missing_env_keys": sorted(required_set),
                "status": "skipped",
            }
        elif db and user_id:
            try:
                if isinstance(user_id, str):
                    try:
                        user_id = UUID(user_id)
                    except ValueError:
                        result["usability"] = {
                            "is_usable": len(required_set) == 0,
                            "available_env_keys": [],
                            "missing_env_keys": sorted(required_set),
                            "status": "unknown",
                        }
                        existing_warnings = result.get("warnings")
                        warnings = list(existing_warnings) if isinstance(existing_warnings, list) else []
                        warnings.append(f"invalid_user_id_format:{user_id}")
                        result["warnings"] = warnings
                        user_id = None

                if user_id:
                    env_data = await type(service_ports.get_user_env_service()).list_env(db, user_id)
                    available_env_keys = {str(var.get("key", "")) for var in env_data.get("variables", []) if var.get("key")}
                    usability = _build_action_scoped_usability_payload(
                        required_env_keys=result.get("required_env_keys", []),
                        required_env_by_action=required_env_by_action,
                        accepted_legacy_env_fallbacks_by_action=accepted_legacy_env_fallbacks_by_action,
                        declared_actions=declared_actions,
                        available_env_keys=available_env_keys,
                    )
                    if usability is None:
                        available = sorted(required_set & available_env_keys)
                        missing = sorted(required_set - available_env_keys)
                        usability = {
                            "is_usable": len(missing) == 0,
                            "available_env_keys": available,
                            "missing_env_keys": missing,
                            "status": "usable" if len(missing) == 0 else "env_missing",
                        }
                    result["usability"] = usability
            except Exception as e:
                logger.warning(f"[Toolsmith] Failed to evaluate tool usability: {e}")
                result["usability"] = {
                    "is_usable": len(required_set) == 0,
                    "available_env_keys": [],
                    "missing_env_keys": sorted(required_set),
                    "status": "unknown",
                }
        else:
            result["usability"] = {
                "is_usable": len(required_set) == 0,
                "available_env_keys": [],
                "missing_env_keys": sorted(required_set),
                "status": "unknown",
            }

        if include_implementation:
            implementation = provider.get("implementation", {})
            if implementation:
                result["implementation"] = implementation

            if provider.get("provider_type") == "http":
                result["http_config"] = {
                    "url_template": provider.get("url_template"),
                    "method": provider.get("method", "GET"),
                    "headers": provider.get("headers", {}),
                }

        if result.get("name") in {"toolsmith_apply_tool", "toolsmith_plan_tool"}:
            result["usage_hints"] = build_apply_usage_hints("my_tool", provider_type_hint=provider_type_hint)

        return result

    except Exception as e:
        logger.error(f"[Toolsmith] Failed to get tool info: {e}")
        return {"error": "Failed to get tool info due to internal error", "error_code": TS_INTERNAL_ERROR}


# =============================================================================
# 환경변수 발견
# =============================================================================


@toolsmith_public_handler()
async def list_user_env_keys(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """
    사용자가 등록한 환경변수 키 목록을 조회합니다.

    보안상 값은 반환하지 않고 키 이름만 반환합니다.
    이를 통해 어떤 API를 사용할 수 있는지 확인할 수 있습니다.

    Args:
        params:
            - category: 특정 카테고리만 조회 (선택)
              예: "llm_providers", "tools", "custom"

    Returns:
        {
            "env_keys": [
                {"key": "OPENAI_API_KEY", "category": "llm_providers", "is_secret": true, "label": "OpenAI API Key"},
                {"key": "SERPER_API_KEY", "category": "tools", "is_secret": true, "label": "Serper Search API"},
                {"key": "GOOGLE_API_KEY", "category": "llm_providers", "is_secret": true, "label": "Google API Key"},
                ...
            ],
            "categories": {"llm_providers": 3, "tools": 5, "custom": 2},
            "total_count": 10
        }

    Example:
        # 모든 환경변수 키 조회
        result = await list_user_env_keys({})

        # tools 카테고리만 조회
        result = await list_user_env_keys({"category": "tools"})
    """
    params = dict(params or {})
    context = context if isinstance(context, dict) else {}
    config, policy_error = await enforce_tool_manager_action_policy(
        action="env_keys",
        params=params,
        context=context,
        tool_name="list_user_env_keys",
    )
    if policy_error is not None:
        return policy_error
    params = apply_tool_manager_request_policy(action="env_keys", params=params, config=config)
    category_filter = str(params.get("category", "")).strip() or None

    ctx = get_context_with_fallback(context)
    db = ctx.get("db")
    user_id = ctx.get("user_id")

    if not db:
        return {"error": "Database session not available", "env_keys": []}

    if not user_id:
        return {"error": "user_id not available", "env_keys": []}

    if isinstance(user_id, str):
        try:
            user_id = UUID(user_id)
        except ValueError:
            return {"error": f"Invalid user_id format: {user_id}", "env_keys": []}

    try:
        env_data = await type(service_ports.get_user_env_service()).list_env(db, user_id, include_secrets=False)

        available_categories: set[str] = set()
        for category_name in (env_data.get("categories") or {}).keys():
            if isinstance(category_name, str) and category_name.strip():
                available_categories.add(category_name.strip())
        for var in env_data.get("variables", []):
            if isinstance(var, dict) and isinstance(var.get("category"), str) and var.get("category").strip():
                available_categories.add(var.get("category").strip())

        sorted_available = sorted(available_categories)
        apply_filter = category_filter
        filter_status = "all"
        suggested_categories: list[str] = []
        warnings: list[str] = []

        if category_filter:
            if category_filter in available_categories:
                filter_status = "applied"
            else:
                suggested_categories = [name for name in sorted_available if category_filter.lower() in name.lower()][:3]
                if not suggested_categories:
                    suggested_categories = sorted_available[:3]
                response = {
                    "error": f"Unsupported env category: {category_filter}",
                    "error_code": TS_VALIDATION_FAILED,
                    "env_keys": [],
                    "available_categories": sorted_available,
                    "filter": {
                        "requested": category_filter,
                        "applied": None,
                        "status": "unsupported",
                        "applied_exact": False,
                        "fallback_all": False,
                        "error_code": "invalid_category",
                        "suggested_categories": suggested_categories,
                    },
                }
                return redact_env_payload(response, reveal=bool(getattr(config.env, "reveal_env_key_names", True)))

        env_keys = []
        for var in env_data.get("variables", []):
            if apply_filter and var.get("category") != apply_filter:
                continue

            env_keys.append(
                {
                    "key": var["key"],
                    "is_secret": var.get("is_secret", False),
                    "category": var.get("category", "custom"),
                    "label": var.get("label"),
                }
            )

        fallback_all = bool(category_filter and apply_filter is None)
        applied_exact = bool(not category_filter or apply_filter == category_filter)

        response = {
            "env_keys": env_keys,
            "categories": env_data.get("categories", {}),
            "available_categories": sorted_available,
            "filter": {
                "requested": category_filter,
                "applied": apply_filter,
                "status": filter_status,
                "applied_exact": applied_exact,
                "fallback_all": fallback_all,
                "error_code": "invalid_category" if fallback_all else None,
                "suggested_categories": suggested_categories,
            },
            "warnings": warnings,
            "total_count": len(env_keys),
        }
        return redact_env_payload(response, reveal=bool(getattr(config.env, "reveal_env_key_names", True)))

    except Exception as e:
        logger.error(f"[Toolsmith] Failed to list env keys: {e}")
        return {"error": "Failed to list env keys due to internal error", "error_code": TS_INTERNAL_ERROR, "env_keys": []}


def _normalize_runtime_auth_probe_mode(value: Any) -> str:
    parsed = coerce_bool_value(value, default=None)
    if parsed is None:
        return "auto"
    return "enabled" if parsed else "disabled"


def _runtime_probe_payload(*, supported: bool, status: str, reason: str | None = None) -> dict[str, Any]:
    payload = {
        "supported": bool(supported),
        "status": str(status),
        "reason": reason,
    }
    return payload


def _is_tavily_like_tool(*, tool_name: str, tool_info: dict[str, Any], required_keys: set[str]) -> bool:
    if "TAVILY_API_KEY" in required_keys:
        return True

    lower_name = str(tool_name or "").strip().lower()
    if "tavily" in lower_name:
        return True

    provider_summary = tool_info.get("provider_summary")
    if isinstance(provider_summary, dict):
        url_template = str(provider_summary.get("url_template") or provider_summary.get("url") or "").lower()
        if "tavily.com" in url_template:
            return True

    return False


async def _probe_tavily_runtime_auth(*, api_key: str) -> dict[str, Any]:
    key = str(api_key or "").strip()
    if not key:
        return _runtime_probe_payload(
            supported=True,
            status="failed",
            reason="empty_api_key",
        )

    payload = {
        "query": "health check",
        "max_results": 1,
        "api_key": key,
    }
    headers = {
        "Authorization": f"Bearer {key}",
        "x-api-key": key,
    }

    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            response = await client.post("https://api.tavily.com/search", json=payload, headers=headers)
    except Exception as exc:
        logger.debug("[Toolsmith] Tavily runtime auth probe failed with transport error: %s", exc)
        return _runtime_probe_payload(
            supported=True,
            status="skipped",
            reason=f"probe_transport_error:{exc.__class__.__name__}",
        )

    if 200 <= response.status_code < 300:
        return _runtime_probe_payload(supported=True, status="ok")
    if response.status_code in {401, 403}:
        return _runtime_probe_payload(
            supported=True,
            status="failed",
            reason="api_key_invalid_or_expired",
        )
    if response.status_code == 429:
        # 인증 성공 + rate limit 가능성이 높으므로 usable 판단은 유지한다.
        return _runtime_probe_payload(
            supported=True,
            status="ok",
            reason="rate_limited",
        )

    return _runtime_probe_payload(
        supported=True,
        status="skipped",
        reason=f"probe_inconclusive_http_{response.status_code}",
    )


async def _evaluate_runtime_auth_probe(
    *,
    tool_name: str,
    tool_info: dict[str, Any],
    db: Any,
    user_id: UUID | None,
    required_keys: set[str],
    missing_keys: set[str],
    mode: str,
    multi_tool: bool,
) -> dict[str, Any]:
    if mode == "disabled":
        return _runtime_probe_payload(
            supported=False,
            status="skipped",
            reason="runtime_auth_probe_disabled",
        )

    if multi_tool and mode == "auto":
        return _runtime_probe_payload(
            supported=False,
            status="skipped",
            reason="auto_mode_single_tool_only",
        )

    if missing_keys:
        return _runtime_probe_payload(
            supported=False,
            status="skipped",
            reason="missing_required_env_keys",
        )

    if not _is_tavily_like_tool(tool_name=tool_name, tool_info=tool_info, required_keys=required_keys):
        return _runtime_probe_payload(
            supported=False,
            status="skipped",
            reason="probe_not_supported_for_tool",
        )

    if db is None or user_id is None:
        return _runtime_probe_payload(
            supported=True,
            status="skipped",
            reason="missing_db_or_user_context",
        )

    api_key = await type(service_ports.get_user_env_service()).get_env(db, user_id, "TAVILY_API_KEY")
    if not api_key:
        return _runtime_probe_payload(
            supported=True,
            status="failed",
            reason="api_key_not_readable",
        )

    return await _probe_tavily_runtime_auth(api_key=api_key)


@toolsmith_public_handler()
async def check_env_available(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """
    특정 도구에 필요한 환경변수가 설정되어 있는지 확인합니다.

    도구를 바인딩하기 전에 사용 가능 여부를 확인할 때 사용합니다.
    여러 도구를 한 번에 확인할 수도 있습니다.

    Args:
        params:
            - tool_name: 확인할 도구 이름 (tool_names와 택일)
            - tool_names: 확인할 도구 이름 목록 (tool_name과 택일)

    Returns (단일 도구):
        {
            "tool_name": "serper_search",
            "required_keys": ["SERPER_API_KEY"],
            "available_keys": ["SERPER_API_KEY"],
            "missing_keys": [],
            "is_usable": true
        }

    Returns (다중 도구):
        {
            "tools": {
                "serper_search": {"is_usable": true, "missing_keys": []},
                "tavily_search": {"is_usable": false, "missing_keys": ["TAVILY_API_KEY"]}
            },
            "usable_tools": ["serper_search"],
            "unusable_tools": ["tavily_search"]
        }

    Example:
        # 단일 도구 확인
        result = await check_env_available({"tool_name": "serper_search"})

        # 여러 도구 한 번에 확인
        result = await check_env_available({"tool_names": ["serper_search", "tavily_search", "jina_reader"]})
    """
    params = dict(params or {})
    context = context if isinstance(context, dict) else {}
    config, policy_error = await enforce_tool_manager_action_policy(
        action="check_env",
        params=params,
        context=context,
        tool_name="check_env_available",
    )
    if policy_error is not None:
        return policy_error
    context = dict(context)
    context["_tool_manager_policy_already_enforced"] = True
    params = apply_tool_manager_request_policy(action="check_env", params=params, config=config)

    tool_name = params.get("tool_name", "").strip()
    tool_names = params.get("tool_names", [])
    runtime_auth_probe_mode = _normalize_runtime_auth_probe_mode(params.get("runtime_auth_probe"))

    if isinstance(tool_names, str):
        tool_names = [t.strip() for t in tool_names.split(",")]

    if tool_name:
        tool_names = [tool_name]

    if not tool_names:
        return {"error": "tool_name or tool_names is required", "error_code": TS_VALIDATION_FAILED}

    ctx = get_context_with_fallback(context)
    db = ctx.get("db")
    user_id = ctx.get("user_id")

    # 사용자 환경변수 키 목록 가져오기
    available_env_keys: set[str] = set()
    parsed_user_id: UUID | None = None
    if db and user_id:
        if isinstance(user_id, str):
            try:
                user_id = UUID(user_id)
            except ValueError:
                return {
                    "error": f"Invalid user_id format: {user_id}",
                    "error_code": TS_VALIDATION_FAILED,
                }
        if isinstance(user_id, UUID):
            parsed_user_id = user_id
        try:
            env_data = await type(service_ports.get_user_env_service()).list_env(db, user_id)
            available_env_keys = {var["key"] for var in env_data.get("variables", [])}
        except Exception as e:
            logger.warning(f"[Toolsmith] Failed to get user env: {e}")

    # 단일 도구 처리
    if len(tool_names) == 1:
        tool_info_env = await get_tool_info({"tool_name": tool_names[0], "skip_usability": True}, context)
        ok, tool_info, _error_code, error_message = unwrap_toolsmith_data(tool_info_env)

        if not ok or not isinstance(tool_info, dict):
            return {"tool_name": tool_names[0], "error": error_message or "Tool info unavailable", "is_usable": False}

        required_keys = set(tool_info.get("required_env_keys", []))
        required_env_by_action = _normalize_required_env_by_action(tool_info.get("required_env_keys_by_action"))
        accepted_legacy_env_fallbacks_by_action = _normalize_accepted_legacy_env_fallbacks_by_action(
            tool_info.get("accepted_legacy_env_fallbacks_by_action")
        )
        declared_actions = _extract_declared_actions(tool_info.get("inputs", {}), required_env_by_action)
        action_usability = _build_action_scoped_usability_payload(
            required_env_keys=sorted(required_keys),
            required_env_by_action=required_env_by_action,
            accepted_legacy_env_fallbacks_by_action=accepted_legacy_env_fallbacks_by_action,
            declared_actions=declared_actions,
            available_env_keys=available_env_keys,
        )
        if action_usability is not None:
            available = set(action_usability.get("available_env_keys", []))
            missing = set(action_usability.get("missing_env_keys", []))
            key_presence_ok = bool(action_usability.get("is_usable"))
        else:
            available = required_keys & available_env_keys
            missing = required_keys - available_env_keys
            key_presence_ok = len(missing) == 0
        runtime_auth_probe = await _evaluate_runtime_auth_probe(
            tool_name=tool_names[0],
            tool_info=tool_info,
            db=db,
            user_id=parsed_user_id,
            required_keys=required_keys,
            missing_keys=missing,
            mode=runtime_auth_probe_mode,
            multi_tool=False,
        )
        runtime_status = str(runtime_auth_probe.get("status") or "skipped").strip().lower()
        is_usable = key_presence_ok and runtime_status != "failed"

        response = {
            "tool_name": tool_names[0],
            "required_keys": sorted(required_keys),
            "available_keys": sorted(available),
            "missing_keys": sorted(missing),
            "key_presence_ok": key_presence_ok,
            "runtime_auth_probe": runtime_auth_probe,
            "is_usable": is_usable,
            "usability_basis": "action_scoped_env+runtime_probe" if action_usability is not None and runtime_status != "skipped" else ("action_scoped_env" if action_usability is not None else ("key_presence+runtime_probe" if runtime_status != "skipped" else "key_presence_only")),
            "guide": {
                "list_user_env_keys": "사용자가 보유한 전체 env key 목록 조회",
                "check_env_available": "key 존재 + (선택) runtime auth probe 기반 판정",
            },
        }
        if action_usability is not None:
            response["status"] = action_usability.get("status")
            response["usable_actions"] = action_usability.get("usable_actions", [])
            response["blocked_actions"] = action_usability.get("blocked_actions", [])
            response["missing_keys_by_action"] = action_usability.get("missing_env_keys_by_action", {})
        return redact_env_payload(response, reveal=bool(getattr(config.env, "reveal_env_key_names", True)))

    # 다중 도구 처리
    async def _load_tool_payload(name: str) -> tuple[str, bool, dict[str, Any] | None, str | None]:
        tool_info_env = await get_tool_info({"tool_name": name, "skip_usability": True}, context)
        ok, tool_info, _error_code, error_message = unwrap_toolsmith_data(tool_info_env)
        if ok and isinstance(tool_info, dict):
            return name, True, tool_info, None
        return name, False, None, error_message or "Tool info unavailable"

    loaded_infos = await asyncio.gather(*[_load_tool_payload(name) for name in tool_names])

    tools_result = {}
    usable_tools = []
    unusable_tools = []

    for name, ok, tool_info, error_message in loaded_infos:
        if not ok or not isinstance(tool_info, dict):
            tools_result[name] = {"error": error_message or "Tool info unavailable", "is_usable": False}
            unusable_tools.append(name)
            continue

        required_keys = set(tool_info.get("required_env_keys", []))
        required_env_by_action = _normalize_required_env_by_action(tool_info.get("required_env_keys_by_action"))
        accepted_legacy_env_fallbacks_by_action = _normalize_accepted_legacy_env_fallbacks_by_action(
            tool_info.get("accepted_legacy_env_fallbacks_by_action")
        )
        declared_actions = _extract_declared_actions(tool_info.get("inputs", {}), required_env_by_action)
        action_usability = _build_action_scoped_usability_payload(
            required_env_keys=sorted(required_keys),
            required_env_by_action=required_env_by_action,
            accepted_legacy_env_fallbacks_by_action=accepted_legacy_env_fallbacks_by_action,
            declared_actions=declared_actions,
            available_env_keys=available_env_keys,
        )
        if action_usability is not None:
            available = set(action_usability.get("available_env_keys", []))
            missing = set(action_usability.get("missing_env_keys", []))
            key_presence_ok = bool(action_usability.get("is_usable"))
        else:
            available = required_keys & available_env_keys
            missing = required_keys - available_env_keys
            key_presence_ok = len(missing) == 0
        runtime_auth_probe = await _evaluate_runtime_auth_probe(
            tool_name=name,
            tool_info=tool_info,
            db=db,
            user_id=parsed_user_id,
            required_keys=required_keys,
            missing_keys=missing,
            mode=runtime_auth_probe_mode,
            multi_tool=True,
        )
        runtime_status = str(runtime_auth_probe.get("status") or "skipped").strip().lower()

        is_usable = key_presence_ok and runtime_status != "failed"

        tool_result = {
            "required_keys": sorted(required_keys),
            "available_keys": sorted(available),
            "missing_keys": sorted(missing),
            "key_presence_ok": key_presence_ok,
            "runtime_auth_probe": runtime_auth_probe,
            "is_usable": is_usable,
            "usability_basis": "action_scoped_env+runtime_probe" if action_usability is not None and runtime_status != "skipped" else ("action_scoped_env" if action_usability is not None else ("key_presence+runtime_probe" if runtime_status != "skipped" else "key_presence_only")),
        }
        if action_usability is not None:
            tool_result["status"] = action_usability.get("status")
            tool_result["usable_actions"] = action_usability.get("usable_actions", [])
            tool_result["blocked_actions"] = action_usability.get("blocked_actions", [])
            tool_result["missing_keys_by_action"] = action_usability.get("missing_env_keys_by_action", {})
        tools_result[name] = tool_result

        if is_usable:
            usable_tools.append(name)
        else:
            unusable_tools.append(name)

    response = {
        "tools": tools_result,
        "usable_tools": usable_tools,
        "unusable_tools": unusable_tools,
        "guide": {
            "list_user_env_keys": "사용자가 보유한 전체 env key 목록 조회",
            "check_env_available": "key 존재 + (선택) runtime auth probe 기반 판정",
        },
    }
    return redact_env_payload(response, reveal=bool(getattr(config.env, "reveal_env_key_names", True)))


__all__ = [
    "list_tool_categories",
    "list_tools",
    "get_tool_info",
    "list_user_env_keys",
    "check_env_available",
]
