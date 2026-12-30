from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass, field
from typing import Any

from kait_os_main.core.common.cognitive_segment import with_materialized_cognitive_segments
from kait_os_main.core.common.content import extract_text, has_visible_content
from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.core.common.events import InternalEventType
from kait_os_main.core.common.terminal_finality import (
    WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY,
    WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY,
    WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY,
    WORKER_WAIT_TRUSTED_ACK_EVIDENCE_VERSION,
    build_worker_wait_runtime_yield_receipt,
    validate_worker_wait_trusted_ack_evidence,
)
from kait_os_main.core.execution.response_modes import StreamingHandler
from kait_os_main.core.execution.response_processor import ResponseProcessor
from kait_os_main.utils.json_utils import safe_json_dumps

# Literal, not an import: this module owns the ORDINARY chat turn too, and it
# must be able to answer "is this a worker turn?" before any worker module is
# loaded (a mixed-generation worker module would otherwise break plain chat).
_SUBAGENT_WORKER_PIPELINE_KEY = "subagent_worker"


@dataclass(slots=True)
class LLMTurnTransition:
    reason: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class LLMTurnState:
    stage: str = "initialized"
    transitions: list[LLMTurnTransition] = field(default_factory=list)
    execution_ctx: dict[str, Any] = field(default_factory=dict)
    strategy_result: Any = None


