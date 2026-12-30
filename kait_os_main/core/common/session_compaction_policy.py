from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable

from kait_os_main.core.common.history_compaction import extract_prompt_message_role, project_prompt_messages_for_model

from kait_os_main.core.common.session_compaction_config import resolve_session_compaction_config
from kait_os_main.schemas.message import Message

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class AutoCompactionTriggerDecision:
    prompt_budget: int
    current_prompt_tokens: int | None = None
    trigger_kind: str = "token_threshold"
    current_value: int | str | None = None
    threshold_value: int | str | None = None


def _count_visible_messages(messages: list[Message]) -> int:
    return sum(1 for message in messages if extract_prompt_message_role(message) != "system")


def _count_user_turns(messages: list[Message]) -> int:
    return sum(1 for message in messages if extract_prompt_message_role(message) == "user")


def resolve_auto_compaction_trigger_decision(
    *,
    token_budget_manager: Any,
    processor_config: dict[str, Any] | None,
    model_name: str,
    messages: list[Message],
    ensure_prompt_token_counter: Callable[[str], Any],
    resolve_output_reserve: Callable[[dict[str, Any] | None], int | None],
    prompt_budget: int | None = None,
    messages_already_projected: bool = False,
) -> AutoCompactionTriggerDecision | None:
    compaction_config = resolve_session_compaction_config(processor_config)

    resolved_prompt_budget = prompt_budget
    if not isinstance(resolved_prompt_budget, int) or resolved_prompt_budget <= 0:
        input_limit = token_budget_manager.resolve_input_token_limit(processor_config or {})
        output_reserve = resolve_output_reserve(processor_config) or 0
        resolved_prompt_budget = token_budget_manager.resolve_prompt_budget(
            processor_config or {},
            input_limit=input_limit,
            reserve=output_reserve,
        )
    if not isinstance(resolved_prompt_budget, int) or resolved_prompt_budget <= 0:
        logger.info(
            "[SessionCompactionPolicy] Evaluation skipped: unresolved prompt budget (model=%s)",
            model_name,
        )
        return None

    projected_messages = list(messages) if messages_already_projected else project_prompt_messages_for_model(list(messages))
    boundary_removed_count = max(len(messages) - len(projected_messages), 0)

    visible_message_count = _count_visible_messages(projected_messages)
    user_turn_count = _count_user_turns(projected_messages)
    last_role = extract_prompt_message_role(projected_messages[-1]) if projected_messages else None
    current_prompt_tokens: int | None = None

    def _log_outcome(*, outcome: str, decision: AutoCompactionTriggerDecision | None = None) -> None:
        logger.info(
            "[SessionCompactionPolicy] Evaluated trigger: model=%s budget=%s visible_messages=%s user_turns=%s last_role=%s token_threshold=%s message_threshold=%s turn_threshold=%s on_turn_end=%s prompt_tokens=%s boundary_removed=%s outcome=%s current=%s threshold=%s",
            model_name,
            resolved_prompt_budget,
            visible_message_count,
            user_turn_count,
            last_role,
            compaction_config.token_threshold,
            compaction_config.message_threshold,
            compaction_config.turn_threshold,
            compaction_config.on_turn_end,
            current_prompt_tokens,
            boundary_removed_count,
            outcome,
            getattr(decision, "current_value", None),
            getattr(decision, "threshold_value", None),
        )

    def _ensure_prompt_tokens() -> int:
        nonlocal current_prompt_tokens
        if isinstance(current_prompt_tokens, int):
            return current_prompt_tokens
        footprint = (processor_config or {}).get("_request_token_footprint") or {}
        provider = footprint.get("provider")
        token_counter = (token_budget_manager.ensure_prompt_token_counter(model_name, provider=provider)
                         if provider is not None else ensure_prompt_token_counter(model_name))
        token_cache = token_budget_manager.get_token_cache()
        current_prompt_tokens = (token_cache.count_messages_tokens(projected_messages, token_counter)
                                 + int(footprint.get("tool_definition_tokens", 0)))
        return current_prompt_tokens

    if isinstance(compaction_config.token_threshold, int):
        prompt_tokens = _ensure_prompt_tokens()
        if prompt_tokens >= compaction_config.token_threshold:
            decision = AutoCompactionTriggerDecision(
                prompt_budget=resolved_prompt_budget,
                current_prompt_tokens=prompt_tokens,
                trigger_kind="token_threshold",
                current_value=prompt_tokens,
                threshold_value=compaction_config.token_threshold,
            )
            _log_outcome(outcome="trigger:token_threshold", decision=decision)
            return decision

    if isinstance(compaction_config.message_threshold, int) and visible_message_count >= compaction_config.message_threshold:
        decision = AutoCompactionTriggerDecision(
            prompt_budget=resolved_prompt_budget,
            trigger_kind="message_threshold",
            current_value=visible_message_count,
            threshold_value=compaction_config.message_threshold,
        )
        _log_outcome(outcome="trigger:message_threshold", decision=decision)
        return decision

    if isinstance(compaction_config.turn_threshold, int) and user_turn_count >= compaction_config.turn_threshold:
        decision = AutoCompactionTriggerDecision(
            prompt_budget=resolved_prompt_budget,
            trigger_kind="turn_threshold",
            current_value=user_turn_count,
            threshold_value=compaction_config.turn_threshold,
        )
        _log_outcome(outcome="trigger:turn_threshold", decision=decision)
        return decision

    if compaction_config.on_turn_end and last_role == "user":
        decision = AutoCompactionTriggerDecision(
            prompt_budget=resolved_prompt_budget,
            trigger_kind="on_turn_end",
            current_value="user",
            threshold_value="user",
        )
        _log_outcome(outcome="trigger:on_turn_end", decision=decision)
        return decision

    _log_outcome(outcome="no_trigger")
    return None


def build_auto_compaction_trigger_reason(
    *,
    prefix: str,
    decision: AutoCompactionTriggerDecision,
) -> str:
    normalized_prefix = str(prefix).strip()
    if not normalized_prefix:
        raise ValueError("prefix must not be empty")
    trigger_kind = str(getattr(decision, "trigger_kind", "token_threshold") or "token_threshold")
    if trigger_kind == "token_threshold":
        return f"{normalized_prefix}:token_threshold:{getattr(decision, 'current_value', None)}/{getattr(decision, 'threshold_value', None)}"
    if trigger_kind == "message_threshold":
        return f"{normalized_prefix}:message_threshold:{getattr(decision, 'current_value', None)}/{getattr(decision, 'threshold_value', None)}"
    if trigger_kind == "turn_threshold":
        return f"{normalized_prefix}:turn_threshold:{getattr(decision, 'current_value', None)}/{getattr(decision, 'threshold_value', None)}"
    if trigger_kind == "on_turn_end":
        return f"{normalized_prefix}:on_turn_end:user_message"
    raise ValueError(f"Unsupported compaction trigger kind: {trigger_kind}")


__all__ = [
    "AutoCompactionTriggerDecision",
    "build_auto_compaction_trigger_reason",
    "resolve_auto_compaction_trigger_decision",
]
