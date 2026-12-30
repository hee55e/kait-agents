"""
Tool Policy (Global Guardrail)

목적:
- Tool Registry(LLM 노출)와 Tool Executor(실행)에서 동일한 정책 판단을 재사용한다.
- per-user ToolPermissionService(선택/승인 정책)와 별개로, "런타임 프로필" 기반의
  전역 정책(deny by profile)을 제공한다.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from kait_os_main.services.system.config_provider import should_hide_native_connector_manual

from kait_os_main.core.permissions.capability_profile import (
    CapabilityProfile,
    get_active_capability_profile,
)


@dataclass(frozen=True, slots=True)
class ToolPolicyTarget:
    tool_name: str
    category: str | None
    category_candidates: tuple[str, ...]
    provider_type: str | None = None
    has_embedded_code: bool = False

    @classmethod
    def from_manual(
        cls,
        manual: Mapping[str, object] | None,
        *,
        tool_name: str | None = None,
    ) -> "ToolPolicyTarget":
        manual_map: Mapping[str, object] = manual or {}
        normalized_name = str(tool_name or manual_map.get("name") or "").strip()
        category = _get_category(manual_map)
        category_candidates = _category_candidates(category)
        provider_value = manual_map.get("tool_provider")
        provider = provider_value if isinstance(provider_value, Mapping) else {}
        provider_type = str(provider.get("provider_type", "")).strip().lower() or None
        has_embedded_code = "code" in manual_map
        return cls(
            tool_name=normalized_name,
            category=category,
            category_candidates=category_candidates,
            provider_type=provider_type,
            has_embedded_code=has_embedded_code,
        )


@dataclass(frozen=True, slots=True)
class ToolPolicyDecision:
    allowed: bool
    reason: str
    profile: str
    rule: str = "default_allow"
    target: ToolPolicyTarget | None = None

    @classmethod
    def allow(
        cls,
        *,
        reason: str,
        profile: str,
        rule: str = "default_allow",
        target: ToolPolicyTarget | None = None,
    ) -> "ToolPolicyDecision":
        return cls(allowed=True, reason=reason, profile=profile, rule=rule, target=target)

    @classmethod
    def deny(
        cls,
        *,
        reason: str,
        profile: str,
        rule: str,
        target: ToolPolicyTarget | None = None,
    ) -> "ToolPolicyDecision":
        return cls(allowed=False, reason=reason, profile=profile, rule=rule, target=target)


def _get_category(manual: Mapping[str, object]) -> str | None:
    category = manual.get("category") or manual.get("_category")
    if isinstance(category, str):
        return category.strip().lower()
    return None


def _normalize_category_family(category: str) -> str:
    normalized = category.strip().lower()
    if normalized.startswith("filesystem"):
        return "filesystem"
    if normalized.startswith("self_modify"):
        return "self_modify"
    return normalized


def _category_candidates(category: str | None) -> tuple[str, ...]:
    if not category:
        return ()
    raw = category.strip().lower()
    if not raw:
        return ()
    family = _normalize_category_family(raw)
    if family == raw:
        return (raw,)
    return (raw, family)


def decide_tool_allowed(
    manual: Mapping[str, object] | None,
    *,
    tool_name: str | None = None,
    profile: CapabilityProfile | None = None,
    skip_native_config_hide: bool = False,
) -> ToolPolicyDecision:
    """Profile decision for a manual.

    ``skip_native_config_hide`` leaves out the connector-config hide rule and
    evaluates only the profile rules (the approval gate uses it for an exact
    native stop, which a config that hides the tool must never hold).
    """
    if profile is None:
        profile = get_active_capability_profile()

    if not manual:
        return ToolPolicyDecision.allow(
            reason="no manual (policy skipped)",
            profile=profile.name,
            rule="manual_missing",
            target=ToolPolicyTarget.from_manual(None, tool_name=tool_name),
        )

    target = ToolPolicyTarget.from_manual(manual, tool_name=tool_name)

    denied_category = next((cand for cand in target.category_candidates if cand in profile.category_denylist), None)
    if denied_category:
        return ToolPolicyDecision.deny(
            reason=f"category '{denied_category}' denied by profile",
            profile=profile.name,
            rule="category_denylist",
            target=target,
        )

    if target.tool_name and target.tool_name in profile.tool_denylist:
        return ToolPolicyDecision.deny(
            reason=f"tool '{target.tool_name}' denied by profile",
            profile=profile.name,
            rule="tool_denylist",
            target=target,
        )

    if not skip_native_config_hide and should_hide_native_connector_manual(manual, tool_name=target.tool_name):
        return ToolPolicyDecision.deny(
            reason="native connector config hides this manual",
            profile=profile.name,
            rule="native_connector_config_hidden",
            target=target,
        )

    if not profile.allow_filesystem and "filesystem" in target.category_candidates:
        return ToolPolicyDecision.deny(
            reason="filesystem disabled by profile",
            profile=profile.name,
            rule="filesystem_disabled",
            target=target,
        )

    if not profile.allow_self_modify and "self_modify" in target.category_candidates:
        return ToolPolicyDecision.deny(
            reason="self-modify disabled by profile",
            profile=profile.name,
            rule="self_modify_disabled",
            target=target,
        )

    if not profile.allow_network and target.provider_type in {"http", "https", "websocket", "wss", "ws", "sse", "grpc"}:
        return ToolPolicyDecision.deny(
            reason=f"network tool '{target.provider_type}' disabled by profile",
            profile=profile.name,
            rule="network_disabled",
            target=target,
        )

    if not profile.allow_embedded_code_tools and target.has_embedded_code:
        return ToolPolicyDecision.deny(
            reason="embedded-code tool disabled by profile",
            profile=profile.name,
            rule="embedded_code_disabled",
            target=target,
        )

    return ToolPolicyDecision.allow(reason="allowed", profile=profile.name, target=target)


def should_skip_loading_tool(
    *,
    tool_name: str | None,
    category: str | None = None,
    profile: CapabilityProfile | None = None,
) -> bool:
    """
    Decide whether a tool should be skipped during registry scanning/indexing.

    This is stronger than "hide from LLM": it prevents the tool from being present
    in the in-memory registry at all (cloud strict hardening).
    """
    if profile is None:
        profile = get_active_capability_profile()

    normalized_name = (tool_name or "").strip()
    normalized_category = category.strip().lower() if isinstance(category, str) else None
    category_candidates = _category_candidates(normalized_category)

    if any(cand in profile.category_load_skiplist for cand in category_candidates):
        return True
    if normalized_name and normalized_name in profile.tool_load_skiplist:
        return True
    return False


def should_skip_loading_manual(
    manual: Mapping[str, object] | None,
    *,
    tool_name: str | None = None,
    profile: CapabilityProfile | None = None,
) -> bool:
    if not manual:
        return False
    category = _get_category(manual)
    resolved_name = str(tool_name or manual.get("name") or "").strip()
    return should_skip_loading_tool(tool_name=resolved_name, category=category, profile=profile)
