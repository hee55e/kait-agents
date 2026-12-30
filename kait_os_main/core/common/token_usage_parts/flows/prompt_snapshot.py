from __future__ import annotations

from typing import Any

from kait_os_main.core.common.token_usage_parts.core.media_parts import count_media_parts


def build_prompt_snapshot(
    *,
    messages: list[Any],
    model_name: str,
    provider: str | None = None,
    tools_payload: Any = None,
    request_footprint: dict[str, Any] | None = None,
    iteration: int | None = None,
    input_limit: int | None = None,
    output_reserve: int | None = None,
    prompt_budget: int | None = None,
) -> dict[str, Any]:
    """LLM 호출 직전 프롬프트 토큰 상태 스냅샷."""
    from kait_os_main.core.llm_direct.utils.runtime.token_counter import TokenCounter as PromptTokenCounter

    if request_footprint is not None:
        provider = request_footprint.get("provider", provider)
    counter = PromptTokenCounter(model=model_name, provider=provider)

    by_role: dict[str, int] = {}
    multimodal = {"image_parts": 0, "video_parts": 0, "audio_parts": 0}
    total_tokens = 0
    visible_tokens = 0
    opaque_items = 0
    opaque_estimate = 0

    for message in messages or []:
        role = str(message.get("role", "unknown") if isinstance(message, dict) else getattr(message, "role", "unknown"))
        accounting = counter.message_token_accounting(message)
        msg_tokens = accounting["total_tokens"]
        visible_tokens += accounting["estimated_visible_tokens"]
        opaque_items += accounting["opaque_replay_items"]
        opaque_estimate += accounting["opaque_replay_estimated_tokens"]
        by_role[role] = by_role.get(role, 0) + int(msg_tokens)
        total_tokens += int(msg_tokens)

        content = message.get("content") if isinstance(message, dict) else getattr(message, "content", None)
        counts = count_media_parts(content)
        for key, value in counts.items():
            multimodal[key] += value

    message_tokens = total_tokens
    tool_definition_tokens = (int(request_footprint["tool_definition_tokens"])
                              if request_footprint is not None
                              else counter.count_tool_definition_tokens(tools_payload))
    total_tokens += tool_definition_tokens
    visible_tokens += tool_definition_tokens
    snapshot: dict[str, Any] = {
        "model": model_name,
        "messages": len(messages or []),
        "total_tokens": int(total_tokens),
        "message_tokens": int(message_tokens),
        "tool_definition_tokens": tool_definition_tokens,
        "by_role": by_role,
        "multimodal": multimodal,
        "accounting": {
            "status": "estimated_with_unknown_opaque_replay" if opaque_items else "estimated",
            "count_policy": counter.COUNT_POLICY_VERSION,
            "tokenizer": getattr(counter.encoding, "name", None),
            "provider_measured": False,
            "provider": provider,
            "total_basis": "messages_plus_tool_definitions",
            "tools_projection_known": request_footprint.get("tools_projection_known", False) if request_footprint is not None else tools_payload is not None,
            "tool_payload_sha256": request_footprint.get("tool_payload_sha256") if request_footprint is not None else None,
            "tool_definition_tokens": tool_definition_tokens,
            "estimated_visible_tokens": visible_tokens,
            "opaque_replay_items": opaque_items,
            "opaque_replay_tokens": None if opaque_items else 0,
            "opaque_replay_estimated_tokens": opaque_estimate,
            "opaque_estimator": "codex_decoded_length_minus_650_bytes_div_4_nonempty_floor" if opaque_items else None,
            "opaque_estimator_revision": counter.OPAQUE_ESTIMATOR_REVISION if opaque_items else None,
            "estimate_is_upper_bound": False,
        },
    }
    if iteration is not None:
        snapshot["iteration"] = iteration

    limits: dict[str, int] = {}
    if isinstance(input_limit, int) and input_limit > 0:
        limits["input_limit"] = int(input_limit)
    if isinstance(output_reserve, int) and output_reserve >= 0:
        limits["output_reserve"] = int(output_reserve)
    if isinstance(prompt_budget, int) and prompt_budget > 0:
        limits["prompt_budget"] = int(prompt_budget)
        limits["remaining_prompt_tokens"] = max(prompt_budget - total_tokens, 0)
    if limits:
        snapshot["limits"] = limits

    return snapshot


__all__ = ["build_prompt_snapshot"]
