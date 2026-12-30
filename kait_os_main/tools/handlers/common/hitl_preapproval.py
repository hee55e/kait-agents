"""HITL preapproval matching helpers for native tool handlers.

Legacy ``skip_hitl``/``approved_tool_names`` matching remains available for
compatibility. Exact current-dispatch approval is validated through the shared
``ApprovalPolicyService`` owner so a Tool-Gate-approved replay can cross the
handler boundary without exposing the reusable approval input capability.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def is_hitl_preapproved(
    context: Mapping[str, Any] | None,
    tool_name: str,
    *,
    action: str | None = None,
    allow_action_tokens: bool = False,
    approval_args: Mapping[str, Any] | None = None,
) -> bool:
    """Return whether a handler-local HITL requirement is preapproved.

    ``allow_action_tokens=False`` preserves primitive tool-name-exact behavior.
    ``allow_action_tokens=True`` additionally accepts ``tool_name:action`` and
    bare ``action`` tokens for action-facade handlers. When ``approval_args`` is
    supplied, current-dispatch exact approval is checked before legacy tokens.
    """

    if not isinstance(context, Mapping):
        context = {}
    if isinstance(approval_args, Mapping):
        from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService

        if ApprovalPolicyService().is_active_exact_action_approved(
            tool_name,
            dict(approval_args),
            dict(context),
        ):
            return True
    if bool(context.get("skip_hitl")):
        return True

    approved_tool_names = context.get("approved_tool_names") or []
    try:
        approved = set(approved_tool_names)
    except TypeError:
        return False

    if tool_name in approved:
        return True
    if not allow_action_tokens or action is None:
        return False
    return f"{tool_name}:{action}" in approved or action in approved


__all__ = ["is_hitl_preapproved"]
