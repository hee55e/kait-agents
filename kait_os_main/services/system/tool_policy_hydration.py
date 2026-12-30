"""Common operation policy hydration registry for DB-detached tool execution.

Public manuals declare only ``policy.policy_domain``. This service owns the
private hydrator registry and returns a generic immutable envelope; concrete
tool handlers never receive a live policy database session.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Awaitable, Callable

from kait_os_main.core.interfaces.tool_policy import ToolPolicySnapshot

PolicyMapping = Mapping[str, object]
PolicyDict = dict[str, object]
PolicyHydrator = Callable[[PolicyDict], Awaitable[object]]
PolicyActivationGate = Callable[[PolicyDict], bool]
PolicyResourceAdmitter = Callable[[PolicyDict, PolicyDict], Awaitable[None]]


async def _hydrate_filesystem(context: PolicyDict) -> object:
    from kait_os_main.services.system.config_provider import (
        create_filesystem_policy_snapshot,
        load_filesystem_config,
    )

    config = await load_filesystem_config(context)
    return create_filesystem_policy_snapshot(config)


def _canonical_policy_args(
    manual: PolicyMapping | None,
    args: PolicyMapping | None,
) -> PolicyDict:
    canonical = dict(args or {})
    metadata = manual.get("metadata") if isinstance(manual, Mapping) else None
    action_contract = metadata.get("action_contract") if isinstance(metadata, Mapping) else None
    if isinstance(action_contract, Mapping) and str(action_contract.get("style") or "").strip().lower() == "fixed":
        fixed_action = str(action_contract.get("action") or "").strip().lower()
        if fixed_action:
            canonical["action"] = fixed_action
    return canonical


def _ai_network_local_attachments_gate(args: PolicyDict) -> bool:
    from kait_os_main.tools.handlers.agent.delegation.policy import call_uses_local_filesystem

    return bool(call_uses_local_filesystem(args))


async def _admit_ai_network_local_attachments(
    args: PolicyDict, context: PolicyDict
) -> None:
    from kait_os_main.tools.handlers.agent.delegation.policy import admit_local_filesystem_resources

    await admit_local_filesystem_resources(args, context)


def _generate_local_resources_gate(args: PolicyDict) -> bool:
    from kait_os_main.core.generate_direct.policy import call_uses_local_filesystem

    return bool(call_uses_local_filesystem(args))


async def _admit_generate_local_resources(
    args: PolicyDict, context: PolicyDict
) -> None:
    from kait_os_main.core.generate_direct.policy import admit_local_filesystem_resources

    await admit_local_filesystem_resources(args, context)


def _assets_local_filesystem_gate(args: PolicyDict) -> bool:
    from kait_os_main.services.assets.policy import call_uses_local_filesystem

    return bool(call_uses_local_filesystem(args))


async def _admit_assets_local_filesystem(
    args: PolicyDict,
    context: PolicyDict,
) -> None:
    from kait_os_main.services.assets.policy import admit_local_filesystem_resources

    await admit_local_filesystem_resources(args, context)


def _browser_local_upload_gate(args: PolicyDict) -> bool:
    from kait_os_main.services.browser.form_controls import call_uses_local_filesystem

    return bool(call_uses_local_filesystem(args))


async def _admit_browser_local_upload(
    args: PolicyDict,
    context: PolicyDict,
) -> None:
    from kait_os_main.services.browser.form_controls import admit_local_filesystem_resources

    await admit_local_filesystem_resources(args, context)


def _video_editing_filesystem_gate(args: PolicyDict) -> bool:
    from kait_os_main.core.video_editing_direct.policy import call_uses_local_filesystem

    return bool(call_uses_local_filesystem(args))


async def _admit_video_editing_filesystem(
    args: PolicyDict,
    context: PolicyDict,
) -> None:
    from kait_os_main.core.video_editing_direct.policy import admit_local_filesystem_resources

    await admit_local_filesystem_resources(args, context)


_POLICY_ACTIVATION_GATES: Mapping[str, PolicyActivationGate] = MappingProxyType(
    {
        "ai_network_local_attachments": _ai_network_local_attachments_gate,
        "assets_local_filesystem": _assets_local_filesystem_gate,
        "browser_local_upload": _browser_local_upload_gate,
        "generate_local_resources": _generate_local_resources_gate,
        "video_editing_filesystem": _video_editing_filesystem_gate,
    }
)

_POLICY_RESOURCE_ADMITTERS: Mapping[str, PolicyResourceAdmitter] = MappingProxyType(
    {
        "ai_network_local_attachments": _admit_ai_network_local_attachments,
        "assets_local_filesystem": _admit_assets_local_filesystem,
        "browser_local_upload": _admit_browser_local_upload,
        "generate_local_resources": _admit_generate_local_resources,
        "video_editing_filesystem": _admit_video_editing_filesystem,
    }
)

_POLICY_HYDRATORS: Mapping[str, PolicyHydrator] = MappingProxyType(
    {"filesystem": _hydrate_filesystem}
)


def get_tool_policy_domain(manual: PolicyMapping | None) -> str | None:
    """Return the normalized public policy domain declared by a tool manual."""

    if not isinstance(manual, Mapping):
        return None
    policy = manual.get("policy")
    if not isinstance(policy, Mapping):
        return None
    value = str(policy.get("policy_domain") or "").strip().lower()
    return value or None


def requires_tool_policy_hydration(
    manual: PolicyMapping | None,
    args: PolicyMapping | None = None,
) -> bool:
    """Whether this call needs the manual's operation-scoped policy snapshot.

    Protocol/provider identity and generic field names never activate a policy.
    A trusted manual may name a private gate which decides from the canonical
    call arguments whether this particular action references the protected
    host resource.
    """

    domain = get_tool_policy_domain(manual)
    if domain is None:
        return False
    raw_policy = manual.get("policy") if isinstance(manual, Mapping) else None
    policy = raw_policy if isinstance(raw_policy, Mapping) else {}
    gate_name = str(policy.get("activation_gate") or "").strip()
    if not gate_name:
        return True
    gate = _POLICY_ACTIVATION_GATES.get(gate_name)
    if gate is None:
        raise RuntimeError(f"No policy activation gate registered: {gate_name}")
    return bool(gate(_canonical_policy_args(manual, args)))


async def hydrate_tool_policy_snapshot(
    manual: PolicyMapping,
    context: PolicyMapping,
) -> ToolPolicySnapshot | None:
    """Hydrate the declared domain; unknown domains fail closed."""

    domain = get_tool_policy_domain(manual)
    if not domain:
        return None
    hydrator = _POLICY_HYDRATORS.get(domain)
    if hydrator is None:
        raise RuntimeError(f"No policy hydrator registered for domain: {domain}")
    if context.get("user_id") is None:
        raise RuntimeError(f"Policy hydration requires user identity for domain: {domain}")
    return ToolPolicySnapshot(domain=domain, payload=await hydrator(dict(context)))


async def admit_tool_policy_resources(
    manual: PolicyMapping,
    args: PolicyMapping,
    context: PolicyMapping,
) -> None:
    """Admit resolved host resources for an activated trusted manual gate."""

    if not requires_tool_policy_hydration(manual, args):
        return
    raw_policy = manual.get("policy") if isinstance(manual, Mapping) else None
    policy = raw_policy if isinstance(raw_policy, Mapping) else {}
    gate_name = str(policy.get("activation_gate") or "").strip()
    if not gate_name:
        return
    admitter = _POLICY_RESOURCE_ADMITTERS.get(gate_name)
    if admitter is None:
        raise RuntimeError(f"No policy resource admitter registered: {gate_name}")
    await admitter(_canonical_policy_args(manual, args), dict(context))


__all__ = [
    "admit_tool_policy_resources",
    "get_tool_policy_domain",
    "hydrate_tool_policy_snapshot",
    "requires_tool_policy_hydration",
]
