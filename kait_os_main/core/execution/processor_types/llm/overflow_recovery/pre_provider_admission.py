"""Final admission of a projected prompt before a provider attempt.

Projection, hybrid adoption and live DB/budget capabilities retain their owners.
This phase owns measurement/overflow routing and returns an explicit disposition;
it does not own initial compaction tasks, provider attempts or the snapshot closure.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Literal, cast

from kait_os_main.core.common.session_compaction_config import (
    OVERFLOW_RECOVERY_MODE_COMPACTION, OVERFLOW_RECOVERY_MODE_HYBRID, OVERFLOW_RECOVERY_MODE_TRIM,
)
from kait_os_main.core.common.session_compaction_summary_prompt import has_compaction_summary_boundary
from kait_os_main.core.common.token_usage import build_prompt_snapshot
from kait_os_main.core.execution.processor_types.llm import compaction_presentation
from kait_os_main.core.execution.processor_types.llm import compaction_runtime_adoption as runtime_adoption
from kait_os_main.core.execution.processor_types.llm import provider_prompt_projection as prompt_projection
from kait_os_main.schemas.message import Message
from . import hybrid as hybrid_recovery
from . import projection as overflow_projection
from .contracts import CompactionTerminalMaterializer, OverflowHistory, OverflowSnapshotBuilder
from .hybrid import HybridOverflowRecoveryAdapter
from .runtime import OverflowRuntime

logger = logging.getLogger("kait_os_main.core.execution.processor_types.llm.execution_pipeline")
budget_logger = logging.getLogger("kait_os_main.core.execution.processor_types.llm.budget")


@dataclass(frozen=True)
class PreProviderAdmissionRequest:
    llm: object
    processor_config: dict[str, object]
    model_name: str
    recovery_mode: str
    recovery_mode_label: str
    iteration: int
    input_limit: int | None
    processor_name: str
    session_id_str: str | None
    execution_id: object
    turn_id: object
    streaming_enabled: bool
    compaction_restart_marker: dict[str, object] | None


@dataclass
class PreProviderAdmissionState:
    call_messages: list[Message]
    prompt_budget: int | None
    prompt_snapshot: dict[str, object] = field(default_factory=dict)
    # Preserve the raw snapshot measurement; routing validates it at use.
    snapshot_total_tokens: object = None
    disposition: Literal["pending", "admit", "stop"] = "pending"


def _build_compaction_restart_overflow_breakdown(
    *,
    messages: list[Message],
    model_name: str,
    iteration: int,
    prompt_budget: int,
    total_tokens: int,
    marker: dict[str, object],
    request_footprint: dict[str, object] | None = None,
) -> dict[str, object]:
    bucket_names = ("system_prompt", "summary", "post_boundary_tail", "tool_result")
    bucket_totals = {name: 0 for name in bucket_names}
    bucket_counts = {name: 0 for name in bucket_names}
    tool_result_items: list[dict[str, object]] = []

    for index, message in enumerate(messages):
        role = str(getattr(message, "role", "") or "").strip().lower()
        if role == "system":
            bucket = "system_prompt"
        elif has_compaction_summary_boundary(
            metadata=getattr(message, "metadata", None),
            content=getattr(message, "content", None),
        ):
            bucket = "summary"
        elif role == "tool" or getattr(message, "tool_call_id", None):
            bucket = "tool_result"
        else:
            bucket = "post_boundary_tail"

        message_snapshot = build_prompt_snapshot(
            messages=[message],
            model_name=model_name,
            **({"provider": request_footprint["provider"]} if request_footprint and request_footprint.get("provider") else {}),
            iteration=iteration,
            prompt_budget=prompt_budget,
        )
        message_tokens = message_snapshot.get("total_tokens")
        resolved_message_tokens = int(message_tokens) if isinstance(message_tokens, int) else 0
        bucket_totals[bucket] += resolved_message_tokens
        bucket_counts[bucket] += 1
        if bucket == "tool_result":
            tool_result_items.append(
                {
                    "index": index,
                    "name": str(getattr(message, "name", "") or "").strip() or None,
                    "role": role or "unknown",
                    "tool_call_id": str(getattr(message, "tool_call_id", "") or "").strip() or None,
                    "tokens": resolved_message_tokens,
                }
            )

    tool_definition_tokens = int((request_footprint or {}).get("tool_definition_tokens", 0))
    classified_tokens = sum(bucket_totals.values()) + tool_definition_tokens
    breakdown: dict[str, object] = {
        "boundary": {
            "snapshot_id": str(marker.get("snapshot_id") or "").strip(),
            "boundary_index": marker.get("boundary_index"),
        },
        "model": model_name,
        "prompt_budget": int(prompt_budget),
        "total_tokens": int(total_tokens),
        "classified_tokens": int(classified_tokens),
        "tool_definition_tokens": tool_definition_tokens,
        "classification_delta_tokens": int(total_tokens) - int(classified_tokens),
    }
    for bucket in bucket_names:
        breakdown[bucket] = {
            "message_count": bucket_counts[bucket],
            "tokens": bucket_totals[bucket],
        }
    cast(dict[str, object], breakdown["tool_result"])["items"] = tool_result_items
    return breakdown


async def run_pre_provider_admission(
    *, request: PreProviderAdmissionRequest, state: PreProviderAdmissionState,
    history: OverflowHistory, runtime: OverflowRuntime,
    build_snapshot: OverflowSnapshotBuilder,
    streaming_handler: object, turn_stage_emitter: object,
    materialize_terminal: CompactionTerminalMaterializer,
) -> AsyncGenerator[object, None]:
    llm = request.llm
    processor_config = request.processor_config
    model_name = request.model_name
    recovery_mode = request.recovery_mode
    recovery_mode_label = request.recovery_mode_label
    iteration = request.iteration
    input_limit = request.input_limit
    processor_name = request.processor_name
    session_id_str = request.session_id_str
    runtime_execution_id = request.execution_id
    runtime_turn_id = request.turn_id
    streaming_enabled = request.streaming_enabled
    compaction_restart_marker = request.compaction_restart_marker
    messages = history.canonical
    current_turn_messages = history.current_turn
    prompt_projection_state = history.cache
    pre_call_overflow_recovery_state = history.recovery_state
    call_messages = state.call_messages
    prompt_budget = state.prompt_budget
    # The original pipeline initialized this to None and never rebound it.
    compaction_service: object = None
    restarted_compaction_boundary = (
        recovery_mode == OVERFLOW_RECOVERY_MODE_COMPACTION
        and compaction_presentation._compaction_restart_marker_matches_signature(
            compaction_restart_marker,
            compaction_presentation._build_compaction_boundary_signature(messages),
        )
    )

    logger.info(
        "[LLMExecutionPipelineService] Overflow recovery mode resolved once: mode=%s",
        recovery_mode_label,
    )

    prompt_snapshot = await build_snapshot(prompt_budget, input_limit, snapshot_messages=call_messages)
    snapshot_total_tokens = prompt_snapshot.get("total_tokens")
    snapshot_limits = prompt_snapshot.get("limits") if isinstance(prompt_snapshot.get("limits"), dict) else {}
    snapshot_prompt_budget = (
        snapshot_limits.get("prompt_budget")
        if isinstance(snapshot_limits.get("prompt_budget"), int) and snapshot_limits.get("prompt_budget", 0) > 0
        else (prompt_budget if isinstance(prompt_budget, int) and prompt_budget > 0 else None)
    )
    if (
        not isinstance(snapshot_prompt_budget, int)
        and isinstance(snapshot_limits.get("input_limit"), int)
        and snapshot_limits.get("input_limit", 0) > 0
    ):
        snapshot_prompt_budget = int(cast(int, snapshot_limits.get("input_limit")))

    if recovery_mode == OVERFLOW_RECOVERY_MODE_TRIM and prompt_projection._trim_projection_cache_enabled(processor_config):
        prompt_projection._remember_provider_prompt_projection_state(
            projection_state=prompt_projection_state,
            source_messages=messages,
            call_messages=call_messages,
            processor_config=processor_config,
            model_name=model_name,
            prompt_budget=snapshot_prompt_budget,
            total_tokens=snapshot_total_tokens if isinstance(snapshot_total_tokens, int) else None,
        )

    if isinstance(snapshot_total_tokens, int) and snapshot_total_tokens >= 0 and isinstance(snapshot_prompt_budget, int):
        usage_percent = (snapshot_total_tokens / snapshot_prompt_budget * 100) if snapshot_prompt_budget > 0 else 0.0
        if snapshot_total_tokens <= snapshot_prompt_budget:
            budget_logger.info(
                "📊 [TOKEN] %s: %s/%s tokens (%.1f%%) ✅ Within budget [source=snapshot]",
                processor_name,
                snapshot_total_tokens,
                snapshot_prompt_budget,
                usage_percent,
            )
        else:
            budget_logger.warning(
                "⚠️ [TOKEN] %s: %s/%s tokens (%.1f%%) ❌ EXCEEDS budget [source=snapshot]",
                processor_name,
                snapshot_total_tokens,
                snapshot_prompt_budget,
                usage_percent,
            )
    else:
        budget_logger.info(
            "📊 [TOKEN] %s: budget unresolved [tokens=%s, source=snapshot]",
            processor_name,
            snapshot_total_tokens if isinstance(snapshot_total_tokens, int) else "unknown",
        )

    pre_call_overflow_recovered = False
    if (
        isinstance(snapshot_total_tokens, int)
        and isinstance(snapshot_prompt_budget, int)
        and snapshot_total_tokens > snapshot_prompt_budget
    ):
        if restarted_compaction_boundary and compaction_restart_marker is not None:
            breakdown = await asyncio.to_thread(
                _build_compaction_restart_overflow_breakdown,
                messages=call_messages,
                model_name=model_name,
                iteration=iteration,
                prompt_budget=snapshot_prompt_budget,
                total_tokens=snapshot_total_tokens,
                marker=compaction_restart_marker,
                request_footprint=processor_config.get("_request_token_footprint"),
            )

            pre_call_overflow_recovery_state["last_breakdown"] = breakdown
            bridged_messages, bridge_diagnostic = (
                await overflow_projection._build_pre_call_overflow_projection_bridge(
                    read_trim_owner=runtime.read_budget_manager,
                    messages=messages,
                    processor_config=processor_config,
                    model_name=model_name,
                    processor_name=processor_name,
                    iteration=iteration,
                    prompt_budget=snapshot_prompt_budget,
                    recovery_state=pre_call_overflow_recovery_state,
                    reason="restarted_compaction_boundary_over_budget",
                    minimum_tool_result_budget_chars=(
                        compaction_restart_marker.get("tool_result_budget_chars")
                        if isinstance(compaction_restart_marker, dict)
                        else None
                    ),
                )
            )
            if bridged_messages is not None:
                call_messages = bridged_messages
                prompt_snapshot = await build_snapshot(
                    snapshot_prompt_budget,
                    input_limit,
                    snapshot_messages=call_messages,
                )
                snapshot_total_tokens = prompt_snapshot.get("total_tokens")
                pre_call_overflow_recovered = True
            if not pre_call_overflow_recovered:
                pre_call_overflow_recovery_state["last_failure"] = (
                    "restarted_boundary_projection_over_budget"
                )
                pre_call_overflow_recovery_state["last_breakdown"] = breakdown
                pre_call_overflow_recovery_state["last_bridge"] = bridge_diagnostic
                logger.warning(
                    "[LLMExecutionPipelineService] Restarted compaction boundary remained over budget after detached projection bridge; deferring to the next recovery cycle (tokens=%s, budget=%s, bridge=%s)",
                    snapshot_total_tokens,
                    snapshot_prompt_budget,
                    bridge_diagnostic,
                )
                recovery_phase = "restarted_boundary_projection_reentry"
                yield compaction_presentation._build_compaction_boundary_restart_event(
                    reason="restarted_boundary_projection_over_budget",
                    signature=None,
                    recovery_phase=recovery_phase,
                    recovery_cycle=runtime_adoption._record_compaction_operational_reentry(
                        recovery_state=pre_call_overflow_recovery_state,
                        phase=recovery_phase,
                    ),
                )
                state.disposition = "stop"
                return
        compaction_failure_details = ""
        if recovery_mode == OVERFLOW_RECOVERY_MODE_COMPACTION and "compaction_service" in locals():
            diagnostic_getter = getattr(compaction_service, "get_last_auto_compaction_diagnostic", None)
            diagnostic = diagnostic_getter() if callable(diagnostic_getter) else None
            if isinstance(diagnostic, dict) and diagnostic:
                compaction_failure_details = (
                    f" [gate={diagnostic.get('gate')} trigger={diagnostic.get('trigger')} "
                    f"skip_reason={diagnostic.get('reason')}]"
                )
        if recovery_mode == OVERFLOW_RECOVERY_MODE_HYBRID:
            hybrid_trigger_reason = HybridOverflowRecoveryAdapter.build_pre_call_over_budget_trigger_reason(
                prompt_tokens=snapshot_total_tokens,
                prompt_budget=snapshot_prompt_budget,
            )
            hybrid_outcome = hybrid_recovery.PreCallHybridOutcome()
            hybrid_phase = hybrid_recovery.run_pre_call_hybrid_promotion(
                request=hybrid_recovery.PreCallHybridRequest(
                    gate="hybrid_over_budget", trigger_reason=hybrid_trigger_reason,
                    prompt_tokens=snapshot_total_tokens, provider_limit=snapshot_prompt_budget, prompt_budget=snapshot_prompt_budget,
                    iteration=iteration, processor_name=processor_name, session_id_str=session_id_str,
                    execution_id=runtime_execution_id, turn_id=runtime_turn_id,
                    streaming_enabled=streaming_enabled,
                ),
                outcome=hybrid_outcome, runtime=runtime, llm=llm, messages=messages,
                processor_config=processor_config, current_turn_messages=current_turn_messages,
                recovery_state=pre_call_overflow_recovery_state, streaming_handler=streaming_handler,
                turn_stage_emitter=turn_stage_emitter, materialize_terminal=materialize_terminal,
            )
            try:
                hybrid_event = await anext(hybrid_phase)
            except StopAsyncIteration:
                hybrid_done = True
            else:
                hybrid_done = False
            while not hybrid_done:
                try:
                    yield hybrid_event
                except BaseException as injected:
                    try:
                        hybrid_event = await hybrid_phase.athrow(injected)
                    except StopAsyncIteration:
                        hybrid_done = True
                else:
                    try:
                        hybrid_event = await anext(hybrid_phase)
                    except StopAsyncIteration:
                        hybrid_done = True
            if hybrid_outcome.disposition == "stop":
                state.disposition = "stop"
                return
            if hybrid_outcome.disposition != "continue":
                raise RuntimeError("Pre-call hybrid phase exhausted without an outcome")
            auto_compaction = hybrid_outcome.auto_compaction
            if hybrid_outcome.failure_details is not None:
                compaction_failure_details = hybrid_outcome.failure_details
            if hybrid_outcome.compacted:
                call_messages = await prompt_projection._build_provider_call_messages(
                    messages=messages,
                    processor_config=processor_config,
                )
                target_prompt_budget = snapshot_prompt_budget
                resolved_target_budget = getattr(auto_compaction, "target_prompt_budget", None)
                if isinstance(resolved_target_budget, int) and resolved_target_budget > 0:
                    target_prompt_budget = min(resolved_target_budget, snapshot_prompt_budget)
                effective_prompt_budget, post_compaction_prompt_tokens = overflow_projection._resolve_effective_post_compaction_budget(
                    messages=call_messages,
                    model_name=model_name,
                    iteration=iteration,
                    hard_prompt_budget=snapshot_prompt_budget,
                    requested_prompt_budget=target_prompt_budget,
                    request_footprint=processor_config.get("_request_token_footprint"),
                )
                if isinstance(effective_prompt_budget, int) and effective_prompt_budget > 0:
                    prompt_budget = effective_prompt_budget
                    runtime.read_budget_manager().force_trim_to_prompt_budget(
                        messages=call_messages,
                        model_name=model_name,
                        processor_name=processor_name,
                        prompt_budget=prompt_budget,
                        processor_config=processor_config,
                        reason=hybrid_trigger_reason,
                        messages_already_projected=True,
                    )
                    prompt_snapshot = await build_snapshot(prompt_budget, input_limit, snapshot_messages=call_messages)
                    snapshot_total_tokens = prompt_snapshot.get("total_tokens")
                    snapshot_limits = prompt_snapshot.get("limits") if isinstance(prompt_snapshot.get("limits"), dict) else {}
                    snapshot_prompt_budget = (
                        snapshot_limits.get("prompt_budget")
                        if isinstance(snapshot_limits.get("prompt_budget"), int) and snapshot_limits.get("prompt_budget", 0) > 0
                        else (prompt_budget if isinstance(prompt_budget, int) and prompt_budget > 0 else None)
                    )
                    if (
                        not isinstance(snapshot_prompt_budget, int)
                        and isinstance(snapshot_limits.get("input_limit"), int)
                        and snapshot_limits.get("input_limit", 0) > 0
                    ):
                        snapshot_prompt_budget = int(cast(int, snapshot_limits.get("input_limit")))
                    pre_call_overflow_recovered = (
                        isinstance(snapshot_total_tokens, int)
                        and isinstance(snapshot_prompt_budget, int)
                        and snapshot_total_tokens <= snapshot_prompt_budget
                    )
                    if pre_call_overflow_recovered:
                        logger.warning(
                            "[LLMExecutionPipelineService] Recovered pre-call hybrid prompt overflow with compaction (tokens=%s, budget=%s, target_budget=%s, post_tokens=%s)",
                            snapshot_total_tokens,
                            snapshot_prompt_budget,
                            target_prompt_budget,
                            post_compaction_prompt_tokens,
                        )
        if not pre_call_overflow_recovered:
            bridged_messages, bridge_diagnostic = (
                await overflow_projection._build_pre_call_overflow_projection_bridge(
                    read_trim_owner=runtime.read_budget_manager,
                    messages=messages,
                    processor_config=processor_config,
                    model_name=model_name,
                    processor_name=processor_name,
                    iteration=iteration,
                    prompt_budget=snapshot_prompt_budget,
                    recovery_state=pre_call_overflow_recovery_state,
                    reason=f"pre_call_{recovery_mode_label}_overflow_bridge",
                )
            )
            if bridged_messages is not None:
                call_messages = bridged_messages
                prompt_snapshot = await build_snapshot(
                    snapshot_prompt_budget,
                    input_limit,
                    snapshot_messages=call_messages,
                )
                snapshot_total_tokens = prompt_snapshot.get("total_tokens")
                pre_call_overflow_recovered = True
            if not pre_call_overflow_recovered:
                pre_call_overflow_recovery_state["last_failure"] = (
                    f"pre_call_{recovery_mode_label}_projection_over_budget"
                )
                pre_call_overflow_recovery_state["last_bridge"] = bridge_diagnostic
                logger.warning(
                    "[LLMExecutionPipelineService] Pre-call prompt remains over budget after detached projection bridge; deferring to the next recovery cycle (mode=%s, tokens=%s, budget=%s, details=%s, bridge=%s)",
                    recovery_mode_label,
                    snapshot_total_tokens,
                    snapshot_prompt_budget,
                    compaction_failure_details or None,
                    bridge_diagnostic,
                )
                recovery_phase = f"pre_call_{recovery_mode_label}_projection_reentry"
                yield compaction_presentation._build_compaction_boundary_restart_event(
                    reason=str(pre_call_overflow_recovery_state["last_failure"]),
                    signature=None,
                    recovery_phase=recovery_phase,
                    recovery_cycle=runtime_adoption._record_compaction_operational_reentry(
                        recovery_state=pre_call_overflow_recovery_state,
                        phase=recovery_phase,
                    ),
                )
                state.disposition = "stop"
                return
    state.call_messages = call_messages
    state.prompt_budget = prompt_budget
    state.prompt_snapshot = prompt_snapshot
    state.snapshot_total_tokens = snapshot_total_tokens
    state.disposition = "admit"
