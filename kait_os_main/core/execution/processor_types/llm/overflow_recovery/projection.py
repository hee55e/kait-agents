"""Shared detached overflow projection and prompt-cap convergence.

These algorithms do not choose a recovery mode or own canonical history, summary
adoption, retry loops, DB phases or streaming. Summary-source bridges retain row
membership; provider-only bridges may use the existing trim owner as a last leg.
Read that owner only at the original force-trim stage after projected awaits.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Protocol

from kait_os_main.core.common.token_usage import build_prompt_snapshot
from kait_os_main.core.common.session_compaction_summary_prompt import has_compaction_summary_boundary
from kait_os_main.core.execution.processor_types.llm import compaction_runtime_adoption as runtime_adoption
from kait_os_main.core.execution.processor_types.llm import provider_prompt_projection as prompt_projection
from kait_os_main.schemas.message import Message

logger = logging.getLogger(f"{__package__.rsplit('.', 1)[0]}.execution_pipeline")
_BRIDGE_ATTEMPT_LIMIT = 4


class PromptTrimOwner(Protocol):
    def force_trim_to_prompt_budget(
        self, messages: list[Message], model_name: str, processor_name: str,
        prompt_budget: int, *, processor_config: dict[str, object] | None = None,
        reason: str | None = None, messages_already_projected: bool = False,
    ) -> bool: ...


def _resolve_snapshot_prompt_tokens(
    *,
    messages: list[Message],
    model_name: str,
    iteration: int,
    prompt_budget: int,
    request_footprint: dict[str, object] | None = None,
) -> int | None:
    snapshot = build_prompt_snapshot(
        messages=messages,
        model_name=model_name,
        iteration=iteration,
        prompt_budget=prompt_budget,
        request_footprint=request_footprint,
    )
    total_tokens = snapshot.get("total_tokens")
    if not isinstance(total_tokens, int):
        return None
    return int(total_tokens)


def _resolve_effective_post_compaction_budget(
    *,
    messages: list[Message],
    model_name: str,
    iteration: int,
    hard_prompt_budget: int | None,
    requested_prompt_budget: int | None,
    request_footprint: dict[str, object] | None = None,
) -> tuple[int | None, int | None]:
    effective_budget = (
        requested_prompt_budget
        if isinstance(requested_prompt_budget, int) and requested_prompt_budget > 0
        else hard_prompt_budget
    )
    snapshot_budget = (
        hard_prompt_budget
        if isinstance(hard_prompt_budget, int) and hard_prompt_budget > 0
        else effective_budget
    )
    if not isinstance(snapshot_budget, int) or snapshot_budget <= 0:
        return effective_budget, None

    post_compaction_prompt_tokens = _resolve_snapshot_prompt_tokens(
        messages=messages,
        model_name=model_name,
        iteration=iteration,
        prompt_budget=snapshot_budget,
        request_footprint=request_footprint,
    )
    if not isinstance(post_compaction_prompt_tokens, int) or post_compaction_prompt_tokens < 0:
        return None, None

    if (
        isinstance(hard_prompt_budget, int)
        and hard_prompt_budget > 0
        and post_compaction_prompt_tokens > hard_prompt_budget
    ):
        return None, post_compaction_prompt_tokens

    if (
        isinstance(effective_budget, int)
        and effective_budget > 0
        and post_compaction_prompt_tokens > effective_budget
    ):
        effective_budget = post_compaction_prompt_tokens

    return effective_budget, post_compaction_prompt_tokens


async def _resolve_converged_tool_result_budget_projection(
    *,
    messages: list[Message],
    model_name: str,
    iteration: int,
    hard_prompt_budget: int | None,
    requested_prompt_budget: int | None,
    request_footprint: dict[str, object] | None = None,
) -> tuple[int | None, int | None, int | None]:
    """Find a provider-only tool-result cap that actually fits the hard budget."""

    if not isinstance(hard_prompt_budget, int) or hard_prompt_budget <= 0:
        return None, None, None

    max_tool_result_chars = 0
    for message in messages:
        if str(getattr(message, "role", "") or "").strip().lower() != "tool":
            continue
        try:
            from kait_os_main.core.common.content import extract_text

            text = extract_text(getattr(message, "content", None))
        except Exception:
            text = None
        if isinstance(text, str):
            max_tool_result_chars = max(max_tool_result_chars, len(text))

    if max_tool_result_chars <= 0:
        return None, None, None

    def _measure(max_chars: int) -> tuple[int | None, int | None]:
        candidate_messages = prompt_projection._clone_messages_for_provider_call(messages)
        prompt_projection._apply_tool_result_budget(
            messages=candidate_messages,
            processor_config={"tool_result_budget_chars": max_chars},
        )
        return _resolve_effective_post_compaction_budget(
            messages=candidate_messages,
            model_name=model_name,
            iteration=iteration,
            hard_prompt_budget=hard_prompt_budget,
            requested_prompt_budget=requested_prompt_budget,
            request_footprint=request_footprint,
        )

    minimum_effective_budget, minimum_tokens = await asyncio.to_thread(_measure, 1)
    if not isinstance(minimum_effective_budget, int) or minimum_effective_budget <= 0:
        return None, None, minimum_tokens

    best_max_chars = 1
    best_effective_budget = minimum_effective_budget
    best_tokens = minimum_tokens
    low = 2
    high = max_tool_result_chars
    while low <= high:
        midpoint = (low + high) // 2
        effective_budget, prompt_tokens = await asyncio.to_thread(_measure, midpoint)
        if isinstance(effective_budget, int) and effective_budget > 0:
            best_max_chars = midpoint
            best_effective_budget = effective_budget
            best_tokens = prompt_tokens
            low = midpoint + 1
        else:
            high = midpoint - 1

    return best_max_chars, best_effective_budget, best_tokens


async def _build_pre_call_overflow_projection_bridge(
    *,
    read_trim_owner: Callable[[], PromptTrimOwner],
    messages: list[Message],
    processor_config: dict[str, object],
    model_name: str,
    processor_name: str,
    iteration: int,
    prompt_budget: int,
    recovery_state: dict[str, object] | None,
    reason: str,
    minimum_tool_result_budget_chars: int | None = None,
    require_compaction_source: bool = False,
) -> tuple[list[Message] | None, dict[str, object] | None]:
    """Build a bounded, non-owning projection for overflow recovery.

    Provider execution may drop detached history after tool receipts and message
    text have been bounded. A summary bridge keeps the full source membership and
    only budgets cloned content so its resulting boundary can be rejoined by index.
    """

    if not isinstance(prompt_budget, int) or prompt_budget <= 0:
        return None, None
    state = recovery_state if isinstance(recovery_state, dict) else None
    attempts = int(state.get("bridge_attempts", 0) or 0) if state is not None else 0
    if attempts >= _BRIDGE_ATTEMPT_LIMIT:
        if state is not None:
            state["bridge_cycles"] = int(state.get("bridge_cycles", 0) or 0) + 1
            state["bridge_attempts"] = 0
        attempts = 0

    raw_source = runtime_adoption._clone_compaction_messages(messages)
    source_projection = await prompt_projection._build_provider_call_messages(
        messages=raw_source,
        processor_config=processor_config,
        trace_context={
            "iteration": iteration,
            "pre_call_overflow_bridge": "source",
        },
    )
    try:
        source_tokens = _resolve_snapshot_prompt_tokens(
            messages=source_projection,
            model_name=model_name,
            iteration=iteration,
            prompt_budget=prompt_budget,
            request_footprint=processor_config.get("_request_token_footprint"),
        )
    except Exception as exc:
        logger.warning(
            "[LLMExecutionPipelineService] Overflow projection bridge token measurement failed; continuing with structural bridge policy: error=%s",
            type(exc).__name__,
        )
        source_tokens = None
    resolved_tool_budget = minimum_tool_result_budget_chars
    if not isinstance(resolved_tool_budget, int) or resolved_tool_budget <= 0:
        (
            resolved_tool_budget,
            _effective_budget,
            _resolved_tokens,
        ) = await _resolve_converged_tool_result_budget_projection(
            messages=source_projection,
            model_name=model_name,
            iteration=iteration,
            hard_prompt_budget=prompt_budget,
            requested_prompt_budget=prompt_budget,
            request_footprint=processor_config.get("_request_token_footprint"),
        )

    async def _measure_raw(candidate: list[Message], *, kind: str) -> tuple[list[Message], int | None]:
        provider_candidate = await prompt_projection._build_provider_call_messages(
            messages=candidate,
            processor_config=processor_config,
            trace_context={
                "iteration": iteration,
                "pre_call_overflow_bridge": kind,
                "tool_result_budget_chars": resolved_tool_budget,
            },
        )
        try:
            tokens = _resolve_snapshot_prompt_tokens(
                messages=provider_candidate,
                model_name=model_name,
                iteration=iteration,
                prompt_budget=prompt_budget,
                request_footprint=processor_config.get("_request_token_footprint"),
            )
        except Exception as exc:
            logger.warning(
                "[LLMExecutionPipelineService] Overflow projection bridge candidate measurement failed: kind=%s error=%s",
                kind,
                type(exc).__name__,
            )
            tokens = None
        return provider_candidate, tokens

    bridge_kind = (
        "summary_tool_result_budget"
        if require_compaction_source
        else "tool_result_budget"
    )
    raw_candidate = runtime_adoption._clone_compaction_messages(raw_source)
    if isinstance(resolved_tool_budget, int) and resolved_tool_budget > 0:
        prompt_projection._apply_tool_result_budget(
            messages=raw_candidate,
            processor_config={"tool_result_budget_chars": resolved_tool_budget},
        )
    provider_candidate, bridged_tokens = await _measure_raw(raw_candidate, kind=bridge_kind)

    if not isinstance(bridged_tokens, int) or bridged_tokens > prompt_budget:
        max_content_chars = 0
        protected_indexes: set[int] = set()
        if raw_candidate and str(getattr(raw_candidate[0], "role", "") or "").strip().lower() == "system":
            protected_indexes.add(0)
        for index in range(len(raw_candidate) - 1, -1, -1):
            role = str(getattr(raw_candidate[index], "role", "") or "").strip().lower()
            if role == "user":
                protected_indexes.add(index)
                break
        for index, message in enumerate(raw_candidate):
            if has_compaction_summary_boundary(
                metadata=getattr(message, "metadata", None),
                content=getattr(message, "content", None),
            ):
                protected_indexes.add(index)
        try:
            from kait_os_main.core.common.content import extract_text

            for index, message in enumerate(raw_candidate):
                if index in protected_indexes:
                    continue
                max_content_chars = max(
                    max_content_chars,
                    len(str(extract_text(getattr(message, "content", None)) or "")),
                )
        except Exception:
            max_content_chars = 0
        cap = max_content_chars
        while cap > 0:
            bridge_kind = "content_budget"
            content_candidate = runtime_adoption._clone_compaction_messages(raw_candidate)
            for index, message in enumerate(content_candidate):
                if index in protected_indexes:
                    continue
                message.content = prompt_projection._budget_tool_result_content(
                    getattr(message, "content", None),
                    max_chars=cap,
                )
            measured_projection, measured_tokens = await _measure_raw(
                content_candidate,
                kind=bridge_kind,
            )
            if isinstance(measured_tokens, int) and measured_tokens <= prompt_budget:
                raw_candidate = content_candidate
                provider_candidate = measured_projection
                bridged_tokens = measured_tokens
                break
            if cap == 1:
                break
            cap = max(cap // 2, 1)

    bridged_messages: list[Message] | None = None
    if isinstance(bridged_tokens, int) and bridged_tokens <= prompt_budget:
        bridged_messages = raw_candidate if require_compaction_source else provider_candidate
    elif require_compaction_source:
        # Summary capacity recovery must keep row membership/order so a validated
        # synthetic boundary can rejoin canonical history by index. Content and
        # tool-result bodies may be bounded only on this detached clone.
        bridge_kind = "summary_minimum_content_budget"
        minimum_candidate = runtime_adoption._clone_compaction_messages(raw_candidate)
        protected_indexes: set[int] = set()
        if (
            minimum_candidate
            and str(getattr(minimum_candidate[0], "role", "") or "").strip().lower()
            == "system"
        ):
            protected_indexes.add(0)
        for index in range(len(minimum_candidate) - 1, -1, -1):
            if str(getattr(minimum_candidate[index], "role", "") or "").strip().lower() == "user":
                protected_indexes.add(index)
                break
        for index, message in enumerate(minimum_candidate):
            if has_compaction_summary_boundary(
                metadata=getattr(message, "metadata", None),
                content=getattr(message, "content", None),
            ):
                protected_indexes.add(index)
        for index, message in enumerate(minimum_candidate):
            if index in protected_indexes:
                continue
            message.content = prompt_projection._budget_tool_result_content(
                getattr(message, "content", None),
                max_chars=1,
            )
        minimum_projection, minimum_tokens = await _measure_raw(
            minimum_candidate,
            kind=bridge_kind,
        )
        raw_candidate = minimum_candidate
        provider_candidate = minimum_projection
        bridged_tokens = minimum_tokens
        bridged_messages = raw_candidate
    else:
        bridge_kind = "force_trim"
        provider_candidate = prompt_projection._clone_messages_for_provider_call(provider_candidate)
        read_trim_owner().force_trim_to_prompt_budget(
            messages=provider_candidate,
            model_name=model_name,
            processor_name=processor_name,
            prompt_budget=prompt_budget,
            processor_config=processor_config,
            reason=reason,
            messages_already_projected=True,
        )
        try:
            bridged_tokens = _resolve_snapshot_prompt_tokens(
                messages=provider_candidate,
                model_name=model_name,
                iteration=iteration,
                prompt_budget=prompt_budget,
                request_footprint=processor_config.get("_request_token_footprint"),
            )
        except Exception as exc:
            logger.warning(
                "[LLMExecutionPipelineService] Force-trim overflow bridge measurement failed; admitting the detached provider projection: error=%s",
                type(exc).__name__,
            )
            bridged_tokens = None
        # The provider owns the final context-window verdict. Once the detached
        # projection has been force-trimmed, an imprecise local counter must not
        # terminate the execution before that provider call can continue.
        bridged_messages = provider_candidate

    bridge_diagnostic = {
        "kind": bridge_kind,
        "source_tokens": source_tokens,
        "projected_tokens": bridged_tokens,
        "prompt_budget": prompt_budget,
        "tool_result_budget_chars": resolved_tool_budget,
        "source_message_count": len(messages),
        "projected_message_count": len(bridged_messages or []),
        "require_compaction_source": bool(require_compaction_source),
    }
    if state is not None:
        state["bridge_attempts"] = attempts + 1
        state["last_failure"] = None if bridged_messages is not None else "bridge_projection_over_budget"
        state["last_bridge"] = bridge_diagnostic
    return bridged_messages, bridge_diagnostic