class LLMTurnOwner:
    """
    Single owner for one LLM turn.

    The owner does not re-implement existing strategy/pipeline logic.
    It centralizes stage progression and transition ownership so `_stream_impl`
    no longer coordinates the turn ad-hoc.
    """

    def __init__(
        self,
        *,
        mixin: Any,
        llm_config: Any,
        runtime: dict[str, Any],
        context: dict[str, Any],
        config: dict[str, Any],
    ) -> None:
        self.mixin = mixin
        self.llm_config = llm_config
        self.runtime = runtime
        self.context = context
        self.config = config
        self.state = LLMTurnState()
        self._emit_stage_events = bool((config or {}).get("debug_turn_stages", False))

    @staticmethod
    def _normalize_transition_reason(reason: str | RuntimeTransitionReason) -> str:
        if isinstance(reason, RuntimeTransitionReason):
            return reason.value
        return str(reason)

    def _record_transition(self, reason: str, **details: Any) -> None:
        self.state.transitions.append(LLMTurnTransition(reason=reason, details=details))

    def emit_stage(
        self,
        stage: str,
        *,
        transition_reason: str | RuntimeTransitionReason | None = None,
        details: dict[str, Any] | None = None,
    ) -> str | None:
        self.state.stage = stage
        payload_details = dict(details or {})
        if transition_reason:
            transition_reason = self._normalize_transition_reason(transition_reason)
            self._record_transition(transition_reason, stage=stage, **payload_details)
        if not self._emit_stage_events:
            return None

        payload: dict[str, Any] = {
            "stage": stage,
            "step": self.runtime.get("step"),
            "total_steps": self.runtime.get("total_steps"),
            "processor_name": getattr(self.runtime.get("processor"), "name", None),
        }
        if transition_reason:
            payload["transition_reason"] = transition_reason
        if payload_details:
            payload["details"] = payload_details
        return safe_json_dumps({"event": "llm_turn_stage", "data": payload})

    @staticmethod
    async def consume_terminal_stream(
        stream: AsyncGenerator[dict[str, object], None],
    ) -> dict[str, object]:
        """Consume a direct-execute stream and resolve its authoritative terminal."""
        final_result: dict[str, object] | None = None
        terminal_failure: dict[str, object] | None = None
        async for event in stream:
            if not isinstance(event, dict):
                continue
            event_name = event.get("event")
            if event_name == InternalEventType.RESULT.value:
                result_data = event.get("data", {})
                if not isinstance(result_data, dict):
                    raise RuntimeError("LLM execute received a non-object terminal result.")
                final_result = result_data
            elif event.get("type") == "error" or event_name in {
                "error",
                InternalEventType.INTERRUPT.value,
            }:
                terminal_failure = event
        if terminal_failure is not None:
            return terminal_failure
        if final_result is not None:
            return final_result
        raise RuntimeError("LLM execute stream ended without a terminal event.")

    @staticmethod
    def process_final_response(
        *,
        recursion_state: object,
        final_output: object,
        tool_logs: list[object],
        streaming_handler: StreamingHandler,
        processor: object,
        new_messages_for_turn: list[object] | None,
        terminal_identity_merger: Callable[
            [dict[str, object] | None, StreamingHandler],
            dict[str, object],
        ],
    ) -> tuple[
        dict[str, object],
        object,
        list[object],
        dict[str, object] | None,
        list[dict[str, object]] | None,
    ]:
        """Own terminal response assembly for one completed LLM turn."""
        structured_mode = isinstance(recursion_state, dict) and recursion_state.get("mode") == "structured_output"
        filtered_tool_logs = list(tool_logs) if isinstance(tool_logs, list) else []
        if structured_mode:
            response_metadata: dict[str, object] = {
                "structured_output": True,
                "segments_count": recursion_state.get("segments_count", 0),
                "text_segments": recursion_state.get("text_segments", 0),
                "visual_block_segments": recursion_state.get("visual_block_segments", 0),
            }
            if hasattr(streaming_handler, "cognitive_segments"):
                response_metadata = with_materialized_cognitive_segments(
                    response_metadata,
                    fallback_segments=streaming_handler.cognitive_segments,
                )
            structured_output = ResponseProcessor.create_structured_output(
                final_output,
                processor,
                metadata=response_metadata,
            )
            return structured_output, final_output, filtered_tool_logs, response_metadata, None

        # A failed continuation has no authority to publish observation media
        # as an assistant answer. Keep the tool logs and transcript intact.
        failed = isinstance(recursion_state, dict) and recursion_state.get("status") == "failed"
        structured_output, final_output, response_metadata, canonical_transcript = ResponseProcessor.process_final_output(
            fallback_output=final_output,
            tool_logs=[] if failed else filtered_tool_logs,
            processor=processor,
            new_messages_for_turn=new_messages_for_turn,
        )
        if isinstance(response_metadata, dict) and any(
            key in response_metadata
            for key in (
                WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY,
                WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY,
                WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY,
            )
        ):
            response_metadata = dict(response_metadata)
            response_metadata.pop(WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY, None)
            response_metadata.pop(WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY, None)
            response_metadata.pop(WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY, None)
        worker_wait_receipt = build_worker_wait_runtime_yield_receipt(recursion_state)
        if worker_wait_receipt is not None and not has_visible_content(final_output):
            response_metadata = terminal_identity_merger(response_metadata, streaming_handler)
            trusted_ack = validate_worker_wait_trusted_ack_evidence(
                recursion_state.get(WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY)
                if isinstance(recursion_state, dict)
                else None
            )
            response_metadata = dict(response_metadata or {})
            response_metadata[WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY] = worker_wait_receipt
            if trusted_ack is not None:
                response_metadata[WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY] = {
                    "version": WORKER_WAIT_TRUSTED_ACK_EVIDENCE_VERSION,
                    "worker_wait_ack": trusted_ack,
                }
        return structured_output, final_output, filtered_tool_logs, response_metadata, canonical_transcript

    async def run(self) -> AsyncGenerator[Any, None]:
        stage_event = self.emit_stage("setup", transition_reason=RuntimeTransitionReason.TURN_STARTED.value)
        if stage_event:
            yield stage_event

        llm, model_name, streaming_enabled, processor_config, debug_execution_logs = await self.mixin._prepare_llm_setup(
            self.runtime,
            self.config,
        )

        if debug_execution_logs:
            stage_event = self.emit_stage(
                "setup_ready",
                transition_reason=RuntimeTransitionReason.LLM_PREPARED.value,
                details={"model_name": model_name, "streaming_enabled": streaming_enabled},
            )
            if stage_event:
                yield stage_event

        stage_event = self.emit_stage("context", transition_reason=RuntimeTransitionReason.CONTEXT_BUILD_STARTED.value)
        if stage_event:
            yield stage_event

        execution_ctx = await self.mixin._build_stream_execution_context(
            llm=llm,
            llm_config=self.llm_config,
            model_name=model_name,
            streaming_enabled=streaming_enabled,
            processor_config=processor_config,
            runtime=self.runtime,
            context=self.context,
            turn_stage_emitter=self.emit_stage,
        )
        self.state.execution_ctx = execution_ctx

        stage_event = self.emit_stage("strategy", transition_reason=RuntimeTransitionReason.STRATEGY_STARTED.value)
        if stage_event:
            yield stage_event

        strategy_result = None
        async for strategy_item in self.mixin._run_strategy_with_passthrough(
            strategy=execution_ctx["strategy"],
            messages=execution_ctx["messages"],
            llm=execution_ctx["llm"],
            processor=self.runtime["processor"],
            processor_config=processor_config,
            execution_logs=self.runtime["execution_logs"],
            session_id_str=execution_ctx["session_id_str"],
            step=self.runtime["step"],
            total_steps=self.runtime["total_steps"],
            streaming_enabled=streaming_enabled,
            get_ai_response=execution_ctx["get_ai_response"],
            streaming_handler=self.runtime["streaming_handler"],
            control_mode=self.config.get("control_mode", "auto"),
            decision_timeout=self.config.get("manual_decision_timeout"),
            user_id_for_checkpoint=execution_ctx["user_id_for_checkpoint"],
            execution_id=execution_ctx["execution_id"],
            pipeline_state=self.runtime["pipeline_state"],
            turn_id=execution_ctx.get("turn_id"),
            input_text=self.runtime["input_text"],
            multimodal_content=self.runtime["multimodal_content"],
        ):
            if all(
                hasattr(strategy_item, attr)
                for attr in ("final_output", "tool_logs", "recursion_state", "new_messages_for_turn")
            ):
                strategy_result = strategy_item
                continue
            yield strategy_item

        if strategy_result is None:
            strategy_result = type(
                "_FallbackStrategyExecutionResult",
                (),
                {
                    "final_output": "",
                    "tool_logs": [],
                    "recursion_state": None,
                    "new_messages_for_turn": [],
                },
            )()
        self.state.strategy_result = strategy_result

        stage_event = self.emit_stage("finalize", transition_reason=RuntimeTransitionReason.FINALIZATION_STARTED.value)
        if stage_event:
            yield stage_event

        (
            structured_output,
            final_output,
            filtered_tool_logs,
            response_metadata,
            canonical_turn_transcript,
        ) = self.mixin._process_final_response(
            recursion_state=strategy_result.recursion_state,
            final_output=strategy_result.final_output,
            tool_logs=strategy_result.tool_logs,
            segment_capture_config=execution_ctx["segment_capture_config"],
            streaming_handler=self.runtime["streaming_handler"],
            current_turn_messages=execution_ctx["current_turn_messages"],
            messages=execution_ctx["messages"],
            processor=self.runtime["processor"],
            new_messages_for_turn=strategy_result.new_messages_for_turn,
        )

        from kait_os_main.core.context.message_timestamps import TIMESTAMPED_MODEL_HISTORY

        initial_messages = execution_ctx["messages"]
        initial_metadata = getattr(initial_messages[0], "metadata", None) if initial_messages else None
        if isinstance(initial_metadata, dict) and initial_metadata.get(TIMESTAMPED_MODEL_HISTORY) is True:
            response_metadata = {**(response_metadata or {}), TIMESTAMPED_MODEL_HISTORY: True}

        # Subagent worker finality. This is the ordinary chat turn owner too, so
        # the server-owned key decides whether ANY worker module is imported
        # here: a mixed-generation worker module must never be able to break a
        # plain conversation on its way to a terminal payload.
        turn_pipeline_state = self.runtime.get("pipeline_state")
        if isinstance(turn_pipeline_state, dict) and turn_pipeline_state.get(
            _SUBAGENT_WORKER_PIPELINE_KEY
        ):
            # max_turns: an iteration-cap synthesis is a partial result, and a
            # fork that did not receive the whole parent context is incomplete
            # with its exact withheld classes - never silently completed.
            from kait_os_main.core.agents.worker_adapter import (
                mark_worker_fork_context_incomplete,
                mark_worker_max_turns_partial,
            )
            from kait_os_main.tools.tool_executor_parts.core.runtime.subagent_worker_hooks import (
                run_worker_stop_hooks,
            )

            response_metadata = mark_worker_max_turns_partial(
                response_metadata,
                recursion_state=strategy_result.recursion_state,
                pipeline_state=turn_pipeline_state,
            )
            response_metadata = mark_worker_fork_context_incomplete(
                response_metadata,
                pipeline_state=turn_pipeline_state,
            )
            # `Stop` hooks: observe-only, after the final output is fixed and
            # before the terminal payload is built (no extra iteration).
            stop_hook_receipts = await run_worker_stop_hooks(
                executor=getattr(self.runtime["processor"], "tool_executor", None),
                pipeline_state=turn_pipeline_state,
                final_output=extract_text(final_output),
            )
            if stop_hook_receipts:
                response_metadata = dict(response_metadata or {})
                response_metadata["subagent_worker_hooks"] = {"Stop": stop_hook_receipts}

        # Owner processor Stop hooks apply to every turn of the processor. The
        # hook module is imported only when the server-owned projection exists,
        # so a plain turn without hook policy touches nothing new.
        from kait_os_main.core.agents.processor_hooks import PROCESSOR_HOOKS_CONTEXT_KEY
        from kait_os_main.tools.tool_context import get_tool_execution_context

        live_tool_context = get_tool_execution_context()
        if isinstance(live_tool_context, dict) and live_tool_context.get(PROCESSOR_HOOKS_CONTEXT_KEY):
            from kait_os_main.tools.tool_executor_parts.core.runtime.subagent_worker_hooks import (
                run_processor_stop_hooks,
            )

            processor_stop_receipts = await run_processor_stop_hooks(
                executor=getattr(self.runtime["processor"], "tool_executor", None),
                final_output=extract_text(final_output),
            )
            if processor_stop_receipts:
                response_metadata = dict(response_metadata or {})
                response_metadata["processor_hooks"] = {"Stop": processor_stop_receipts}

        if (
            isinstance(strategy_result.recursion_state, dict)
            and strategy_result.recursion_state.get("status") == "failed"
            and strategy_result.recursion_state.get("terminal_reason") == "missing_executable_tool_call"
        ):
            raise RuntimeError(
                strategy_result.recursion_state.get("error_message")
                or "Generic function_call activity was observed but no executable tool_call surfaced before termination."
            )

        output_length = len(extract_text(final_output))
        processor_end_event = self.mixin._build_processor_end_event(
            streaming_enabled=streaming_enabled,
            step=self.runtime["step"],
            processor=self.runtime["processor"],
            output_length=output_length,
            pipeline_state=self.runtime["pipeline_state"],
        )
        if processor_end_event:
            yield processor_end_event

        result_payload = self.mixin._build_internal_result_payload(
            structured_output=structured_output,
            response_metadata=response_metadata,
            canonical_turn_transcript=canonical_turn_transcript,
        )
        yield self.mixin._build_internal_result_event(result_payload=result_payload)
