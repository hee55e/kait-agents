from __future__ import annotations

import re
import time
from typing import Any

from kait_os_main.tools.tool_registry import get_utcp_manual
from kait_os_main.tools.handlers.filesystem.file_ops_contract import resolve_file_ops_filesystem_action

from ..contracts.constants import FS_ACTION_BY_TOOL, FS_TOOL_KEYWORDS, TOOL_META_CACHE, WRITE_ACTIONS

_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9]+")
_DELETE_ACTION_TOKENS = frozenset({"delete", "remove", "rm", "unlink", "rmtree"})
_WRITE_ACTION_TOKENS = frozenset({"write", "edit", "create", "mkdir", "copy", "move", "rename", "patch"})


def _tool_name_tokens(tool_name: str) -> set[str]:
    return {token for token in _TOKEN_SPLIT_RE.split(tool_name.lower()) if token}


def looks_like_filesystem_tool(tool_name: str) -> bool:
    normalized_name = tool_name.lower().strip()
    if normalized_name in FS_ACTION_BY_TOOL:
        return True
    if normalized_name.startswith("filesystem_"):
        return True
    tokens = _tool_name_tokens(normalized_name)
    return any(keyword in tokens for keyword in FS_TOOL_KEYWORDS)


def is_filesystem_category(category: str) -> bool:
    normalized = category.strip().lower()
    return normalized == "filesystem" or normalized.startswith("filesystem_")


def infer_filesystem_action_by_name(tool_name: str, tool_args: dict[str, Any] | None = None) -> str:
    normalized_name = tool_name.lower().strip()
    if normalized_name == "file_ops":
        if isinstance(tool_args, dict) and "action" in tool_args:
            return resolve_file_ops_filesystem_action(tool_args.get("action")) or ""
    if normalized_name in FS_ACTION_BY_TOOL:
        return FS_ACTION_BY_TOOL[normalized_name]

    tokens = _tool_name_tokens(normalized_name)
    if tokens & _DELETE_ACTION_TOKENS:
        return "delete"
    if tokens & _WRITE_ACTION_TOKENS:
        return "overwrite"
    if looks_like_filesystem_tool(normalized_name):
        return "read"
    return ""


def resolve_filesystem_action(
    tool_name: str,
    tool_args: dict[str, Any] | None = None,
) -> str:
    return infer_filesystem_action_by_name(tool_name, tool_args)


def _iter_allowed_tool_specs(allowed_tools: list[Any]) -> list[tuple[str, dict[str, Any]]]:
    specs: list[tuple[str, dict[str, Any]]] = []
    for item in allowed_tools:
        if isinstance(item, dict):
            tool_name = str(item.get("name") or "").strip()
            tool_args = item.get("tool_args")
            specs.append((tool_name, tool_args if isinstance(tool_args, dict) else {}))
            continue
        tool_name = str(item).strip()
        specs.append((tool_name, {}))
    return [(tool_name, tool_args) for tool_name, tool_args in specs if tool_name]


def resolve_effective_policy(*, fs_action: str, read_only: bool, dangerous_actions: dict[str, str]) -> str:
    if read_only and fs_action in WRITE_ACTIONS:
        return "deny(read_only)"

    policy = str((dangerous_actions or {}).get(fs_action, "")).strip().lower()
    if policy == "deny":
        return "deny"
    if policy == "ask":
        return "require_approval"
    if policy == "allow":
        return "allow"
    return "default"


def collect_filesystem_tool_summary(
    processor: Any,
    fs_config: Any,
    *,
    resolve_tool_manuals: bool,
    max_manual_resolutions: int,
    cache_ttl_seconds: float,
) -> dict[str, Any]:
    allowed_tools = getattr(processor, "allowed_tools", []) if processor is not None else []
    if not isinstance(allowed_tools, list):
        allowed_tools = []

    now_ts = time.time()
    manual_resolution_count = 0
    fs_tools: list[dict[str, Any]] = []

    for tool_name, tool_args in _iter_allowed_tool_specs(allowed_tools):
        category = ""
        fs_action = ""
        lower_name = tool_name.lower()
        likely_filesystem = looks_like_filesystem_tool(lower_name)

        cached = TOOL_META_CACHE.get(tool_name)
        if cached and (now_ts - cached[0]) <= cache_ttl_seconds:
            category, fs_action = cached[1]
        elif resolve_tool_manuals and likely_filesystem and manual_resolution_count < max_manual_resolutions:
            manual = get_utcp_manual(tool_name, enforce_policy=False) or {}
            category = str(manual.get("category") or manual.get("_category") or "").strip()
            policy = manual.get("policy", {}) if isinstance(manual.get("policy"), dict) else {}
            fs_action = str(policy.get("filesystem_action") or FS_ACTION_BY_TOOL.get(tool_name, "")).strip()
            manual_resolution_count += 1
            TOOL_META_CACHE[tool_name] = (now_ts, (category, fs_action))
        else:
            fs_action = infer_filesystem_action_by_name(lower_name)
            if likely_filesystem:
                category = "filesystem"

        runtime_action = resolve_filesystem_action(tool_name, tool_args)
        if lower_name == "file_ops" and isinstance(tool_args, dict) and "action" in tool_args:
            fs_action = runtime_action
        elif runtime_action:
            fs_action = runtime_action

        is_filesystem_tool = bool(is_filesystem_category(category) or fs_action)
        if not is_filesystem_tool:
            continue

        display_action = fs_action
        if not display_action:
            if lower_name == "file_ops" and isinstance(tool_args, dict) and "action" in tool_args:
                display_action = "unknown"
            else:
                display_action = "read"

        fs_tools.append(
            {
                "name": tool_name,
                "category": category or "filesystem",
                "filesystem_action": display_action,
                "effective_policy": resolve_effective_policy(
                    fs_action=display_action,
                    read_only=bool(getattr(fs_config, "read_only", False)),
                    dangerous_actions=getattr(fs_config, "dangerous_actions", {}) or {},
                ),
            }
        )

    fs_tools.sort(key=lambda item: item["name"])
    return {
        "count": len(fs_tools),
        "total_allowed_tools": len(allowed_tools),
        "tools": fs_tools[:50],
    }
