"""Hybrid overflow recovery adapter for the LLM execution pipeline.

Hybrid is a Layer 1 overflow-recovery mode, but it is not the owner of trim or
summary compaction internals.  This module owns the low-dependency hybrid policy
seam: threshold evaluation and the bridge that runs hybrid's compaction leg
through the existing runtime summary-boundary helpers supplied by the execution
pipeline.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, MutableMapping
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.core.common.session_compaction_summary import CompactionSummaryGenerationError
from kait_os_main.core.execution.processor_types.llm.overflow_recovery.contracts import CompactionTerminalMaterializer
from kait_os_main.core.common.session_compaction_config import (
    OVERFLOW_RECOVERY_MODE_HYBRID,
    resolve_session_compaction_config,
)
from kait_os_main.core.common.token_usage import build_prompt_snapshot
from kait_os_main.core.execution.durable_transition_contract import (
    DurableTransitionReceipt,
    DurableTransitionVerificationRequired,
)
from kait_os_main.core.execution.processor_types.llm.compaction import CompactionAdoptionError
from kait_os_main.schemas.message import Message
from kait_os_main.core.execution.processor_types.llm import compaction_runtime_adoption as runtime_adoption
from kait_os_main.core.execution.processor_types.llm import compaction_presentation
from kait_os_main.core.execution.processor_types.llm.overflow_recovery.runtime import OverflowRuntime

logger = logging.getLogger(__name__)
pipeline_logger = logging.getLogger(f"{__package__.rsplit('.', 1)[0]}.execution_pipeline")


@dataclass(frozen=True)
class HybridCompactionResult:
    """Result returned after hybrid tries to promote a trimmed prompt to compaction."""

    compacted: bool
    events: list[Any]
    auto_compaction: Any | None = None
    diagnostic: dict[str, Any] | None = None


@dataclass(frozen=True)
class HybridRuntimeHooks:
    """Pipeline-owned callbacks used by the hybrid adapter.

    The callbacks keep persistence, live event construction, and boundary restart
    event ownership in the execution pipeline / compaction helpers.  Hybrid only
    decides when to invoke them and how to label its own mode-specific gate.
    """

    resolve_summary_user_id: Callable[..., Awaitable[UUID | None]]
    persist_current_turn_messages_before_compaction: Callable[..., Awaitable[None]]
    persist_auto_compaction_summary: Callable[..., Awaitable[DurableTransitionReceipt]]
    emit_turn_stage: Callable[..., Any]
    reset_streaming_handler_compaction_boundary: Callable[..., None]
    build_live_compaction_summary_event: Callable[..., Awaitable[Any | None]]
    build_compaction_boundary_signature: Callable[..., Any]
    build_compaction_boundary_restart_event: Callable[..., Any]


class HybridOverflowRecoveryAdapter:
    """Low-dependency owner for hybrid overflow-recovery policy/adapter logic."""

    @staticmethod
    def build_threshold_trigger_reason(*, prompt_tokens: int, threshold_tokens: int) -> str:
        """Return a compaction-runtime compatible reason for hybrid threshold crossing.

        The compaction manager already treats ``pre_call_prompt_over_budget`` as
        a full-recovery pressure signal.  Hybrid threshold crossing is the same
        pressure class with a higher gate: below the gate the trim leg can keep
        the provider prompt under the normal context budget; above it, hybrid
        must run summary compaction and restart from the new boundary.
        """

        return f"pre_call_prompt_over_budget:{prompt_tokens}/{threshold_tokens}:hybrid_threshold"

    @staticmethod
    def build_provider_overflow_trigger_reason(*, prompt_tokens: int, threshold_tokens: int) -> str:
        """Return a compaction-runtime compatible reason for provider overflow recovery."""

        return f"provider_prompt_overflow:{prompt_tokens}/{threshold_tokens}:hybrid_threshold"

    @staticmethod
    def build_pre_call_over_budget_trigger_reason(*, prompt_tokens: int, prompt_budget: int) -> str:
        """Return a compaction-runtime compatible reason for hybrid trim failure.

        Hybrid's threshold gate is an early promotion signal. If the trim leg still
        leaves the provider-call prompt over the hard prompt budget, hybrid must
        promote to summary compaction before the provider call rather than surfacing
        an unrecovered pre-call overflow.
        """

        return f"pre_call_prompt_over_budget:{prompt_tokens}/{prompt_budget}:hybrid_over_budget"

    @staticmethod
    def resolve_snapshot_prompt_tokens(
        *,
        messages: list[Message],
        model_name: str,
        iteration: int,
        prompt_budget: int,
        request_footprint: dict[str, Any] | None = None,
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

    @classmethod
    def evaluate_threshold(
        cls,
        *,
        messages: list[Message],
        processor_config: dict[str, Any],
        model_name: str,
        iteration: int,
    ) -> dict[str, Any]:
        """Evaluate the hybrid promotion threshold WITHOUT silent legs.

        Every leg of this decision must be reportable: the historic
        (prompt, threshold) pair API collapsed "threshold unset",
        "measurement failed" and "not crossed" into the same silent None,
        which made a never-firing hybrid gate undiagnosable from logs.
        """
        compaction_config = resolve_session_compaction_config(processor_config)
        threshold_tokens = compaction_config.hybrid_threshold_tokens
        if not isinstance(threshold_tokens, int) or threshold_tokens <= 0:
            return {
                "crossed": False,
                "reason": "threshold_unset",
                "prompt_tokens": None,
                "threshold_tokens": threshold_tokens,
            }
        prompt_tokens = cls.resolve_snapshot_prompt_tokens(
            messages=messages,
            model_name=model_name,
            iteration=iteration,
            prompt_budget=threshold_tokens,
            **({"request_footprint": processor_config["_request_token_footprint"]}
               if "_request_token_footprint" in processor_config else {}),
        )
        if not isinstance(prompt_tokens, int):
            return {
                "crossed": False,
                "reason": "prompt_measurement_failed",
                "prompt_tokens": None,
                "threshold_tokens": threshold_tokens,
            }
        if prompt_tokens < threshold_tokens:
            return {
                "crossed": False,
                "reason": "below_threshold",
                "prompt_tokens": prompt_tokens,
                "threshold_tokens": threshold_tokens,
            }
        return {
            "crossed": True,
            "reason": "threshold_crossed",
            "prompt_tokens": prompt_tokens,
            "threshold_tokens": threshold_tokens,
        }

    @classmethod
    def resolve_threshold_prompt_tokens(
        cls,
        *,
        messages: list[Message],
        processor_config: dict[str, Any],
        model_name: str,
        iteration: int,
    ) -> tuple[int | None, int | None]:
        """Return prompt/threshold pair only when the hybrid threshold is reached."""

        evaluation = cls.evaluate_threshold(
            messages=messages,
            processor_config=processor_config,
            model_name=model_name,
            iteration=iteration,
        )
        if not evaluation["crossed"]:
            return None, evaluation["threshold_tokens"]
        return evaluation["prompt_tokens"], evaluation["threshold_tokens"]

    @classmethod
    async def try_compact_runtime_messages(
        cls,
        *,
        hooks: HybridRuntimeHooks,
        runtime: OverflowRuntime,
        llm: Any,
        messages: list[Message],
        processor_config: dict[str, Any],
        session_id_str: str | None,
        current_turn_messages: list[Message] | None,
        streaming_enabled: bool,
        streaming_handler: Any,
        turn_stage_emitter: Any | None,
        iteration: int,
        provider_limit: int | None,
        prompt_budget: int | None,
        trigger_reason: str,
        compaction_gate: str,
    ) -> HybridCompactionResult:
        """Run hybrid's compaction leg through the normal summary boundary.

        Hybrid evaluates its threshold against the projected provider-call prompt,
        but once crossed it must compact the runtime message list and emit a
        compaction-boundary restart like summary-compaction mode.

        DB acquisition: the unit-of-work runtime binds ``processor_type.db``
        to None between phases (2026-07-16 UoW migration), which silently
        disabled this leg for every runner-driven execution. When the direct
        session is absent, a phase-scoped session is opened from
        ``processor_type.unit_of_work`` — the same pattern terminal
        persistence uses — and committed on success.
        """
        async with runtime.open_db_phase(
            "llm.hybrid_compaction", policy="hybrid_callable_open",
        ) as lease:
            return await cls._try_compact_runtime_messages_with_db(
                hooks=hooks, runtime=runtime, llm=llm, messages=messages,
                processor_config=processor_config, session_id_str=session_id_str,
                current_turn_messages=current_turn_messages, streaming_enabled=streaming_enabled,
                streaming_handler=streaming_handler, turn_stage_emitter=turn_stage_emitter,
                iteration=iteration, provider_limit=provider_limit, prompt_budget=prompt_budget,
                trigger_reason=trigger_reason, compaction_gate=compaction_gate,
                db_session=lease.db_session, owns_phase_session=lease.owned,
            )

    @classmethod
    async def _try_compact_runtime_messages_with_db(
        cls,
        *,
        hooks: HybridRuntimeHooks,
        runtime: OverflowRuntime,
        llm: Any,
        messages: list[Message],
        processor_config: dict[str, Any],
        session_id_str: str | None,
        current_turn_messages: list[Message] | None,
        streaming_enabled: bool,
        streaming_handler: Any,
        turn_stage_emitter: Any | None,
        iteration: int,
        provider_limit: int | None,
        prompt_budget: int | None,
        trigger_reason: str,
        compaction_gate: str,
        db_session: Any,
        owns_phase_session: bool,
    ) -> HybridCompactionResult:
        compaction_events: list[Any] = []
        session_uuid, ai_instance_uuid = runtime.read_identity(session_id_str)
        if db_session is None or session_uuid is None or ai_instance_uuid is None:
            logger.info("Hybrid compaction skipped: missing db/session/ai identity.")
            return HybridCompactionResult(
                False,
                compaction_events,
                None,
                {
                    "status": "skipped",
                    "gate": compaction_gate,
                    "trigger": trigger_reason,
                    "reason": "missing_runtime_identity",
                    "db_session": db_session is not None,
                    "session": str(session_uuid) if session_uuid is not None else None,
                    "ai_instance": str(ai_instance_uuid) if ai_instance_uuid is not None else None,
                },
            )

        resolved_prompt_budget = prompt_budget if isinstance(prompt_budget, int) and prompt_budget > 0 else None
        resolved_provider_limit = provider_limit if isinstance(provider_limit, int) and provider_limit > 0 else None
        if resolved_prompt_budget is None:
            resolved_prompt_budget = resolved_provider_limit
        if resolved_provider_limit is None:
            resolved_provider_limit = resolved_prompt_budget
        if not isinstance(resolved_prompt_budget, int) or resolved_prompt_budget <= 0:
            logger.info("Hybrid compaction skipped: prompt budget unresolved.")
            return HybridCompactionResult(
                False,
                compaction_events,
                None,
                {
                    "status": "skipped",
                    "gate": compaction_gate,
                    "trigger": trigger_reason,
                    "reason": "prompt_budget_unresolved",
                },
            )

        boundary_signature_before = hooks.build_compaction_boundary_signature(messages)
        pre_compaction_current_turn_source_messages = list(messages)
        try:
            from kait_os_main.core.common.session_compaction_manager import SessionCompactionManager

            summary_user_id = await hooks.resolve_summary_user_id(
                db_session=db_session,
                session_uuid=session_uuid,
            )
            compaction_service = SessionCompactionManager()
            auto_compaction = await compaction_service.try_auto_compact_prompt_overflow(
                session_id=session_uuid,
                ai_instance_id=ai_instance_uuid,
                messages=messages,
                processor_config=dict(processor_config or {}),
                preferred_llm=llm,
                provider_limit=resolved_provider_limit,
                prompt_budget=resolved_prompt_budget,
                trigger_reason=trigger_reason,
                compaction_gate=compaction_gate,
                db_session=db_session,
                user_id=summary_user_id,
            )
        except Exception as compaction_exc:
            await runtime.rollback(
                context="hybrid_provider_call_auto_compaction",
                error=compaction_exc,
            )
            raise

        if auto_compaction is None:
            logger.info("Hybrid compaction unavailable for trimmed provider prompt.")
            diagnostic_getter = getattr(compaction_service, "get_last_auto_compaction_diagnostic", None)
            diagnostic = diagnostic_getter() if callable(diagnostic_getter) else None
            if not isinstance(diagnostic, dict) or not diagnostic:
                diagnostic = {
                    "status": "skipped",
                    "gate": compaction_gate,
                    "trigger": trigger_reason,
                    "reason": "auto_compaction_unavailable",
                }
            return HybridCompactionResult(False, compaction_events, None, diagnostic)

        try:
            await hooks.persist_current_turn_messages_before_compaction(
                db_session=db_session,
                session_uuid=session_uuid,
                ai_instance_uuid=ai_instance_uuid,
                user_uuid=summary_user_id,
                current_turn_messages=current_turn_messages,
                current_turn_source_messages=pre_compaction_current_turn_source_messages,
            )

            adoption_receipt = await hooks.persist_auto_compaction_summary(
                db_session=db_session,
                session_uuid=session_uuid,
                ai_instance_uuid=ai_instance_uuid,
                summary_user_id=summary_user_id,
                auto_compaction=auto_compaction,
                live_messages=messages,
            )
            if not isinstance(adoption_receipt, DurableTransitionReceipt):
                verification_error = DurableTransitionVerificationRequired(
                    "hybrid compaction adoption returned no validated durable receipt"
                )
                raise CompactionAdoptionError(
                    "durable_adoption_verification_required",
                    cause=verification_error,
                    diagnostic={
                        "stage": "hybrid_adoption",
                        "receipt_type": type(adoption_receipt).__name__,
                    },
                ) from verification_error
        except CompactionAdoptionError:
            raise
        except Exception as adoption_exc:
            raise CompactionAdoptionError(
                "durable_adoption_persistence_failed",
                cause=adoption_exc,
                diagnostic={"stage": "hybrid_adoption"},
            ) from adoption_exc

        stage_event = hooks.emit_turn_stage(
            turn_stage_emitter,
            stage="pre_call_compaction" if compaction_gate in {"hybrid_threshold", "hybrid_over_budget"} else "retry",
            transition_reason=RuntimeTransitionReason.AUTOCOMPACT_APPLIED.value,
            details={
                "iteration": iteration,
                "trigger_reason": trigger_reason,
                "overflow_recovery_mode": OVERFLOW_RECOVERY_MODE_HYBRID,
                "compaction_gate": compaction_gate,
            },
        )
        if stage_event:
            compaction_events.append(stage_event)

        if streaming_enabled:
            hooks.reset_streaming_handler_compaction_boundary(streaming_handler)
            live_compaction_event = await hooks.build_live_compaction_summary_event(
                db_session=db_session,
                session_uuid=session_uuid,
                ai_instance_uuid=ai_instance_uuid,
                auto_compaction=auto_compaction,
            )
            if live_compaction_event is not None:
                compaction_events.append(live_compaction_event)

        boundary_signature_after = hooks.build_compaction_boundary_signature(messages)
        if boundary_signature_after != boundary_signature_before:
            compaction_events.append(
                hooks.build_compaction_boundary_restart_event(
                    reason=trigger_reason,
                    signature=boundary_signature_after,
                )
            )

        if owns_phase_session:
            commit = getattr(db_session, "commit", None)
            if callable(commit):
                await commit()

        logger.info(
            "Hybrid runtime compaction applied: session=%s gate=%s reason=%s message_count=%s restart=%s",
            session_uuid,
            compaction_gate,
            trigger_reason,
            len(messages),
            boundary_signature_after != boundary_signature_before,
        )
        return HybridCompactionResult(True, compaction_events, auto_compaction)


def _build_hybrid_runtime_hooks(
    *,
    runtime: OverflowRuntime,
    execution_id: object | None = None,
    turn_id: object | None = None,
    adoption_state: MutableMapping[str, object] | None = None,
) -> HybridRuntimeHooks:
    """Build hybrid hooks that defer all durable writes to one validated DTT."""

    pending_current_turn: dict[str, object] = {}
    hybrid_adoption_state = adoption_state if adoption_state is not None else {}

    async def persist_current_turn_messages_before_compaction(**kwargs: object) -> int:
        pending_current_turn["actual_messages"] = kwargs.get("current_turn_messages")
        pending_current_turn["messages"], pending_current_turn["owners"] = runtime_adoption.snapshot_current_turn(
            kwargs.get("current_turn_messages")
        )
        pending_current_turn["source_messages"] = runtime_adoption._clone_compaction_messages(
            kwargs.get("current_turn_source_messages") or []
        )
        return 0

    async def persist_auto_compaction_summary(
        **kwargs: object,
    ) -> DurableTransitionReceipt:
        session_uuid = kwargs.get("session_uuid")
        ai_instance_uuid = kwargs.get("ai_instance_uuid")
        auto_compaction = kwargs.get("auto_compaction")
        summary_user_id = kwargs.get("summary_user_id")
        receipt = await runtime_adoption.commit_with_retry(
            recovery_state=hybrid_adoption_state,
            request=runtime_adoption.AdoptionRequest(
                read_unit_of_work=runtime.read_uow,
                session_uuid=session_uuid,
                ai_instance_uuid=ai_instance_uuid,
                summary_user_id=summary_user_id,
                auto_compaction=auto_compaction,
                current_turn_messages=pending_current_turn.get('actual_messages'),
                current_turn_source_messages=None,
                persisted_current_turn_messages=pending_current_turn.get('messages'),
                persisted_current_turn_owners=pending_current_turn.get('owners', ()),
                persisted_current_turn_source_messages=pending_current_turn.get('source_messages'),
                live_messages=kwargs.get('live_messages'),
                execution_id=execution_id,
                turn_id=turn_id,
                source='session_compaction:hybrid',
            ),
        )
        hybrid_adoption_state["validated"] = True
        hybrid_adoption_state["auto_compaction"] = auto_compaction
        return receipt

    async def build_live_compaction_summary_event_best_effort(**kwargs: object) -> object | None:
        try:
            return await compaction_presentation._build_live_compaction_summary_event(**kwargs)
        except Exception:
            pipeline_logger.exception(
                "[LLMExecutionPipelineService] Hybrid live compaction event failed after validated adoption; continuing with the adopted boundary."
            )
            return None

    return HybridRuntimeHooks(
        resolve_summary_user_id=runtime_adoption._resolve_compaction_summary_user_id,
        persist_current_turn_messages_before_compaction=persist_current_turn_messages_before_compaction,
        persist_auto_compaction_summary=persist_auto_compaction_summary,
        emit_turn_stage=compaction_presentation._emit_turn_stage,
        reset_streaming_handler_compaction_boundary=compaction_presentation._reset_streaming_handler_compaction_boundary,
        build_live_compaction_summary_event=build_live_compaction_summary_event_best_effort,
        build_compaction_boundary_signature=compaction_presentation._build_compaction_boundary_signature,
        build_compaction_boundary_restart_event=compaction_presentation._build_compaction_boundary_restart_event,
    )


def _build_hybrid_result_after_validated_adoption_failure(
    *,
    adoption_state: MutableMapping[str, object],
    messages: list[Message],
    messages_snapshot: list[Message],
    trigger_reason: str,
    compaction_gate: str,
) -> HybridCompactionResult:
    """Preserve a validated hybrid adoption when adapter-owned side effects fail."""

    events: list[object] = []
    try:
        boundary_signature_before = compaction_presentation._build_compaction_boundary_signature(messages_snapshot)
        boundary_signature_after = compaction_presentation._build_compaction_boundary_signature(messages)
        if boundary_signature_after != boundary_signature_before:
            events.append(
                compaction_presentation._build_compaction_boundary_restart_event(
                    reason=trigger_reason,
                    signature=boundary_signature_after,
                )
            )
    except Exception:
        pipeline_logger.exception(
            "[LLMExecutionPipelineService] Hybrid restart projection failed after validated adoption; retaining the adopted boundary without a projected restart event."
        )
    return HybridCompactionResult(
        compacted=True,
        events=events,
        auto_compaction=adoption_state.get("auto_compaction"),
        diagnostic={
            "status": "applied",
            "gate": compaction_gate,
            "trigger": trigger_reason,
            "reason": "post_adoption_side_effect_failed",
        },
    )


@dataclass(frozen=True)
class PreCallHybridRequest:
    gate: Literal["hybrid_threshold", "hybrid_over_budget"]
    trigger_reason: str
    prompt_tokens: int
    provider_limit: int
    prompt_budget: int | None
    iteration: int
    processor_name: str
    session_id_str: str | None
    execution_id: object
    turn_id: object
    streaming_enabled: bool


@dataclass
class PreCallHybridOutcome:
    disposition: Literal["pending", "continue", "stop"] = "pending"
    compacted: bool = False
    auto_compaction: object | None = None
    failure_details: str | None = None


async def run_pre_call_hybrid_promotion(
    *, request: PreCallHybridRequest, outcome: PreCallHybridOutcome,
    runtime: OverflowRuntime, llm: object, messages: list[Message],
    processor_config: dict[str, object], current_turn_messages: list[Message] | None,
    recovery_state: dict[str, object], streaming_handler: object,
    turn_stage_emitter: object, materialize_terminal: CompactionTerminalMaterializer,
) -> AsyncGenerator[object, None]:
    """Execute an admitted promotion; caller owns admission and continuation.

    Running delivery precedes the rollback snapshot. Only adapter execution is
    caught, and a validated adoption is never restored. The caller must relay
    thrown exceptions into each suspended yield and read outcome after exhaustion.
    """
    if request.streaming_enabled:
        yield compaction_presentation._build_session_compaction_status_event(
            status="running",
            phase="summarizing",
            iteration=request.iteration,
            processor_name=request.processor_name,
            trigger_reason=request.trigger_reason,
            prompt_tokens=request.prompt_tokens,
            prompt_budget=request.prompt_budget,
            mode=OVERFLOW_RECOVERY_MODE_HYBRID,
        )
    hybrid_messages_snapshot = runtime_adoption._clone_compaction_messages(messages)
    hybrid_adoption_state: dict[str, object] = {}
    try:
        hybrid_result = await HybridOverflowRecoveryAdapter.try_compact_runtime_messages(
            hooks=_build_hybrid_runtime_hooks(
                runtime=runtime,
                execution_id=request.execution_id,
                turn_id=request.turn_id,
                adoption_state=hybrid_adoption_state,
            ),
            runtime=runtime,
            llm=llm,
            messages=messages,
            processor_config=processor_config,
            session_id_str=request.session_id_str,
            current_turn_messages=current_turn_messages,
            streaming_enabled=request.streaming_enabled,
            streaming_handler=streaming_handler,
            turn_stage_emitter=turn_stage_emitter,
            iteration=request.iteration,
            provider_limit=request.provider_limit,
            prompt_budget=request.prompt_budget,
            trigger_reason=request.trigger_reason,
            compaction_gate=request.gate,
        )
    except Exception as hybrid_exc:
        if not hybrid_adoption_state.get("validated"):
            runtime_adoption._restore_compaction_messages(messages, hybrid_messages_snapshot)
            if isinstance(hybrid_exc, CompactionAdoptionError):
                terminal_events = await materialize_terminal(
                    hybrid_exc,
                    terminal_prompt_budget=request.prompt_budget,
                )
                if terminal_events is None:
                    raise
                for terminal_event in terminal_events:
                    yield terminal_event
                outcome.disposition = "stop"
                return
            if isinstance(
                hybrid_exc,
                CompactionSummaryGenerationError,
            ) and runtime_adoption._summary_failure_requires_causal_propagation(
                hybrid_exc
            ):
                raise
            recovery_phase = (
                    "pre_call_hybrid_threshold_operational_reentry"
                    if request.gate == "hybrid_threshold"
                    else "pre_call_hybrid_over_budget_operational_reentry"
                )
            recovery_cycle = runtime_adoption._record_compaction_operational_reentry(
                recovery_state=recovery_state,
                phase=recovery_phase,
                error=hybrid_exc,
            )
            yield compaction_presentation._build_compaction_boundary_restart_event(
                reason=(
                    str(getattr(hybrid_exc, "reason", "") or "").strip()
                    or recovery_phase
                ),
                signature=None,
                recovery_phase=recovery_phase,
                recovery_cycle=recovery_cycle,
            )
            outcome.disposition = "stop"
            return
        pipeline_logger.exception(
            "[LLMExecutionPipelineService] Hybrid threshold side effect failed after validated adoption; retaining the adopted boundary."
            if request.gate == "hybrid_threshold"
            else "[LLMExecutionPipelineService] Pre-call hybrid side effect failed after validated adoption; retaining the adopted boundary."
        )
        hybrid_result = _build_hybrid_result_after_validated_adoption_failure(
            adoption_state=hybrid_adoption_state,
            messages=messages,
            messages_snapshot=hybrid_messages_snapshot,
            trigger_reason=request.trigger_reason,
            compaction_gate=request.gate,
        )
    compacted = hybrid_result.compacted
    if not compacted:
        runtime_adoption._restore_compaction_messages(messages, hybrid_messages_snapshot)
    hybrid_events = hybrid_result.events
    if request.gate == "hybrid_threshold":
        # The compaction leg's skip reasons were previously
        # discarded here — a crossed threshold with a silently
        # skipped compaction looked identical to a healthy one.
        hybrid_diagnostic = hybrid_result.diagnostic if isinstance(hybrid_result.diagnostic, dict) else {}
        emit_execution_trace(
            "llm.hybrid_compaction.result",
            status="info" if compacted else "warning",
            processor_name=request.processor_name,
            iteration=request.iteration,
            gate="hybrid_threshold",
            compacted=bool(compacted),
            skip_status=str(hybrid_diagnostic.get("status") or ""),
            skip_reason=str(hybrid_diagnostic.get("reason") or ""),
        )
    else:
        auto_compaction = hybrid_result.auto_compaction
        hybrid_diagnostic = hybrid_result.diagnostic
        if isinstance(hybrid_diagnostic, dict) and hybrid_diagnostic:
            outcome.failure_details = (
                f" [gate={hybrid_diagnostic.get('gate')} trigger={hybrid_diagnostic.get('trigger')} "
                f"skip_reason={hybrid_diagnostic.get('reason')}]"
            )
        outcome.auto_compaction = auto_compaction
    for hybrid_event in hybrid_events:
        yield hybrid_event
    if request.streaming_enabled and compaction_presentation._has_compaction_summary_event(hybrid_events):
        yield compaction_presentation._build_session_compaction_status_event(
            status="completed",
            phase="complete",
            iteration=request.iteration,
            processor_name=request.processor_name,
            trigger_reason=request.trigger_reason,
            prompt_tokens=request.prompt_tokens,
            prompt_budget=request.prompt_budget,
            mode=OVERFLOW_RECOVERY_MODE_HYBRID,
        )
    if compacted:
        if compaction_presentation._compaction_restart_requested(hybrid_events):
            if request.gate == "hybrid_threshold":
                pipeline_logger.info(
                    "[LLMExecutionPipelineService] Restarting recursion after hybrid threshold compaction boundary split."
                )
            else:
                pipeline_logger.warning(
                    "[LLMExecutionPipelineService] Restarting recursion after pre-call hybrid over-budget compaction split (tokens=%s, budget=%s)",
                    request.prompt_tokens,
                    request.prompt_budget,
                )
            outcome.disposition = "stop"
            return
        outcome.compacted = True
    outcome.disposition = "continue"
