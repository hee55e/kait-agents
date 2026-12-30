"""Skill INPUT_INJECTION runtime helpers for tool execution.

Skill policy/override handling is kept out of the generic event handler so
normal tool-result processing does not become coupled to Skill semantics.
"""

from __future__ import annotations

from typing import Any

from kait_os_main.core.skills.contracts import ProcessorSkillProfile, SUPPORTED_SKILL_EFFORTS

from .tool_execution_runtime import ToolExecutionRuntime

_INPUT_INJECTION_TOOL_RESULT_ACK = (
    "[INPUT_INJECTION queued as next user message; full payload is not duplicated in tool_result]"
)

def _payload_text_length(value: Any) -> int:
    return len(value) if isinstance(value, str) else 0


def _build_input_injection_tool_result_ack(raw_result_original: dict[str, Any]) -> dict[str, Any]:
    """Build the canonical tool-result closure for INPUT_INJECTION.

    The expanded Skill/input payload is delivered as a following user message.
    The tool result only closes the provider tool call and carries compact audit
    metadata so the same large body is not duplicated as both tool_result and
    injected user content.
    """
    metadata = raw_result_original.get("metadata")
    metadata = dict(metadata) if isinstance(metadata, dict) else {}
    skill_invocation = metadata.get("skill_invocation")
    skill_invocation = dict(skill_invocation) if isinstance(skill_invocation, dict) else None

    attachments = raw_result_original.get("attachments")
    attachments_count = len(attachments) if isinstance(attachments, list) else 0
    delivery = {
        "event_type": "input_injection_queued",
        "source_truth": "injected_user_message",
        "full_payload_duplicated_in_tool_result": False,
        "text_chars": _payload_text_length(raw_result_original.get("text")),
        "user_message_chars": _payload_text_length(raw_result_original.get("user_message")),
        "content_chars": _payload_text_length(raw_result_original.get("content")),
        "attachments_count": attachments_count,
    }

    ack_metadata: dict[str, Any] = {
        "input_injection_delivery": delivery,
    }
    if skill_invocation:
        ack_metadata["skill_invocation"] = skill_invocation
    canonical_hint = metadata.get("canonical_turn_transcript_hint")
    if canonical_hint:
        ack_metadata["canonical_turn_transcript_hint"] = canonical_hint

    ack: dict[str, Any] = {
        "success": bool(raw_result_original.get("success", True)),
        "status": raw_result_original.get("status") or "input_injection_queued",
        "execution_mode": raw_result_original.get("execution_mode"),
        "skill_name": raw_result_original.get("skill_name"),
        "content": _INPUT_INJECTION_TOOL_RESULT_ACK,
        "metadata": ack_metadata,
    }
    return {key: value for key, value in ack.items() if value is not None}

def _profile_from_processor_config(config: dict[str, Any]) -> ProcessorSkillProfile:
    try:
        return ProcessorSkillProfile.from_processor_config(config)
    except Exception:
        return ProcessorSkillProfile(enabled=True)


def _skill_input_injection_guard_error(
    runtime: ToolExecutionRuntime,
    raw_result_original: dict[str, Any],
) -> str | None:
    """Prevent same-turn same-skill INPUT_INJECTION loops before appending user input."""
    skill_name = raw_result_original.get("skill_name")
    if not isinstance(skill_name, str) or not skill_name.strip():
        return None

    config = getattr(runtime.processor, "config", None)
    profile = _profile_from_processor_config(config if isinstance(config, dict) else {})
    counter = getattr(runtime.recursion_state, "skill_invocation_counts", None)
    if not isinstance(counter, dict):
        counter = {}
        setattr(runtime.recursion_state, "skill_invocation_counts", counter)

    current_count = int(counter.get(skill_name, 0) or 0) + 1
    counter[skill_name] = current_count
    if current_count > profile.max_same_skill_invocations_per_turn:
        return (
            f"Skill invocation loop blocked: {skill_name} exceeded "
            f"{profile.max_same_skill_invocations_per_turn} invocations in the same turn"
        )
    return None

def _apply_skill_runtime_overrides(
    runtime: ToolExecutionRuntime,
    raw_result_original: dict[str, Any],
) -> None:
    """Apply Skill contextModifier effects as policy-gated hints only."""
    if raw_result_original.get("skill_name") is None:
        return
    processor = runtime.processor
    config = dict(getattr(processor, "config", None) or {})
    profile = _profile_from_processor_config(config)
    skill_metadata = dict(config.get("skill_runtime") or {})

    allowed_tools = raw_result_original.get("allowed_tools")
    if isinstance(allowed_tools, list) and allowed_tools:
        from kait_os_main.tools.allowed_tools import (
            is_tool_name_allowed,
            normalize_allowed_tool_names,
            resolve_processor_hard_bound_tool_names,
        )

        # Skill hints may describe existing grants, never promote legacy mirrors
        # or rewrite canonical bindings (including concrete wildcard matches).
        outer_boundary = resolve_processor_hard_bound_tool_names(processor)
        requested_tools = normalize_allowed_tool_names(allowed_tools)
        permitted_requested_tools = [
            tool_name for tool_name in requested_tools if is_tool_name_allowed(tool_name, outer_boundary)
        ]
        skill_metadata["last_requested_allowed_tools"] = requested_tools
        skill_metadata["last_permitted_allowed_tools"] = permitted_requested_tools
        skill_metadata["allowed_tools_are_hints"] = True

    model = raw_result_original.get("model")
    if isinstance(model, str) and model.strip():
        requested_model = model.strip()
        skill_metadata["last_requested_model"] = requested_model
        if requested_model in profile.allowed_models:
            config["model"] = requested_model
            skill_metadata["last_permitted_model"] = requested_model
        else:
            skill_metadata["last_permitted_model"] = None
            skill_metadata["model_override_denied_reason"] = (
                "not_in_allowed_models" if profile.allowed_models else "no_allowed_models_configured"
            )

    effort = raw_result_original.get("effort")
    if effort not in (None, ""):
        requested_effort = str(effort).strip().lower()
        skill_metadata["last_requested_effort"] = requested_effort
        if requested_effort in profile.allowed_efforts and requested_effort in SUPPORTED_SKILL_EFFORTS:
            config["reasoning_effort"] = requested_effort
            reasoning = dict(config.get("reasoning") or {})
            reasoning["effort"] = requested_effort
            config["reasoning"] = reasoning
            skill_metadata["last_permitted_effort"] = requested_effort
        else:
            skill_metadata["last_permitted_effort"] = None
            skill_metadata["effort_override_denied_reason"] = "not_in_allowed_efforts"

    if skill_metadata:
        config["skill_runtime"] = skill_metadata
    processor.config = config


__all__ = [
    "_INPUT_INJECTION_TOOL_RESULT_ACK",
    "_build_input_injection_tool_result_ack",
    "_skill_input_injection_guard_error",
    "_apply_skill_runtime_overrides",
]
