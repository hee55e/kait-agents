"""Shared tool-name alias normalization.

Runtime/contract 경계에서 legacy tool name을 canonical name으로 수렴하기 위한
단일 진실 소스(SSOT) 유틸리티.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType

from kait_os_main.tools.tool_naming import build_custom_tool_aliases, namespace_request_custom_tool_name

CORPUS_CANONICAL_TOOL_NAME = "corpus"
SHELL_CANONICAL_TOOL_NAME = "shell"

_CORPUS_ALIAS_NAMES = {
    CORPUS_CANONICAL_TOOL_NAME,
    "corpus_list",
    "corpus_read",
    "corpus_write",
    "corpus_edit",
    "corpus_delete",
    "corpus_context_projection",
    "corpus_set_active",
    # wildcard aliases occasionally stored in allowed_tools
    "corpus*",
    "corpus_*",
    "corpus.*",
}

_SHELL_DOTTED_ALIAS_NAMES = {
    "shell.run",
    "shell.run_and_wait",
    "shell.status",
    "shell.logs",
    "shell.input",
    "shell.kill",
}

# ai_network facade action -> AI-network primitive tool (single declaration).
#
# The value is the primitive tool that owns the same capability and therefore
# also the AI_NETWORK_CONFIG ``dangerous_actions`` policy key for that action
# (tools/handlers/agent/network_policy.py imports this table; never copy it).
# Registering a new facade action here is mandatory: drift gates compare the
# keys with the ai_network action enum and the facade dispatcher.
AI_NETWORK_FACADE_TOOL_NAME = "ai_network"
AI_NETWORK_ACTION_PRIMITIVE_TOOL: Mapping[str, str] = MappingProxyType(
    {
        "lookup": "scan_intelligence_network",
        "delegate": "delegate_task",
        "delegate_batch": "delegate_task",
        "continue_ticket": "delegate_task",
        "fetch_result": "fetch_delegation_result",
        "collect_batch": "fetch_delegation_result",
        "open_tickets": "fetch_delegation_result",
        "list_tickets": "fetch_delegation_result",
        "list_queue": "fetch_delegation_result",
        # Stopping one's own delegated ticket is the same capability as the
        # primitive fetch_delegation_result(request_cancel_if_processing=true):
        # same policy key and switches, and authorization-equivalent (an Owner
        # deny/ask on either name reaches the other).
        "cancel": "fetch_delegation_result",
    }
)
# Metadata-only facade actions. They share the fetch policy key for
# AI_NETWORK_CONFIG, but the primitive cannot perform them, so an Owner rule on
# them has no alias to leak through and they are not authorization-equivalent.
AI_NETWORK_AUTHORIZATION_EQUIVALENCE_EXCLUDED_ACTIONS = frozenset(
    {"open_tickets", "list_tickets", "list_queue"}
)


def _normalize_authorization_target_part(value: object) -> str | None:
    text = str(value or "").strip().lower()
    return text or None


def authorization_equivalent_targets(
    tool_name: str | None,
    action: str | None,
) -> tuple[tuple[str, str | None], ...]:
    """Return the other names of the same capability for Owner authorization.

    Equivalence is pairwise between the ai_network facade and its primitives:
    ``(ai_network, <action>)`` <-> ``(<primitive>, None)``. Facade sibling
    actions are never equivalent to each other, so a rule on one action never
    spreads to another action. Primitive tools match regardless of any action
    argument. Unknown tools return ``()``.
    """

    tool = _normalize_authorization_target_part(tool_name)
    resolved_action = _normalize_authorization_target_part(action)
    if tool is None:
        return ()
    if tool == AI_NETWORK_FACADE_TOOL_NAME:
        if resolved_action is None or resolved_action in AI_NETWORK_AUTHORIZATION_EQUIVALENCE_EXCLUDED_ACTIONS:
            return ()
        primitive = AI_NETWORK_ACTION_PRIMITIVE_TOOL.get(resolved_action)
        return ((primitive, None),) if primitive else ()
    return tuple(
        (AI_NETWORK_FACADE_TOOL_NAME, facade_action)
        for facade_action, primitive in AI_NETWORK_ACTION_PRIMITIVE_TOOL.items()
        if primitive == tool and facade_action not in AI_NETWORK_AUTHORIZATION_EQUIVALENCE_EXCLUDED_ACTIONS
    )


def canonicalize_tool_name(name: str | None) -> str:
    """Return canonical tool name for known aliases."""
    raw = str(name or "").strip()
    if not raw:
        return ""

    lowered = raw.lower()
    if lowered in _CORPUS_ALIAS_NAMES:
        return CORPUS_CANONICAL_TOOL_NAME
    if lowered in _SHELL_DOTTED_ALIAS_NAMES:
        return SHELL_CANONICAL_TOOL_NAME

    return raw


def normalize_tool_name_list(tool_names: Iterable[str] | None) -> list[str]:
    """Trim + canonicalize + dedupe while preserving order."""
    seen: set[str] = set()
    normalized: list[str] = []
    for item in tool_names or []:
        name = canonicalize_tool_name(str(item).strip())
        if not name or name in seen:
            continue
        seen.add(name)
        normalized.append(name)
    return normalized


def canonicalize_custom_tool_aliases(name: str) -> list[str]:
    """Return request scoped alias candidates for custom tools."""
    canonical_name = namespace_request_custom_tool_name(name)
    return build_custom_tool_aliases(canonical_name=canonical_name, original_name=name)


def build_request_scoped_custom_tool_names(name: str) -> list[str]:
    """Return canonical custom tool name plus request aliases without duplicates."""
    canonical_name = namespace_request_custom_tool_name(name)
    aliases = canonicalize_custom_tool_aliases(name)
    if canonical_name not in aliases:
        aliases.insert(0, canonical_name)

    seen: set[str] = set()
    deduped: list[str] = []
    for alias_name in aliases:
        if alias_name in seen:
            continue
        seen.add(alias_name)
        deduped.append(alias_name)

    return deduped


def resolve_tool_lookup_candidates(name: str | None) -> list[str]:
    """Return ordered candidate names for a tool lookup."""
    candidates: list[str] = []
    seen: set[str] = set()

    def add(value: str | None) -> None:
        candidate = str(value or "").strip()
        if not candidate or candidate in seen:
            return
        seen.add(candidate)
        candidates.append(candidate)

    raw_name = str(name or "").strip()
    if not raw_name:
        return candidates

    canonical = canonicalize_tool_name(raw_name)

    add(raw_name)
    add(canonical)

    if not raw_name.startswith("workspace_"):
        add(f"workspace_{raw_name}")

    if canonical and not canonical.startswith("workspace_"):
        add(f"workspace_{canonical}")

    return candidates


def coerce_aliases(aliases: object) -> list[str] | None:
    if aliases is None:
        return None

    if isinstance(aliases, str):
        aliases = [aliases]

    if not isinstance(aliases, list | tuple | set | frozenset):
        return None

    normalized: list[str] = []
    seen: set[str] = set()
    for alias in aliases:
        if alias is None:
            continue
        value = str(alias).strip()
        if not value or value in seen:
            continue
        seen.add(value)
        normalized.append(value)

    return normalized or None


__all__ = [
    "AI_NETWORK_ACTION_PRIMITIVE_TOOL",
    "AI_NETWORK_AUTHORIZATION_EQUIVALENCE_EXCLUDED_ACTIONS",
    "AI_NETWORK_FACADE_TOOL_NAME",
    "CORPUS_CANONICAL_TOOL_NAME",
    "SHELL_CANONICAL_TOOL_NAME",
    "authorization_equivalent_targets",
    "canonicalize_tool_name",
    "normalize_tool_name_list",
    "canonicalize_custom_tool_aliases",
    "build_request_scoped_custom_tool_names",
    "resolve_tool_lookup_candidates",
    "coerce_aliases",
]
