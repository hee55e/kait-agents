"""Deterministic lane/source size policy for ContextBuilder assembly."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.token_usage import estimate_content_tokens
from kait_os_main.schemas.context import ContextPart
from kait_os_main.schemas.context_size_policy import (
    CONTEXT_SIZE_POLICY_LANE_ORDER,
    ContextSizeLaneRule,
    ContextSizePolicyConfig,
    ContextSizeSourceRule,
)
from kait_os_main.utils.text_truncation import truncate_text_middle

_CONTEXT_PART_LANES: dict[str, str] = {
    "system_prompt": "system_prompt_parts",
    "generic_text": "system_prompt_parts",
    "chat_history_summary": "history_parts",
    "chat_history_messages": "history_parts",
    "world_session": "history_parts",
    "pre_input_context": "pre_input_context_parts",
    "late_context": "late_context_parts",
    "user_prompt": "user_prompt_parts",
}


@dataclass(frozen=True, slots=True)
class ContextSizePolicyResult:
    parts: list[ContextPart]
    trace: dict[str, Any]


def _extract_raw_policy(processor: Any | None) -> Any:
    config = getattr(processor, "config", None) if processor is not None else None
    if not isinstance(config, dict):
        return None
    raw_policy = config.get("context_size_policy")
    if raw_policy is not None:
        return raw_policy
    token_budget = config.get("token_budget")
    if isinstance(token_budget, dict):
        return token_budget.get("context_size_policy")
    return None


def resolve_context_size_policy(processor: Any | None) -> ContextSizePolicyConfig:
    raw_policy = _extract_raw_policy(processor)
    if raw_policy is None:
        return ContextSizePolicyConfig(enabled=False)
    return ContextSizePolicyConfig.model_validate(raw_policy)


def _source_name(part: ContextPart) -> str:
    metadata = part.metadata if isinstance(part.metadata, dict) else {}
    return str(
        metadata.get("source_filter")
        or metadata.get("source")
        or metadata.get("filter_type")
        or part.type
    ).strip() or "unknown"


def _resolve_source_rule(
    policy: ContextSizePolicyConfig,
    *,
    source: str,
) -> tuple[str, ContextSizeSourceRule | None]:
    exact = policy.sources.get(source)
    if exact is not None:
        return source, exact
    if source.endswith("_filter"):
        alias = source[: -len("_filter")]
        aliased = policy.sources.get(alias)
        if aliased is not None:
            return alias, aliased
    return source, None


def _lane_name(part: ContextPart) -> str:
    return _CONTEXT_PART_LANES.get(str(part.type or ""), "unknown")


def _content_chars(content: Any) -> int | None:
    return len(content) if isinstance(content, str) else None


def _policy_trace_config(policy: ContextSizePolicyConfig) -> dict[str, Any]:
    return {
        "application_order": ["source", "lane"],
        "lanes": {
            name: policy.lanes[name].model_dump(mode="json")
            for name in CONTEXT_SIZE_POLICY_LANE_ORDER
            if name in policy.lanes
        },
        "sources": {
            name: policy.sources[name].model_dump(mode="json")
            for name in sorted(policy.sources)
        },
    }


def _token_cap_to_char_cap(content: str, *, max_tokens: int, estimated_tokens: int) -> int:
    if estimated_tokens <= 0 or len(content) <= 0:
        return 1
    proportional = int(len(content) * max_tokens / estimated_tokens)
    return max(1, min(len(content), proportional))


def _truncate_string_part(
    part: ContextPart,
    *,
    rule: ContextSizeSourceRule,
    original_tokens: int,
    lane: str,
    source: str,
    reason: str,
) -> tuple[ContextPart, dict[str, Any]]:
    content = str(part.content)
    max_tokens = int(rule.max_tokens or 0)
    max_chars = _token_cap_to_char_cap(
        content,
        max_tokens=max_tokens,
        estimated_tokens=max(original_tokens, 1),
    )
    truncated = truncate_text_middle(content, max_chars=max_chars)
    final_tokens = estimate_content_tokens(truncated)
    while max_chars > 1 and final_tokens > max_tokens:
        next_max_chars = max(1, int(max_chars * 0.9))
        if next_max_chars == max_chars:
            next_max_chars = max_chars - 1
        max_chars = next_max_chars
        truncated = truncate_text_middle(content, max_chars=max_chars)
        final_tokens = estimate_content_tokens(truncated)
    if final_tokens > max_tokens:
        raise ValueError(
            "ContextBuilder context_size_policy could not satisfy the source token cap "
            f"deterministically; source={source!r} max_tokens={max_tokens} "
            f"estimated={final_tokens}"
        )

    normalized = part.model_copy(deep=True)
    normalized.content = truncated
    metadata = dict(normalized.metadata or {})
    metadata.update(
        {
            "truncated": truncated != content,
            "truncation_reason": reason,
            "context_size_policy": {
                "version": "v1",
                "lane": lane,
                "source": source,
                "action": "truncate_middle",
                "max_tokens": max_tokens,
                "original_estimated_tokens": original_tokens,
                "final_estimated_tokens": final_tokens,
                "original_chars": len(content),
                "final_chars": len(truncated),
            },
        }
    )
    normalized.metadata = metadata
    return normalized, metadata["context_size_policy"]


def _decision(
    *,
    lane: str,
    source: str,
    part: ContextPart,
    action: str,
    rule_scope: str,
    rule: ContextSizeSourceRule | ContextSizeLaneRule,
    original_tokens: int,
    final_tokens: int,
    original_chars: int | None,
    final_chars: int | None,
    reason: str,
) -> dict[str, Any]:
    return {
        "part_type": part.type,
        "lane": lane,
        "source": source,
        "rule_scope": rule_scope,
        "action": action,
        "overflow": rule.overflow,
        "max_tokens": rule.max_tokens,
        "original_estimated_tokens": original_tokens,
        "final_estimated_tokens": final_tokens,
        "original_chars": original_chars,
        "final_chars": final_chars,
        "reason": reason,
    }


def apply_context_size_policy(
    context_parts: list[ContextPart],
    *,
    processor: Any | None,
) -> ContextSizePolicyResult:
    """Apply the configured policy without mutating filter-owned ContextParts."""

    policy = resolve_context_size_policy(processor)
    original_total = sum(estimate_content_tokens(part.content) for part in context_parts)
    trace_config = _policy_trace_config(policy)
    if not policy.enabled:
        return ContextSizePolicyResult(
            parts=[part.model_copy(deep=True) for part in context_parts],
            trace={
                "version": "v1",
                "owner": "ContextBuilder",
                "enabled": False,
                **trace_config,
                "original_estimated_tokens": original_total,
                "final_estimated_tokens": original_total,
                "decisions": [],
            },
        )

    # Token counting can be materially more expensive than policy decisions.
    # Carry one estimate per ContextPart through source and lane evaluation instead
    # of re-tokenizing the same structured payload three or four times.
    working: list[tuple[ContextPart, str, str, int]] = [
        (
            part.model_copy(deep=True),
            _lane_name(part),
            _source_name(part),
            estimate_content_tokens(part.content),
        )
        for part in context_parts
    ]
    decisions: list[dict[str, Any]] = []

    # Source rules are more specific and run first in original filter-result order.
    source_applied: list[tuple[ContextPart, str, str, int]] = []
    for part, lane, source, original_tokens in working:
        rule_key, rule = _resolve_source_rule(policy, source=source)
        original_chars = _content_chars(part.content)
        if rule is None or rule.max_tokens is None or original_tokens <= rule.max_tokens:
            source_applied.append((part, lane, source, original_tokens))
            continue
        reason = f"source:{rule_key}:max_tokens"
        if lane == "user_prompt_parts":
            raise ValueError(
                "ContextBuilder context_size_policy cannot modify current user input; "
                f"source rule {rule_key!r} exceeded max_tokens={rule.max_tokens}"
            )
        if rule.overflow == "error":
            raise ValueError(
                f"ContextBuilder context_size_policy source {rule_key!r} exceeds "
                f"max_tokens={rule.max_tokens}: estimated={original_tokens}"
            )
        if rule.overflow == "drop":
            decisions.append(
                _decision(
                    lane=lane,
                    source=source,
                    part=part,
                    action="drop",
                    rule_scope="source",
                    rule=rule,
                    original_tokens=original_tokens,
                    final_tokens=0,
                    original_chars=original_chars,
                    final_chars=0,
                    reason=reason,
                )
            )
            continue
        if not isinstance(part.content, str):
            raise ValueError(
                "ContextBuilder context_size_policy truncate_middle supports only string "
                f"content; source={source!r} type={part.type!r}"
            )
        truncated_part, metadata = _truncate_string_part(
            part,
            rule=rule,
            original_tokens=original_tokens,
            lane=lane,
            source=source,
            reason=reason,
        )
        decisions.append(
            _decision(
                lane=lane,
                source=source,
                part=part,
                action="truncate_middle",
                rule_scope="source",
                rule=rule,
                original_tokens=original_tokens,
                final_tokens=int(metadata["final_estimated_tokens"]),
                original_chars=original_chars,
                final_chars=int(metadata["final_chars"]),
                reason=reason,
            )
        )
        source_applied.append(
            (
                truncated_part,
                lane,
                source,
                int(metadata["final_estimated_tokens"]),
            )
        )

    for lane in CONTEXT_SIZE_POLICY_LANE_ORDER:
        rule = policy.lanes.get(lane)
        if rule is None or rule.max_tokens is None:
            continue
        lane_indices = [
            index
            for index, (_part, part_lane, _source, _tokens) in enumerate(source_applied)
            if part_lane == lane
        ]
        lane_tokens = sum(source_applied[index][3] for index in lane_indices)
        if lane_tokens <= rule.max_tokens:
            continue
        reason = f"lane:{lane}:max_tokens"
        if rule.overflow == "error":
            raise ValueError(
                f"ContextBuilder context_size_policy lane {lane!r} exceeds "
                f"max_tokens={rule.max_tokens}: estimated={lane_tokens}"
            )
        dropped_indices: set[int] = set()
        for index in lane_indices:
            if lane_tokens <= rule.max_tokens:
                break
            part, _part_lane, source, original_tokens = source_applied[index]
            dropped_indices.add(index)
            lane_tokens -= original_tokens
            decisions.append(
                _decision(
                    lane=lane,
                    source=source,
                    part=part,
                    action="drop_oldest",
                    rule_scope="lane",
                    rule=rule,
                    original_tokens=original_tokens,
                    final_tokens=0,
                    original_chars=_content_chars(part.content),
                    final_chars=0,
                    reason=reason,
                )
            )
        source_applied = [
            entry for index, entry in enumerate(source_applied) if index not in dropped_indices
        ]

    final_parts = [part for part, _lane, _source, _tokens in source_applied]
    final_total = sum(tokens for _part, _lane, _source, tokens in source_applied)
    return ContextSizePolicyResult(
        parts=final_parts,
        trace={
            "version": "v1",
            "owner": "ContextBuilder",
            "enabled": True,
            **trace_config,
            "original_estimated_tokens": original_total,
            "final_estimated_tokens": final_total,
            "decisions": decisions,
        },
    )


__all__ = [
    "ContextSizePolicyResult",
    "apply_context_size_policy",
    "resolve_context_size_policy",
]
