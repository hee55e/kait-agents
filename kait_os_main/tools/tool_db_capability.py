"""Canonical resolver for a tool's operation-scoped database capability."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kait_os_main.config.provider_contract import normalize_provider_type
from kait_os_main.tools.handlers.registry import get_required_extras

_DB_REQUIRED_HANDLER_EXTRA = "db"
RequiredExtrasResolver = Callable[[str], object]


def _manual_metadata(manual: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(manual, dict):
        return {}
    metadata = manual.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


_DETACHED_POLICY_DOMAINS = frozenset({"filesystem"})


def _policy_domain(manual: dict[str, Any] | None) -> str | None:
    if not isinstance(manual, dict):
        return None
    policy = manual.get("policy")
    if not isinstance(policy, dict):
        return None
    value = str(policy.get("policy_domain") or "").strip().lower()
    return value or None


def _has_operation_policy_gate(manual: dict[str, Any] | None) -> bool:
    if not isinstance(manual, dict):
        return False
    policy = manual.get("policy")
    if not isinstance(policy, dict):
        return False
    return bool(str(policy.get("activation_gate") or "").strip())


def tool_policy_execution_requires_live_db(manual: dict[str, Any] | None) -> bool:
    """Return whether a policy-protected tool must keep DB for handler execution.

    Whole-domain filesystem facades hydrate ACL and then intentionally detach;
    an activation-gated mixed-capability tool may protect only selected host
    resources while its handler still owns DB-backed work (for example
    ``ai_network`` delegation state).
    """

    domain = _policy_domain(manual)
    return bool(
        resolve_tool_requires_db(manual) is True
        and domain in _DETACHED_POLICY_DOMAINS
        and _has_operation_policy_gate(manual)
    )


def _explicit_requires_db(manual: dict[str, Any] | None) -> bool | None:
    metadata = _manual_metadata(manual)
    requires_db = metadata.get("requires_db")
    if isinstance(requires_db, bool):
        return requires_db
    if isinstance(manual, dict):
        requires_db = manual.get("requires_db")
        if isinstance(requires_db, bool):
            return requires_db
    return None



def _action_scoped_requires_db(
    manual: dict[str, Any] | None,
    tool_args: dict[str, Any] | None,
) -> bool | None:
    metadata = _manual_metadata(manual)
    declared = metadata.get("requires_db_actions")
    if declared is None:
        return None
    if not isinstance(declared, (list, tuple, set, frozenset)):
        return True

    actions = {
        str(item).strip().lower()
        for item in declared
        if str(item).strip()
    }
    if not actions:
        return False
    if not isinstance(tool_args, dict):
        return True
    action = str(tool_args.get("action") or "").strip().lower()
    if not action:
        return True
    return action in actions


def _provider_types(manual: dict[str, Any] | None) -> set[str]:
    if not isinstance(manual, dict):
        return set()
    provider = manual.get("tool_provider")
    if not isinstance(provider, dict):
        return set()
    raw_provider_type = provider.get("provider_type")
    values = raw_provider_type if isinstance(raw_provider_type, list) else [raw_provider_type]
    resolved: set[str] = set()
    for value in values:
        normalized = normalize_provider_type(value if isinstance(value, str) else None)
        if normalized:
            resolved.add(normalized)
    return resolved


def _normalize_required_extras(value: object) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, (list, tuple, set, frozenset)):
        return {str(item) for item in value}
    return set()


def resolve_tool_requires_db(
    manual: dict[str, Any] | None,
    *,
    required_extras_resolver: RequiredExtrasResolver | None = None,
) -> bool | None:
    """Return the public DB capability declared by the tool or its handler.

    Precedence:
    1. Tool manual ``metadata.requires_db`` / legacy top-level ``requires_db``.
    2. Handler manifest/class ``required_extras`` containing ``"db"``.
    3. ``None`` when the public capability is undeclared.

    The resolver does not infer DB use from provider names, action names, or the
    parallel-tools feature flag. Callers own the fail-closed policy for unknowns.
    """
    explicit = _explicit_requires_db(manual)
    if explicit is not None:
        return explicit

    provider_types = _provider_types(manual)
    if not provider_types:
        return None

    resolver = required_extras_resolver or get_required_extras
    try:
        for provider_type in sorted(provider_types):
            extras = _normalize_required_extras(resolver(provider_type))
            if _DB_REQUIRED_HANDLER_EXTRA in extras:
                return True
    except Exception:
        return None

    # Absence of ``db`` is not an explicit negative capability. Unknown tools
    # still need the caller's fail-closed parallel policy.
    return None


__all__ = [
    "resolve_tool_requires_db",
    "requires_tool_db_operation_scope",
    "tool_policy_execution_requires_live_db",
]


def requires_tool_db_operation_scope(
    manual: dict[str, Any] | None,
    *,
    tool_args: dict[str, Any] | None = None,
    required_extras_resolver: RequiredExtrasResolver | None = None,
) -> bool:
    """Resolve the canonical operation-scoped DB requirement for a tool call.

    Explicit whole-tool capability remains authoritative. An optional
    ``metadata.requires_db_actions`` list narrows operation scope when action
    arguments are available and fails closed when the action is unknown.
    Unknown tools keep the established execution policy: fail closed when
    parallel tool execution is enabled, but do not create a new session for
    serial execution.
    """

    requires_db = resolve_tool_requires_db(
        manual,
        required_extras_resolver=required_extras_resolver,
    )
    if requires_db is not None:
        return requires_db

    action_requires_db = _action_scoped_requires_db(manual, tool_args)
    if action_requires_db is not None:
        return action_requires_db

    provider = manual.get("tool_provider") if isinstance(manual, dict) else None
    provider_type = provider.get("provider_type") if isinstance(provider, dict) else None
    if provider_type != "native":
        return False
    metadata = _manual_metadata(manual)
    if not metadata.get("db_capability_unknown"):
        return False

    from kait_os_main.config.runtime.executor import ExecutorConfig as RuntimeExecutorConfig

    if not RuntimeExecutorConfig.ENABLE_PARALLEL_TOOLS:
        return False
    if bool(metadata.get("share_db_session")):
        return False
    if bool(metadata.get("disable_db_session_isolation")) or bool(metadata.get("no_db_session_isolation")):
        return False
    return True
