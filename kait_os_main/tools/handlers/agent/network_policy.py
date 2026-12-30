"""Single AI_NETWORK_CONFIG admission gate for the AI-network tools.

Every ai_network facade action and every AI-network primitive handler
(scan_intelligence_network / delegate_task / fetch_delegation_result) asks this
module the same questions in the same order (complete mediation):

1. deny decisions first — master ``enabled``, ``dangerous_actions`` deny, the
   subsystem switch (``scan``/``delegation``/``fetch``.enabled), target category
   prefixes and launch-mode admission; delegate_task also finishes target
   resolution, worker-session ownership, depth/cycle admission, worker
   lifecycle and the attachment count cap, and fetch_delegation_result the
   ticket lookup and the cancel caller check;
2. the human approval (``ask``) last, so a request that would be rejected anyway
   is never shown to a person. Only verdicts that must be re-decided under the
   launch locks (tree concurrency confirmation, busy follow-up, Owner stop /
   approval wait) come after it.

Decision sources stay with their owners: the effective config is parsed by
``services.system.config_provider`` (use-site projection included) and the
per-key decision by ``get_ai_network_policy_for_action``. The facade action ->
policy key table is the single declaration in ``tools/tool_aliases.py``.
Callers keep their own envelopes (facade ``error`` object vs primitive flat
``error_code``); this module only returns ``(message, error_code)`` pairs.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kait_os_main.core.permissions.approval_policy import HITLInterrupt
from kait_os_main.services.system.config_provider import get_ai_network_policy_for_action
from kait_os_main.services.system.config_provider.core import category_allowed_by_prefixes
from kait_os_main.tools.handlers.common.hitl_preapproval import is_hitl_preapproved
from kait_os_main.tools.tool_aliases import AI_NETWORK_ACTION_PRIMITIVE_TOOL

# Facade action -> AI_NETWORK_CONFIG dangerous_actions key. Same object as the
# L1 declaration; a new facade action must be registered there.
AI_NETWORK_POLICY_KEY_BY_ACTION: Mapping[str, str] = AI_NETWORK_ACTION_PRIMITIVE_TOOL

AI_NETWORK_POLICY_DENIED_CODE = "ai_network_policy_denied"
AI_NETWORK_TARGET_DENIED_CODE = "ai_network_target_denied"
AI_NETWORK_EXECUTION_MODE_DENIED_CODE = "ai_network_execution_mode_denied"
AI_NETWORK_ATTACHMENT_COUNT_LIMIT_CODE = "attachment_count_limit_exceeded"

# policy key -> (config section, disabled message, disabled error code)
_SUBSYSTEM_SWITCH_BY_POLICY_KEY: dict[str, tuple[str, str, str]] = {
    "scan_intelligence_network": (
        "scan",
        "AI_NETWORK_CONFIG disabled scan_intelligence_network.",
        "ai_network_scan_disabled",
    ),
    "delegate_task": (
        "delegation",
        "AI_NETWORK_CONFIG disabled delegate_task.",
        "ai_network_delegation_disabled",
    ),
    "fetch_delegation_result": (
        "fetch",
        "AI_NETWORK_CONFIG disabled fetch_delegation_result.",
        "ai_network_fetch_disabled",
    ),
}

# Attachment transport caps carried from AI_NETWORK_CONFIG.delegation into the
# delegation attachment owner (delegation/runtime.convert_attachments_from_paths).
AI_NETWORK_ATTACHMENT_TRANSPORT_CAP_KEYS: tuple[str, ...] = (
    "max_attachment_count",
    "max_attachment_bytes_per_file",
    "max_total_attachment_bytes",
    "max_inline_attachment_bytes",
    "max_parsed_attachment_chars",
)
_ATTACHMENT_TRANSPORT_CAP_FALLBACKS: dict[str, int] = {
    "max_attachment_count": 20,
    "max_attachment_bytes_per_file": 50 * 1024 * 1024,
    "max_total_attachment_bytes": 100 * 1024 * 1024,
    "max_inline_attachment_bytes": 50 * 1024 * 1024,
}


def ai_network_policy_key_for_action(action: str | None) -> str | None:
    """Return the AI_NETWORK_CONFIG policy key for one facade action."""

    return AI_NETWORK_POLICY_KEY_BY_ACTION.get(str(action or "").strip().lower())


def ai_network_master_switch_denial(config: Any, *, subject: str) -> tuple[str, str] | None:
    """Deny everything when AI_NETWORK_CONFIG.enabled is false."""

    if config is not None and getattr(config, "enabled", True) is False:
        return (
            f"AI_NETWORK_CONFIG disabled the AI network; {subject} is denied.",
            AI_NETWORK_POLICY_DENIED_CODE,
        )
    return None


def ai_network_policy_denial(
    config: Any,
    *,
    policy_key: str,
    denied_subject: str,
    check_subsystem: bool = False,
) -> tuple[str, str] | None:
    """Return the deny decision for one policy key, or None when not denied.

    ``denied_subject`` completes ``"AI_NETWORK_CONFIG denied <subject>."`` so every
    surface keeps its established message. ``check_subsystem`` also applies the
    policy key's ``<section>.enabled`` switch (fetch.enabled only guards surfaces
    that return worker result bodies).
    """

    if get_ai_network_policy_for_action(config, policy_key) == "deny":
        return f"AI_NETWORK_CONFIG denied {denied_subject}.", AI_NETWORK_POLICY_DENIED_CODE
    if check_subsystem:
        switch = _SUBSYSTEM_SWITCH_BY_POLICY_KEY.get(policy_key)
        if switch is not None:
            section_name, message, error_code = switch
            section = getattr(config, section_name, None)
            if section is not None and getattr(section, "enabled", True) is False:
                return message, error_code
    return None


AI_NETWORK_CANCEL_DENIED_CODE = "ai_network_cancel_denied"


def ai_network_cancel_denial(config: Any, *, subject: str = "request_cancel_if_processing for fetch_delegation_result") -> tuple[str, str] | None:
    """Deny an AI-initiated ticket stop when ``fetch.allow_request_cancel_if_processing`` is off.

    One capability, one switch: ai_network ``action=cancel`` and the legacy
    fetch_delegation_result ``request_cancel_if_processing`` both stop a
    delegated ticket, so both read this switch (plus the fetch policy key and
    ``fetch.enabled`` through :func:`ai_network_policy_denial`).
    """

    fetch = getattr(config, "fetch", None)
    if fetch is not None and not getattr(fetch, "allow_request_cancel_if_processing", True):
        return f"AI_NETWORK_CONFIG denied {subject}.", AI_NETWORK_CANCEL_DENIED_CODE
    return None


def require_ai_network_approval(
    config: Any,
    context: Mapping[str, Any] | None,
    *,
    policy_key: str,
    skeleton_args: Mapping[str, Any],
    approval_subject: str,
) -> str:
    """Apply the ``ask`` decision last. Returns ``"allow"`` or ``"approved"``.

    Raises ``HITLInterrupt(tool_name=policy_key)`` when approval is required and
    the current dispatch was not pre-approved. The resume path is the existing
    checkpoint owner that records ``approved_tool_names``.
    """

    if get_ai_network_policy_for_action(config, policy_key) != "ask":
        return "allow"
    if is_hitl_preapproved(context, policy_key):
        return "approved"
    raise HITLInterrupt(
        tool_name=policy_key,
        skeleton_args=dict(skeleton_args),
        reason=f"AI_NETWORK_CONFIG requires approval for {approval_subject}.",
        risk_level="high",
    )


def ai_network_target_category_prefixes(config: Any) -> list[str]:
    delegation = getattr(config, "delegation", None)
    return list(getattr(delegation, "allowed_target_category_prefixes", None) or [])


def ai_network_target_category_denial(target_ai: Any, config: Any) -> tuple[str, str] | None:
    """Deny a delegation target outside the configured category prefixes.

    A missing target (``None``) is denied whenever prefixes are configured.
    """

    prefixes = ai_network_target_category_prefixes(config)
    if category_allowed_by_prefixes(getattr(target_ai, "category", "") if target_ai is not None else "", prefixes):
        return None
    return (
        "AI_NETWORK_CONFIG category policy denied delegation to the target AI.",
        AI_NETWORK_TARGET_DENIED_CODE,
    )


def ai_network_async_launch_denial(config: Any) -> tuple[str, str] | None:
    """Admission for surfaces that always launch async notify workers.

    delegate_batch items and queued continue_ticket follow-ups are launched with
    ``execution_mode=async``. A use-site that forbids async or forces another
    mode must be honored when the request is admitted, because the later launch
    (batch item or queue dispatch) cannot re-read that use-site projection.
    """

    delegation = getattr(config, "delegation", None)
    if delegation is None:
        return None
    forced = str(getattr(delegation, "force_execution_mode", None) or "").strip().lower()
    if forced and forced != "async":
        return (
            f"AI_NETWORK_CONFIG forces delegation execution_mode '{forced}', but this route launches async notify workers.",
            AI_NETWORK_EXECUTION_MODE_DENIED_CODE,
        )
    allowed = {str(mode).strip().lower() for mode in (getattr(delegation, "allowed_execution_modes", None) or [])}
    if "async" not in allowed:
        return (
            "AI_NETWORK_CONFIG denied delegation execution_mode 'async'.",
            AI_NETWORK_EXECUTION_MODE_DENIED_CODE,
        )
    return None


def ai_network_attachment_transport_caps(
    config: Any,
    *,
    parsed_chars_default: int,
) -> dict[str, int]:
    """Return the effective delegation attachment caps from AI_NETWORK_CONFIG."""

    delegation = getattr(config, "delegation", None)
    fallbacks = dict(_ATTACHMENT_TRANSPORT_CAP_FALLBACKS)
    fallbacks["max_parsed_attachment_chars"] = int(parsed_chars_default)
    return {
        key: int(getattr(delegation, key, fallbacks[key]) if delegation is not None else fallbacks[key])
        for key in AI_NETWORK_ATTACHMENT_TRANSPORT_CAP_KEYS
    }


def tighten_attachment_transport_caps(
    caps: Mapping[str, int],
    frozen_caps: Any,
) -> dict[str, int]:
    """Combine current caps with admission-time caps; only ever tightens.

    Queue rows freeze the caps of the use-site that admitted them. At launch the
    current (global) caps still apply, so the stricter value of the two wins.
    """

    tightened = {key: int(value) for key, value in caps.items()}
    if not isinstance(frozen_caps, Mapping):
        return tightened
    for key in AI_NETWORK_ATTACHMENT_TRANSPORT_CAP_KEYS:
        frozen_value = frozen_caps.get(key)
        if isinstance(frozen_value, bool) or not isinstance(frozen_value, int) or frozen_value < 1:
            continue
        if key in tightened:
            tightened[key] = min(tightened[key], frozen_value)
        else:
            tightened[key] = frozen_value
    return tightened


def ai_network_attachment_count_denial(
    attachments: Any,
    caps: Mapping[str, int],
) -> tuple[str, str, dict[str, int]] | None:
    """Early count admission with the same code as the attachment owner."""

    if not isinstance(attachments, list):
        return None
    maximum = caps.get("max_attachment_count")
    if not isinstance(maximum, int) or len(attachments) <= maximum:
        return None
    return (
        f"Attachment count exceeds configured limit ({maximum}).",
        AI_NETWORK_ATTACHMENT_COUNT_LIMIT_CODE,
        {"observed_count": len(attachments), "maximum": maximum},
    )


__all__ = [
    "AI_NETWORK_ATTACHMENT_COUNT_LIMIT_CODE",
    "AI_NETWORK_ATTACHMENT_TRANSPORT_CAP_KEYS",
    "AI_NETWORK_EXECUTION_MODE_DENIED_CODE",
    "AI_NETWORK_POLICY_DENIED_CODE",
    "AI_NETWORK_POLICY_KEY_BY_ACTION",
    "AI_NETWORK_TARGET_DENIED_CODE",
    "ai_network_async_launch_denial",
    "ai_network_attachment_count_denial",
    "ai_network_attachment_transport_caps",
    "ai_network_master_switch_denial",
    "ai_network_policy_denial",
    "ai_network_policy_key_for_action",
    "ai_network_target_category_denial",
    "ai_network_target_category_prefixes",
    "require_ai_network_approval",
    "tighten_attachment_transport_caps",
]
