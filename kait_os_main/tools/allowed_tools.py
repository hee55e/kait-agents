"""Canonical allowed-tools normalization and matching helpers."""

from __future__ import annotations

from typing import Any

from kait_os_main.tools.tool_aliases import canonicalize_tool_name, normalize_tool_name_list

_ALLOWED_TOOL_NAME_KEYS = ("toolName", "tool_name", "canonicalName", "utcpName", "name")
_SKILL_INVOKE_TOOL_NAME = "invoke_skill"
_SKILL_MANAGE_TOOL_NAME = "skill_manage"
_SKILL_SEARCH_TOOL_NAME = "skill_search"
_SUBAGENT_TOOL_NAME = "subagent"


def _coerce_allowed_tool_name(item: Any) -> str:
    if isinstance(item, dict):
        for key in _ALLOWED_TOOL_NAME_KEYS:
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""
    return str(item).strip()


def normalize_allowed_tool_names(allowed_tools: list[Any] | None) -> list[str]:
    """Trim + canonicalize + dedupe while preserving input order.

    Public/UI binding payloads may still carry a tool object (not only a string).
    Canonical binding owners remain string names, so object payloads are reduced
    to their canonical name fields before the shared alias normalizer runs.
    """
    return normalize_tool_name_list(_coerce_allowed_tool_name(item) for item in (allowed_tools or []))


def resolve_effective_allowed_tool_names(
    allowed_tools: list[Any] | None,
    config: dict[str, Any] | None = None,
) -> list[str]:
    """Resolve the effective processor tool set from canonical + legacy config owners.

    Order is preserved with canonical ``allowed_tools`` first, then legacy config mirrors.
    This keeps runtime behavior stable while older rows or producer paths may still persist
    tool refs under ``config.tools`` / ``config.allowed_tools``. Skill tools are
    an exception: only explicit canonical bindings grant discovery, management or invocation;
    catalog configuration and legacy mirrors do not grant skill tool authority.
    """
    normalized_allowed = normalize_allowed_tool_names(allowed_tools)

    config_tools: list[str] = []
    agents_enabled = False
    if isinstance(config, dict):
        raw_config_tools = config.get("tools") or config.get("allowed_tools") or []
        if isinstance(raw_config_tools, list):
            config_tools = [
                name for name in normalize_allowed_tool_names(raw_config_tools)
                if name not in {_SKILL_MANAGE_TOOL_NAME, _SKILL_INVOKE_TOOL_NAME, _SKILL_SEARCH_TOOL_NAME}
            ]
        agents_config = config.get("agents")
        agents_enabled = isinstance(agents_config, dict) and bool(agents_config.get("enabled"))

    # Keep non-skill legacy behavior unchanged. Skill grants must match the
    # allowed_tools-only provider/Tool Fold boundary, including ordinary dispatch.
    merged = normalize_allowed_tool_names([*normalized_allowed, *config_tools])
    if agents_enabled:
        merged = normalize_allowed_tool_names([*merged, _SUBAGENT_TOOL_NAME])
    return merged


def resolve_processor_hard_bound_tool_names(processor: Any) -> list[str]:
    """Resolve authoritative hard-bound tool names from ``ProcessorUnit.allowed_tools`` only.

    Legacy ``config.tools`` / ``config.allowed_tools`` mirrors and implicit Skill/Subagent
    capability flags may support migration or non-Tool-Fold runtime surfaces, but they must
    not grant provider exposure, preserve a Tool Fold capability, or authorize redemption.
    """
    return normalize_allowed_tool_names(getattr(processor, "allowed_tools", None))


def resolve_effective_processor_tool_names(processor: Any) -> list[str]:
    """Resolve effective tool refs from a processor-like object.

    Processor persistence drift can leave the same bindable tools split across
    ``processor.allowed_tools`` and ``processor.config.tools``. Runtime/tool-facing
    consumers should use this helper instead of reading one field directly.
    """
    allowed_tools = getattr(processor, "allowed_tools", None)
    config = getattr(processor, "config", None)
    return resolve_effective_allowed_tool_names(allowed_tools, config if isinstance(config, dict) else None)


def is_tool_name_allowed(tool_name: str | None, allowed_tools: list[str] | None) -> bool:
    """Return whether a tool name is allowed by the shared allowed_tools contract."""
    normalized_tool_name = canonicalize_tool_name(tool_name)
    normalized_allowed_tools = normalize_allowed_tool_names(allowed_tools)
    if not normalized_tool_name or not normalized_allowed_tools:
        return False

    for allowed_tool in normalized_allowed_tools:
        if normalized_tool_name == allowed_tool:
            return True

        if allowed_tool.endswith(".*"):
            prefix = allowed_tool[:-2]
            if normalized_tool_name.startswith(prefix + "."):
                return True

    return False
