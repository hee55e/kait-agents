"""Wrapper-scoped predictive compaction task identity and lifetime.

Candidate eligibility/config remain canonical common owners. This module owns
reuse, synchronous invalidation and result harvesting on the borrowed state;
foreground compaction, DB adoption and provider execution remain separate.
"""
from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable, Coroutine

from kait_os_main.core.common.session_compaction_candidate import (
    PredictiveCompactionDecision,
    evaluate_predictive_compaction_candidate,
)
from kait_os_main.core.common.session_compaction_config import resolve_session_compaction_config
from kait_os_main.utils.json_utils import safe_json_dumps

logger = logging.getLogger("kait_os_main.core.execution.processor_types.llm.execution_pipeline")


def normalize_boundary_identity(
    signature: tuple[str, int] | None,
) -> tuple[str | None, str | None]:
    if signature is None:
        return None, None
    snapshot_id, boundary_index = signature
    return str(snapshot_id), f"{snapshot_id}:{boundary_index}"


def resolve_numeric_input(
    processor_config: dict[str, object],
    key: str,
) -> float | None:
    for scope in (
        processor_config.get("token_settings"),
        processor_config,
        processor_config.get("llm_provider"),
    ):
        if not isinstance(scope, dict) or key not in scope:
            continue
        value = scope.get(key)
        if value is None or isinstance(value, bool):
            return None
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return None
        return parsed if math.isfinite(parsed) and parsed > 0 else None
    return None


def evaluate_policy(
    *,
    processor_config: dict[str, object],
    current_prompt_tokens: int,
    hard_threshold_tokens: int | None,
) -> PredictiveCompactionDecision:
    compaction_config = resolve_session_compaction_config(processor_config)
    return evaluate_predictive_compaction_candidate(
        policy=compaction_config.predictive_policy,
        current_prompt_tokens=current_prompt_tokens,
        hard_threshold_tokens=hard_threshold_tokens,
        recent_growth_tokens_per_second=resolve_numeric_input(
            processor_config,
            "predictive_compaction_recent_growth_tokens_per_second",
        ),
        expected_generation_latency_ms=resolve_numeric_input(
            processor_config,
            "predictive_compaction_expected_generation_latency_ms",
        ),
        economics=None,
    )


def context_key(
    *,
    execution_id: object,
    generation: object,
    turn_id: object,
    boundary_signature: tuple[str, int] | None,
    processor_config: dict[str, object],
    provider: str,
    model_name: str,
    tool_binding_signature: object,
) -> tuple[object, ...]:
    _boundary_snapshot_id, normalized_boundary_signature = (
        normalize_boundary_identity(boundary_signature)
    )
    return (
        str(execution_id or "").strip(),
        str(generation or "").strip(),
        str(turn_id or "").strip() or None,
        normalized_boundary_signature,
        str(provider or "").strip().lower(),
        str(model_name or "").strip(),
        repr(tool_binding_signature),
        safe_json_dumps(
            processor_config,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
    )


def consume_task_result(task: asyncio.Task[object]) -> None:
    if task.cancelled():
        return
    try:
        task.exception()
    except (asyncio.CancelledError, Exception):
        return


def invalidate(
    predictive_state: dict[str, object] | None,
    *,
    context_key: tuple[object, ...] | None = None,
    close: bool = False,
) -> None:
    if not isinstance(predictive_state, dict):
        return
    task = predictive_state.get("task")
    if isinstance(task, asyncio.Task) and not task.done():
        task.cancel()
    predictive_state["task"] = None
    predictive_state["ready_candidate"] = None
    predictive_state["task_request_key"] = None
    predictive_state["ready_request_key"] = None
    predictive_state["context_key"] = context_key
    if close:
        predictive_state["closed"] = True


def refresh(
    predictive_state: dict[str, object] | None,
    *,
    context_key: tuple[object, ...],
) -> None:
    if not isinstance(predictive_state, dict):
        return
    if predictive_state.get("context_key") != context_key:
        invalidate(
            predictive_state,
            context_key=context_key,
        )
        return
    task = predictive_state.get("task")
    if isinstance(task, asyncio.Task) and task.done():
        predictive_state["task"] = None
        task_request_key = predictive_state.pop("task_request_key", None)
        try:
            candidate = task.result()
        except asyncio.CancelledError:
            candidate = None
        except Exception:
            logger.info(
                "[LLMExecutionPipelineService] Predictive compaction candidate preparation failed; preserving full-summary fallback.",
                exc_info=True,
            )
            candidate = None
        predictive_state["ready_candidate"] = candidate
        predictive_state["ready_request_key"] = (
            task_request_key if candidate is not None else None
        )


def start_preparation(
    predictive_state: dict[str, object] | None,
    *,
    context_key: tuple[object, ...],
    request_key: tuple[object, ...],
    factory: Callable[[], Coroutine[object, object, object]],
) -> bool:
    if not isinstance(predictive_state, dict) or predictive_state.get("closed"):
        return False
    refresh(
        predictive_state,
        context_key=context_key,
    )
    task = predictive_state.get("task")
    if isinstance(task, asyncio.Task) and not task.done():
        if predictive_state.get("task_request_key") == request_key:
            return False
        task.cancel()
        predictive_state["task"] = None
        predictive_state["task_request_key"] = None
    if (
        predictive_state.get("ready_candidate") is not None
        and predictive_state.get("ready_request_key") == request_key
    ):
        return False
    predictive_state["ready_candidate"] = None
    predictive_state["ready_request_key"] = None
    task = asyncio.create_task(factory())
    task.add_done_callback(consume_task_result)
    predictive_state["task"] = task
    predictive_state["task_request_key"] = request_key
    return True
