"""Server-owned admission evidence for authenticated direct UTCP HTTP execution."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping
from uuid import UUID
from kait_os_main.core.permissions.capability_profile import (
    CLOUD_STRICT_HOST_TOOL_NAMES,
    PROFILE_CLOUD_STRICT,
)


from kait_os_main.core.common.uuid_utils import resolve_user_uuid


_AUTHENTICATED_PRODUCT_TOOL_NAMES = frozenset(
    {
        "ai_network",
        "generate",
        "world",
    }
)
_CLIENT_LOCAL_HOST_TOOL_NAMES = frozenset(
    {
        "shell",
        # Studio/Codex host-process/filesystem compatibility facades.
        "command_status",
        "exec_command",
        "list",
        "read",
        "search",
        "session_status",
        "write_stdin",
    }
)
# Admission reaches the policy-owning handler; it is not action preapproval.
_CLIENT_LOCAL_POLICY_SURFACE_ACTIONS = {
    "ai_manager": frozenset({"handshake", "catalog", "provision"}),
}
# The authenticated approval gateway, not plain /utcp/execute, may enter the SIWC split flow.
_AI_MANAGER_APPROVAL_ACTIONS = frozenset({"plan", "apply", "test"})
_EVIDENCE_SEAL = object()


@dataclass(frozen=True, slots=True)
class UtcpDirectAdmissionEvidence:
    tool_name: str
    user_id: UUID
    mode: str
    profile_name: str
    caller_ai_id: UUID | None
    _seal: object
    action: str | None = None


def _normalize_tool_name(value: Any) -> str:
    return str(value or "").strip().lower()


def _is_admin_user(user: Any) -> bool:
    if isinstance(user, Mapping):
        return bool(user.get("is_admin", False))
    return bool(getattr(user, "is_admin", False))


def _active_profile_name() -> str:
    from kait_os_main.core.permissions.capability_profile import get_active_capability_profile

    return str(get_active_capability_profile().name or "").strip().lower()


def _issue(
    *,
    tool_name: str,
    user_id: UUID,
    mode: str,
    profile_name: str,
    caller_ai_id: UUID | None = None,
    action: str | None = None,
) -> UtcpDirectAdmissionEvidence:
    return UtcpDirectAdmissionEvidence(
        tool_name=_normalize_tool_name(tool_name),
        user_id=user_id,
        mode=mode,
        profile_name=profile_name,
        caller_ai_id=caller_ai_id,
        _seal=_EVIDENCE_SEAL,
        action=action,
    )


def _configured_bridge_caller_raw() -> str:
    from kait_os_main.core.config import config

    return str(getattr(config, "UTCP_BRIDGE_CALLER_AI_ID", "") or "").strip()


async def _resolve_bridge_caller_ai(*, db: Any, user_id: UUID) -> tuple[UUID | None, str]:
    """Resolve the server-configured caller AI principal for this surface.

    The value is deployment config (same trust model as the KAIT-as-MCP
    configured principal), never client-supplied request data, and it only ever
    binds after it resolves to an AI instance owned by the authenticated user.

    The principal belongs to one owner, while this surface serves every
    authenticated user of the deployment. A user who does not own it is simply
    not the bridge: no caller identity is bound for them and the surface behaves
    exactly as it does with the setting empty. Denying them instead would let a
    single-owner setting brick every other account's direct tool calls without
    protecting anything - delegation stays fail-closed on identityless calls
    (`missing_caller_ai_provenance`) either way.

    A configuration this process cannot verify at all (malformed value, or no
    db session to check ownership with) still fails the whole admission closed.
    """
    raw = _configured_bridge_caller_raw()
    if not raw:
        return None, ""
    try:
        caller_ai_id = UUID(raw)
    except (TypeError, ValueError):
        return None, "configured bridge caller AI principal is malformed"
    if db is None:
        return None, "database session is required to verify the configured bridge caller AI principal"

    from kait_os_main.crud.ai.crud_cognitive_architecture import get_ai_instance

    caller_ai = await get_ai_instance(db, caller_ai_id, user_id)
    if caller_ai is None:
        # Not this user's principal. Foreign and missing instances stay
        # indistinguishable by design, and neither one is ever bound.
        return None, ""
    return caller_ai_id, ""


async def admit_utcp_direct_execution(
    *,
    db: Any,
    user: Any,
    tool_name: Any,
    tool_args: Mapping[str, Any] | None = None,
    direct_approval_context: Any = None,
) -> tuple[UtcpDirectAdmissionEvidence | None, str]:
    """Authorize one direct HTTP execution without trusting client-supplied metadata."""
    normalized_tool_name = _normalize_tool_name(tool_name)
    user_id = resolve_user_uuid(user)
    if not normalized_tool_name:
        return None, "tool_name is required"
    if user_id is None:
        return None, "valid authenticated user identity is required"

    profile_name = _active_profile_name()
    if profile_name == PROFILE_CLOUD_STRICT and normalized_tool_name in CLOUD_STRICT_HOST_TOOL_NAMES:
        return None, "Host process tools are unavailable in the cloud_strict profile"


    from kait_os_main.tools.tool_registry import get_utcp_manual
    from kait_os_main.tools.tool_visibility import is_internal_generate_dependency_manual

    manual = get_utcp_manual(normalized_tool_name, enforce_policy=False)
    if is_internal_generate_dependency_manual(manual):
        return None, "tool is reserved for internal Generate dependency execution"

    caller_ai_id, caller_error = await _resolve_bridge_caller_ai(db=db, user_id=user_id)
    if caller_error:
        return None, caller_error

    if _is_admin_user(user):
        return _issue(
            tool_name=normalized_tool_name,
            user_id=user_id,
            mode="admin",
            profile_name=profile_name,
            caller_ai_id=caller_ai_id,
        ), ""

    if normalized_tool_name in _AUTHENTICATED_PRODUCT_TOOL_NAMES:
        return _issue(
            tool_name=normalized_tool_name,
            user_id=user_id,
            mode="authenticated_product",
            profile_name=profile_name,
            caller_ai_id=caller_ai_id,
        ), ""

    action = str(tool_args.get("action") or "").strip().lower() if isinstance(tool_args, Mapping) else ""
    if (profile_name == "client_local"
            and action in _CLIENT_LOCAL_POLICY_SURFACE_ACTIONS.get(normalized_tool_name, ())):
        return _issue(
            tool_name=normalized_tool_name,
            user_id=user_id,
            mode="client_local_policy_surface",
            profile_name=profile_name,
            caller_ai_id=caller_ai_id,
            action=action,
        ), ""

    if profile_name == "client_local" and normalized_tool_name == "ai_manager" and action in _AI_MANAGER_APPROVAL_ACTIONS:
        from .direct_tool_approval import get_direct_approval_context

        if get_direct_approval_context({"_direct_approval_context": direct_approval_context}) is not None:
            return _issue(tool_name=normalized_tool_name, user_id=user_id,
                          mode="client_local_ai_manager_approval", profile_name=profile_name,
                          caller_ai_id=caller_ai_id, action=action), ""

    if normalized_tool_name in _CLIENT_LOCAL_HOST_TOOL_NAMES and profile_name == "client_local":
        return _issue(
            tool_name=normalized_tool_name,
            user_id=user_id,
            mode="client_local_host",
            profile_name=profile_name,
            caller_ai_id=caller_ai_id,
        ), ""

    if db is None:
        return None, "database session is required for user-tool entitlement"

    from kait_os_main.crud.user.crud_user_tools import get_user_tool_by_name

    user_tool = await get_user_tool_by_name(
        db=db,
        user_id=user_id,
        tool_name=str(tool_name or "").strip(),
    )
    if user_tool is None or not bool(getattr(user_tool, "is_active", False)):
        return None, "tool is not entitled for direct HTTP execution"

    return _issue(
        tool_name=normalized_tool_name,
        user_id=user_id,
        mode="user_tool",
        profile_name=profile_name,
        caller_ai_id=caller_ai_id,
    ), ""


def validate_utcp_direct_admission(
    evidence: Any,
    *,
    tool_name: Any,
    user: Any,
    tool_args: Mapping[str, Any] | None = None,
) -> bool:
    """Validate identity-bound, process-local evidence at the canonical executor gate."""
    if not isinstance(evidence, UtcpDirectAdmissionEvidence):
        return False
    if evidence._seal is not _EVIDENCE_SEAL:
        return False
    if evidence.tool_name != _normalize_tool_name(tool_name):
        return False
    user_id = resolve_user_uuid(user)
    if user_id is None or evidence.user_id != user_id:
        return False
    if evidence.profile_name != _active_profile_name():
        return False
    if evidence.mode == "authenticated_product":
        return evidence.tool_name in _AUTHENTICATED_PRODUCT_TOOL_NAMES
    if evidence.mode == "client_local_policy_surface":
        action = str(tool_args.get("action") or "").strip().lower() if isinstance(tool_args, Mapping) else ""
        return (
            evidence.profile_name == "client_local"
            and evidence.action == action
            and action in _CLIENT_LOCAL_POLICY_SURFACE_ACTIONS.get(evidence.tool_name, ())
        )
    if evidence.mode == "client_local_ai_manager_approval":
        action = str(tool_args.get("action") or "").strip().lower() if isinstance(tool_args, Mapping) else ""
        return (evidence.profile_name == "client_local" and evidence.tool_name == "ai_manager"
                and evidence.action == action and action in _AI_MANAGER_APPROVAL_ACTIONS)
    if evidence.mode == "client_local_host":
        return evidence.tool_name in _CLIENT_LOCAL_HOST_TOOL_NAMES and evidence.profile_name == "client_local"
    return evidence.mode in {"admin", "user_tool"}


__all__ = [
    "UtcpDirectAdmissionEvidence",
    "admit_utcp_direct_execution",
    "validate_utcp_direct_admission",
]
