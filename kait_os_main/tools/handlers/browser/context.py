from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kait_os_main.contracts.browser import BrowserPolicyContract
from kait_os_main.contracts.viewport_authority import derive_viewport_authority_contract


_BROWSER_WORKSPACE_EXPLICIT_CONTEXT_KEYS = ("browser_workspace_id",)
_BROWSER_WORKSPACE_WORLD_CONTEXT_KEYS = ("world_session_id",)
_BROWSER_WORKSPACE_PERSONAL_CONTEXT_KEYS = (
    "session_id",
    "chat_session_id",
    "conversation_id",
)
_BROWSER_WORKSPACE_LEGACY_CONTEXT_KEYS = (
    "storage_namespace",
    "namespace",
)


@dataclass(frozen=True, slots=True)
class BrowserToolScope:
    """Normalized execution scope resolved from tool args and _context."""

    user_id: str | None
    semantic_owner_id: str | None
    operator_ai_id: str | None
    handoff_policy: str | None
    interrupt_policy: str | None
    owner_profile_id: str | None
    bound_ai_id: str | None
    browser_workspace_id: str | None = None


def _normalize_optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _tool_context_value(keys: tuple[str, ...]) -> str | None:
    try:
        from kait_os_main.tools.tool_context import get_tool_execution_context

        tool_context = get_tool_execution_context() or {}
    except Exception:
        tool_context = {}

    for key in keys:
        value = _normalize_optional_text(tool_context.get(key))
        if value is not None:
            return value
    return None


def resolve_browser_workspace_id(context: dict[str, Any] | None) -> str | None:
    """Resolve a stable browser work-session namespace without transient fallbacks.

    Browser workspace identity is independent from user/owner/AI scope. Only
    trusted stable context keys are admitted; execution/request/trace ids,
    user-only fallbacks, and synthetic defaults must never enable isolated
    runtime reuse.
    """

    ctx = context or {}
    context_groups = (
        _BROWSER_WORKSPACE_EXPLICIT_CONTEXT_KEYS,
        _BROWSER_WORKSPACE_WORLD_CONTEXT_KEYS,
        _BROWSER_WORKSPACE_PERSONAL_CONTEXT_KEYS,
        _BROWSER_WORKSPACE_LEGACY_CONTEXT_KEYS,
    )
    for keys in context_groups:
        for key in keys:
            value = _normalize_optional_text(ctx.get(key))
            if value is not None:
                return value
        value = _tool_context_value(keys)
        if value is not None:
            return value
    return None


def _current_processor_identity_value(keys: tuple[str, ...]) -> str | None:
    """Return the executing AI/profile identity from the backend profile SSOT.

    Browser control sessions are owned by the real AI instance that is operating
    the tool.  Subscribing to a visible/user browser tab is not enough to infer
    that control identity, so fall back to the current processor snapshot rather
    than accidentally treating the human user profile as the acting AI.
    """
    try:
        from kait_os_main.tools.tool_context import get_current_processor

        processor = get_current_processor()
    except Exception:
        processor = None
    if processor is None:
        return None
    for key in keys:
        value = None
        if isinstance(processor, dict):
            value = processor.get(key)
        else:
            value = getattr(processor, key, None)
        normalized = _normalize_optional_text(value)
        if normalized is not None:
            return normalized
    return None


def resolve_browser_tool_scope(
    *,
    context: dict[str, Any] | None,
    owner_profile_id: str | None = None,
    owner_id: str | None = None,
    bound_ai_id: str | None = None,
) -> BrowserToolScope:
    ctx = context or {}
    user_id = _normalize_optional_text(ctx.get("user_id")) or _tool_context_value(("user_id",))
    browser_workspace_id = resolve_browser_workspace_id(ctx)
    explicit_owner = (
        _normalize_optional_text(owner_id)
        or _normalize_optional_text(owner_profile_id)
        or _normalize_optional_text(ctx.get("owner_id"))
        or _normalize_optional_text(ctx.get("owner_profile_id"))
        or _normalize_optional_text(ctx.get("ownerProfileId"))
        or _tool_context_value(("owner_id", "owner_profile_id", "ownerProfileId"))
    )
    resolved_bound_ai_id = (
        _normalize_optional_text(bound_ai_id)
        or _normalize_optional_text(ctx.get("bound_ai_id"))
        or _normalize_optional_text(ctx.get("bound_ai_instance_id"))
        or _normalize_optional_text(ctx.get("ai_instance_id"))
        or _normalize_optional_text(ctx.get("target_ai_id"))
        or _tool_context_value(("bound_ai_id", "bound_ai_instance_id", "ai_instance_id", "target_ai_id", "processor_id"))
        or _current_processor_identity_value(("processor_id", "ai_instance_id", "instance_id", "id"))
    )
    explicit_semantic_owner = (
        _normalize_optional_text(ctx.get("semantic_owner_id"))
        or _normalize_optional_text(ctx.get("semanticOwnerId"))
    )
    # Browser control sessions are AI-owned by default.  A visible/user tab may
    # be subscribed by the AI, but the controllable browser session must bind to
    # the executing AI instance from the backend profile/tool-context SSOT.  An
    # explicit owner can still override this for compatibility/admin routing.
    semantic_owner_id = explicit_semantic_owner or explicit_owner or resolved_bound_ai_id or user_id
    default_owner_profile_id = explicit_owner or resolved_bound_ai_id or user_id
    operator_ai_id = (
        _normalize_optional_text(ctx.get("operator_ai_id"))
        or resolved_bound_ai_id
    )
    authority = derive_viewport_authority_contract(
        {
            "spatial_mode": ctx.get("spatial_mode"),
            "authority_profile": ctx.get("authority_profile") or "autonomous_terminal",
            "authority_owner_kind": ctx.get("authority_owner_kind") or "ai_owned",
            "handoff_policy": ctx.get("handoff_policy"),
            "interrupt_policy": ctx.get("interrupt_policy"),
            "semantic_owner_id": semantic_owner_id,
            "operator_ai_id": operator_ai_id,
            "current_user_id": user_id,
            "current_ai_id": resolved_bound_ai_id,
            "owner_profile_id": default_owner_profile_id,
            "bound_ai_id": resolved_bound_ai_id,
        },
        owner_profile_id=default_owner_profile_id,
        bound_ai_id=resolved_bound_ai_id,
    )
    resolved_owner = authority.owner_profile_id or default_owner_profile_id or resolved_bound_ai_id
    resolved_bound = resolved_bound_ai_id or authority.bound_ai_id
    return BrowserToolScope(
        user_id=user_id,
        semantic_owner_id=authority.semantic_owner_id,
        operator_ai_id=authority.operator_ai_id,
        handoff_policy=authority.handoff_policy,
        interrupt_policy=authority.interrupt_policy,
        owner_profile_id=resolved_owner,
        bound_ai_id=resolved_bound,
        browser_workspace_id=browser_workspace_id,
    )


def build_browser_tool_policy(
    *,
    allow_script_execution: bool = False,
    require_visible_attachment: bool = False,
    allow_file_url_navigation: bool = True,
) -> BrowserPolicyContract:
    return BrowserPolicyContract(
        allows_script_execution=allow_script_execution,
        requires_visible_attachment=require_visible_attachment,
        allows_file_url_navigation=allow_file_url_navigation,
    )
