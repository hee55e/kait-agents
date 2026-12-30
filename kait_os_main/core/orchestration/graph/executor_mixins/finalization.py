from __future__ import annotations

import copy
import logging
from collections.abc import AsyncGenerator
from typing import Any

from kait_os_main.core.common.cognitive_segment import (
    materialize_cognitive_segments_from_metadata,
    with_materialized_cognitive_segments,
)
from kait_os_main.core.common.content import has_visible_content
from kait_os_main.core.common.events import event as evt
from kait_os_main.core.common.interrupted_policy import derive_interrupted_reason_from_stream_error
from kait_os_main.core.common.terminal_finality import (
    WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY,
    WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY,
    WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY,
    build_graph_worker_wait_runtime_yield_authorization,
    has_terminal_renderable_progress,
    is_post_tool_final_missing_stream_error,
    provider_response_successful_terminal,
)
from kait_os_main.core.execution.final_synthesis_cursor import (
    FINAL_SYNTHESIS_INPUT_CURSOR_KEY,
    capture_final_synthesis_input_cursor,
)
from kait_os_main.core.orchestration.graph.execution.merge_wait_contract import (
    MergeWaitStateMachineContract,
)
from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)

class GraphExecutorFinalizationMixin:
    """deadlock/final response/pipeline_end 책임."""

    @staticmethod
    def _clear_terminal_outputs_for_post_tool_missing(terminal_processors: list[dict[str, Any]]) -> None:
        for terminal_processor in terminal_processors:
            if not isinstance(terminal_processor, dict):
                continue
            metadata = terminal_processor.get("metadata")
            if not isinstance(metadata, dict):
                continue
            stream_error = metadata.get("stream_error")
            if is_post_tool_final_missing_stream_error(stream_error):
                terminal_processor["output"] = ""

    @staticmethod
    def _response_identity(metadata: dict[str, Any]) -> str:
        return str(
            metadata.get("openai_response_id")
            or metadata.get("response_id")
            or ""
        ).strip()

    @classmethod
    def _stream_error_superseded_by_successful_response(
        cls,
        *,
        stream_error: dict[str, Any],
        final_metadata: dict[str, Any],
    ) -> bool:
        selected_response_id = cls._response_identity(final_metadata)
        failed_response_id = cls._response_identity(stream_error)
        selected_response_status = str(final_metadata.get("response_status") or "").strip()
        confirmed_response_id = str(
            final_metadata.get("response_completion_confirmed_response_id") or ""
        ).strip()
        return bool(
            selected_response_id
            and failed_response_id
            and selected_response_id != failed_response_id
            and selected_response_status
            and provider_response_successful_terminal(selected_response_status)
            and final_metadata.get("response_completion_confirmed") is True
            and confirmed_response_id == selected_response_id
        )

    @classmethod
    def _archive_superseded_stream_error(
        cls,
        *,
        final_metadata: dict[str, Any],
        terminal_processors: list[dict[str, Any]],
        stream_error: dict[str, Any],
    ) -> None:
        selected_response_id = cls._response_identity(final_metadata)
        selected_response_status = str(final_metadata.get("response_status") or "").strip()
        failed_response_id = cls._response_identity(stream_error)
        archived_error = copy.deepcopy(stream_error)
        archived_error.update(
            {
                "attempt_outcome": "recovered",
                "superseded_by_response_id": selected_response_id,
                "superseded_by_response_status": selected_response_status,
            }
        )

        prior_errors = final_metadata.get("prior_attempt_stream_errors")
        if not isinstance(prior_errors, list):
            prior_errors = []
            final_metadata["prior_attempt_stream_errors"] = prior_errors
        if archived_error not in prior_errors:
            prior_errors.append(archived_error)

        existing = final_metadata.get("stream_error")
        if isinstance(existing, dict) and cls._response_identity(existing) == failed_response_id:
            final_metadata.pop("stream_error", None)

        for terminal_processor in terminal_processors:
            metadata = terminal_processor.get("metadata")
            if not isinstance(metadata, dict):
                continue
            processor_error = metadata.get("stream_error")
            if not isinstance(processor_error, dict):
                continue
            if cls._response_identity(processor_error) == failed_response_id:
                metadata.pop("stream_error", None)

        logger.info(
            "[GraphExecutor] Superseded prior attempt stream_error after confirmed terminal response: failed_response_id=%s selected_response_id=%s selected_response_status=%s",
            failed_response_id,
            selected_response_id,
            selected_response_status,
        )

    @classmethod
    def _resolve_terminal_stream_error(
        cls,
        final_metadata: dict[str, Any],
        terminal_processors: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        candidates: list[dict[str, Any]] = []
        existing = final_metadata.get("stream_error")
        if isinstance(existing, dict) and existing:
            candidates.append(existing)

        for terminal_processor in reversed(terminal_processors):
            metadata = terminal_processor.get("metadata")
            if not isinstance(metadata, dict):
                continue
            stream_error = metadata.get("stream_error")
            if not isinstance(stream_error, dict) or not stream_error:
                continue
            if stream_error not in candidates:
                candidates.append(stream_error)

        for stream_error in candidates:
            if cls._stream_error_superseded_by_successful_response(
                stream_error=stream_error,
                final_metadata=final_metadata,
            ):
                cls._archive_superseded_stream_error(
                    final_metadata=final_metadata,
                    terminal_processors=terminal_processors,
                    stream_error=stream_error,
                )
                continue
            copied = copy.deepcopy(stream_error)
            final_metadata["stream_error"] = copied
            return copied
        return None

    @staticmethod
    def _authoritative_processor_type_for_terminal(
        ctx,
        terminal_processor: dict[str, Any],
    ) -> Any:
        terminal_processor_id = str(terminal_processor.get("processor_id") or "").strip()
        terminal_step = terminal_processor.get("step")
        if not terminal_processor_id:
            return None
        for executed_processor in reversed(ctx.executed_processors):
            if not isinstance(executed_processor, dict):
                continue
            executed_processor_id = str(executed_processor.get("processor_id") or "").strip()
            if executed_processor_id != terminal_processor_id:
                continue
            if executed_processor.get("step") != terminal_step:
                continue
            return executed_processor.get("type")
        return None

    def _remove_unbacked_worker_wait_receipt(
        self,
        ctx,
        final_metadata: dict[str, Any],
        terminal_processors: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        contextual_candidates: list[dict[str, Any]] = []
        removed_processor_receipt = False
        final_metadata.pop(WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY, None)
        for terminal_processor in terminal_processors:
            if not isinstance(terminal_processor, dict):
                continue
            metadata = terminal_processor.get("metadata")
            if not isinstance(metadata, dict):
                continue
            metadata.pop(WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY, None)
            if WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY not in metadata:
                metadata.pop(WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY, None)
                continue
            processor_type = self._authoritative_processor_type_for_terminal(
                ctx,
                terminal_processor,
            )
            if (
                not has_visible_content(terminal_processor.get("output"))
                and self.finalizer.metadata_allows_worker_wait_silent_close(
                    metadata,
                    processor_type=processor_type,
                )
            ):
                contextual_candidates.append(terminal_processor)
                continue
            metadata.pop(WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY, None)
            metadata.pop(WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY, None)
            removed_processor_receipt = True

        if len(contextual_candidates) != 1:
            for terminal_processor in contextual_candidates:
                metadata = terminal_processor.get("metadata")
                if isinstance(metadata, dict):
                    metadata.pop(WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY, None)
                    metadata.pop(WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY, None)
            contextual_candidates = []

        contextual_terminal_processor = contextual_candidates[0] if contextual_candidates else None
        removed_final_receipt = False
        if (
            WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY in final_metadata
            and contextual_terminal_processor is None
        ):
            final_metadata.pop(WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY, None)
            final_metadata.pop(WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY, None)
            removed_final_receipt = True

        if removed_final_receipt or removed_processor_receipt:
            logger.warning(
                "[GraphExecutor] Removed worker-wait runtime receipt without authoritative LLM terminal processor evidence"
            )
        return contextual_terminal_processor

    @staticmethod
    def _apply_graph_worker_wait_authorization(
        ctx,
        final_metadata: dict[str, Any],
        terminal_processor: dict[str, Any],
    ) -> bool:
        metadata = terminal_processor.get("metadata")
        if not isinstance(metadata, dict):
            return False
        receipt = metadata.get(WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY)
        canonical_turn_transcript = metadata.get("canonical_turn_transcript")
        trusted_ack_evidence = metadata.get(WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY)
        authorization = build_graph_worker_wait_runtime_yield_authorization(
            execution_id=getattr(ctx, "execution_id", None),
            turn_id=getattr(ctx, "turn_id", None),
            processor_id=terminal_processor.get("processor_id"),
            step=terminal_processor.get("step"),
            receipt=receipt,
            response_status=metadata.get("response_status"),
            canonical_tool_activity_resolved=True,
            visible_output=False,
            canonical_turn_transcript=canonical_turn_transcript,
            trusted_ack_evidence=trusted_ack_evidence,
        )
        if authorization is None:
            return False
        if not isinstance(receipt, dict):
            return False
        metadata[WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY] = copy.deepcopy(authorization)
        final_metadata[WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY] = copy.deepcopy(receipt)
        final_metadata[WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY] = copy.deepcopy(authorization)
        final_metadata["response_status"] = authorization["payload"]["provider_response_status"]
        return True

    @staticmethod
    def _remove_worker_wait_authorization(
        final_metadata: dict[str, Any],
        terminal_processors: list[dict[str, Any]],
    ) -> None:
        final_metadata.pop(WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY, None)
        final_metadata.pop(WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY, None)
        final_metadata.pop(WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY, None)
        for terminal_processor in terminal_processors:
            if not isinstance(terminal_processor, dict):
                continue
            metadata = terminal_processor.get("metadata")
            if not isinstance(metadata, dict):
                continue
            metadata.pop(WORKER_WAIT_RUNTIME_YIELD_METADATA_KEY, None)
            metadata.pop(WORKER_WAIT_RUNTIME_YIELD_AUTHORIZATION_METADATA_KEY, None)
            metadata.pop(WORKER_WAIT_TRUSTED_ACK_EVIDENCE_KEY, None)

    def _fail_closed_worker_wait_authorization(
        self,
        *,
        final_metadata: dict[str, Any],
        terminal_processors: list[dict[str, Any]],
        terminal_processor: dict[str, Any],
    ) -> dict[str, Any]:
        self._remove_worker_wait_authorization(final_metadata, terminal_processors)
        metadata = terminal_processor.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        failed_metadata = self.finalizer._attach_post_tool_missing_stream_error(
            metadata,
            output=terminal_processor.get("output"),
            processor_name=terminal_processor.get("processor_name"),
            step=terminal_processor.get("step"),
        )
        terminal_processor["metadata"] = failed_metadata
        stream_error = failed_metadata.get("stream_error")
        if not isinstance(stream_error, dict) or not stream_error:
            raise RuntimeError("worker-wait authorization failure did not produce a terminal stream error")
        copied = copy.deepcopy(stream_error)
        final_metadata["stream_error"] = copied
        logger.warning(
            "[GraphExecutor] Worker-wait authorization construction failed; forcing fail-closed interrupted finality"
        )
        return copied

    def _build_deadlock_error_event(self, ctx, state) -> Any | None:
        await_deps = ctx.await_dependencies
        if not await_deps:
            return None

        classification = MergeWaitStateMachineContract.classify_suspended_nodes(
            await_dependencies=await_deps,
            await_received=ctx.await_received,
            executed_nodes=state.executed_nodes,
            ready_queue=state.await_ready_queue,
            suspended_nodes=state.suspended_await_nodes,
        )

        unmet_details = classification.deadlocked
        real_suspended = list(unmet_details.keys())
        for node_id in classification.resolved:
            logger.warning(
                "[GraphExecutor] Deadlock check skipped resolved await node '%s' (all dependencies already satisfied).",
                node_id,
            )

        if not real_suspended:
            return None

        error_msg = (
            f"🛑 Execution Deadlock Detected: The following nodes are waiting for dependencies that never completed: {real_suspended}. "
            f"Details: {unmet_details}. "
            f"Please check your graph connections."
        )
        logger.error("[GraphExecutor] %s", error_msg)
        return evt.error(
            message=error_msg,
            details={
                "suspended_nodes": list(real_suspended),
                "unmet_dependencies": unmet_details,
                "executed_nodes": list(state.executed_nodes),
            },
        )

    def _ensure_cognitive_segments_in_final_metadata(
        self,
        final_metadata: dict[str, Any],
        terminal_processors: list[dict[str, Any]],
    ) -> None:
        segments_in_meta = materialize_cognitive_segments_from_metadata(final_metadata)

        if isinstance(segments_in_meta, list) and segments_in_meta:
            return

        recovered_segments = self.finalizer.extract_cognitive_segments(terminal_processors)
        if recovered_segments:
            merged_metadata = with_materialized_cognitive_segments(
                final_metadata,
                fallback_segments=recovered_segments,
            )
            final_metadata.clear()
            final_metadata.update(merged_metadata)

    def _resolve_final_response(
        self,
        ctx,
        state,
        terminal_processors: list[dict[str, Any]],
    ) -> Any:
        final_response = ""
        last_out_debug = "None"

        if state.last_executed_node_id:
            node_out = ctx.get_node_output(state.last_executed_node_id)
            last_out_debug = str(node_out)[:100]
            if node_out is not None:
                final_response = node_out

        logger.debug(
            "[GraphExecutor] LastNode=%s, Output=%s, Terminals=%d",
            state.last_executed_node_id,
            last_out_debug,
            len(terminal_processors),
        )

        if final_response in (None, ""):
            final_response = terminal_processors[-1]["output"] if terminal_processors else ""

        if terminal_processors:
            logger.info(
                "[GraphExecutor] Found %d terminal processor(s), using last terminal output for DB",
                len(terminal_processors),
            )
        else:
            logger.info("[GraphExecutor] No terminal processors - no AI response to save (HITL rejected or empty output)")

        return final_response

    async def _yield_success_final_events(
        self,
        *,
        ctx,
        state,
    ) -> AsyncGenerator[Any, None]:
        final_metadata = copy.deepcopy(ctx.current_metadata) if ctx.current_metadata else {}

        deadlock_event = self._build_deadlock_error_event(ctx, state)
        if deadlock_event:
            yield deadlock_event
            yield evt.pipeline_interrupted(
                final_response="",
                terminal_processors=[],
                pipeline_state=ctx.get_pipeline_state(include_cache=False, include_context=False),
                metadata=final_metadata,
                reason="error_deadlock",
                execution_id=getattr(ctx, "execution_id", None),
                turn_id=getattr(ctx, "turn_id", None),
                error_info=clone_json_value(deadlock_event.data),
            )
            return

        terminal_processors = self.finalizer.build_terminal_processors(ctx)
        contextual_worker_wait_processor = self._remove_unbacked_worker_wait_receipt(
            ctx,
            final_metadata,
            terminal_processors,
        )
        self._ensure_cognitive_segments_in_final_metadata(final_metadata, terminal_processors)
        final_response = self._resolve_final_response(ctx, state, terminal_processors)

        verified_worker_wait_silent_close = False
        if contextual_worker_wait_processor is not None and not has_visible_content(final_response):
            verified_worker_wait_silent_close = self._apply_graph_worker_wait_authorization(
                ctx,
                final_metadata,
                contextual_worker_wait_processor,
            )
            if verified_worker_wait_silent_close:
                final_response = ""
            else:
                self._fail_closed_worker_wait_authorization(
                    final_metadata=final_metadata,
                    terminal_processors=terminal_processors,
                    terminal_processor=contextual_worker_wait_processor,
                )
                final_response = ""
        elif contextual_worker_wait_processor is not None:
            self._remove_worker_wait_authorization(final_metadata, terminal_processors)
        stream_error = self._resolve_terminal_stream_error(final_metadata, terminal_processors)

        if stream_error:
            if is_post_tool_final_missing_stream_error(stream_error):
                self._clear_terminal_outputs_for_post_tool_missing(terminal_processors)
                final_response = ""
                logger.warning(
                    "[GraphExecutor] terminal_tool_activity_without_resolved_post_tool_final: suppressing successful terminal final_response execution_id=%s openai_response_id=%s response_status=%s",
                    getattr(ctx, "execution_id", None),
                    stream_error.get("openai_response_id"),
                    stream_error.get("response_status"),
                    extra={
                        "execution_id": getattr(ctx, "execution_id", None),
                        "openai_response_id": stream_error.get("openai_response_id"),
                        "response_status": stream_error.get("response_status"),
                    },
                )
            has_renderable_progress = has_terminal_renderable_progress(
                final_response=final_response,
                terminal_processors=terminal_processors,
                final_metadata=final_metadata,
            )
            interrupted_reason = derive_interrupted_reason_from_stream_error(
                stream_error,
                has_renderable_progress=has_renderable_progress,
            )
            logger.warning(
                "[GraphExecutor] Finalizing degraded stream as pipeline_interrupted: execution_id=%s reason=%s renderable_progress=%s response_id=%s response_status=%s emitted_payload_count=%s retry_provenance=%s error=%s stream_error=%s",
                getattr(ctx, "execution_id", None),
                interrupted_reason,
                has_renderable_progress,
                stream_error.get("openai_response_id"),
                stream_error.get("response_status"),
                stream_error.get("emitted_payload_count"),
                stream_error.get("retry_provenance"),
                stream_error.get("error"),
                stream_error,
                extra={
                    "execution_id": getattr(ctx, "execution_id", None),
                    "openai_response_id": stream_error.get("openai_response_id"),
                    "response_status": stream_error.get("response_status"),
                },
            )
            yield evt.pipeline_interrupted(
                final_response=final_response,
                terminal_processors=terminal_processors,
                pipeline_state=ctx.get_pipeline_state(include_cache=False, include_context=False),
                metadata=final_metadata,
                reason=interrupted_reason,
                execution_id=getattr(ctx, "execution_id", None),
                turn_id=getattr(ctx, "turn_id", None),
            )
            return

        terminal_state = ctx.get_pipeline_state(include_cache=False, include_context=False)
        # The graph rebuilds its public state. Carry only the answering node's
        # frozen cut, never a later wake cursor or a previous node's input.
        last_pipeline = getattr(ctx, "_last_pipeline_state", None)
        if (
            state.last_executed_node_id
            and isinstance(last_pipeline, dict)
            and last_pipeline.get("node_id") == state.last_executed_node_id
        ):
            cut = capture_final_synthesis_input_cursor(
                last_pipeline, expected_execution_id=ctx.execution_id,
            )
            if cut is not None:
                terminal_state[FINAL_SYNTHESIS_INPUT_CURSOR_KEY] = cut

        yield evt.pipeline_end(
            final_response=final_response,
            terminal_processors=terminal_processors,
            pipeline_state=terminal_state,
            metadata=final_metadata,
            execution_id=getattr(ctx, "execution_id", None),
            turn_id=getattr(ctx, "turn_id", None),
        )
