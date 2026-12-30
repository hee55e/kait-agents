"""
Interrupt Manager - Handles interrupt event generation and management.
"""

import copy
import logging
from typing import Any

from kait_os_main.core.common.cognitive_segment import (
    materialize_cognitive_segments_from_metadata,
    with_materialized_cognitive_segments,
)
from kait_os_main.core.common.error_payload import extract_error_message
from kait_os_main.core.execution.durable_transition_contract import (
    transition_receipt_from_dict,
    transition_receipt_to_dict,
)
from kait_os_main.core.execution.graph_hitl_transition_contract import (
    GRAPH_HITL_ACTIONABLE_WAIT_TRANSITION_KIND,
    GRAPH_HITL_CHECKPOINT_PARTICIPANT_KIND,
    GRAPH_HITL_VALIDATED_RECEIPT_FIELD,
)

from ..events import event as evt
from ..execution_context import ExecutionContext
from .checkpoint_manager import CheckpointPersistenceError
from .context_keys import LAST_ERROR
from .finalizer import ExecutionFinalizer

logger = logging.getLogger(__name__)


class InterruptManager:
    """
    Manages interrupt event generation and handling logic extracted from GraphExecutor.
    """

    def __init__(self, finalizer: ExecutionFinalizer):
        self.finalizer = finalizer

    @staticmethod
    def _ctx_get_cache(ctx: Any, key: str, default: Any = None) -> Any:
        getter = getattr(ctx, "get_cache", None)
        if callable(getter):
            try:
                return getter(key, default)
            except TypeError:
                return getter(key)

        run_cache = getattr(ctx, "run_cache", None)
        if isinstance(run_cache, dict):
            return run_cache.get(key, default)
        return default

    def build_interrupted_event(
        self,
        ctx: ExecutionContext,
        last_executed_node_id: str | None,
        reason: str = "cancelled",
        *,
        error: BaseException | None = None,
    ) -> Any | None:
        """
        Build pipeline_interrupted event from current context.

        Called when execution is cancelled/errored to generate an event with partial progress.
        When the interrupt was caused by an exception, pass it as ``error`` so the persisted
        error_info keeps the actual cause instead of the bare reason literal.
        """
        if ctx is None:
            logger.warning("[InterruptManager] Cannot build interrupted event: no ctx available")
            return None

        try:
            # Build terminal processors (executed so far)
            terminal_processors = self.finalizer.build_terminal_processors(ctx)

            # Extract final response
            final_response = ""
            if last_executed_node_id:
                node_out = ctx.get_node_output(last_executed_node_id)
                if node_out is not None:
                    final_response = node_out

            if final_response is None or final_response == "":
                if terminal_processors:
                    final_response = terminal_processors[-1].get("output", "")
            final_metadata = copy.deepcopy(ctx.current_metadata) if ctx.current_metadata else {}
            last_error = self._ctx_get_cache(ctx, LAST_ERROR)
            if isinstance(last_error, dict) and last_error:
                final_metadata.setdefault("last_error", copy.deepcopy(last_error))
            segments_in_meta = materialize_cognitive_segments_from_metadata(final_metadata)
            if not (isinstance(segments_in_meta, list) and segments_in_meta):
                recovered_segments = self.finalizer.extract_cognitive_segments(terminal_processors)
                if recovered_segments:
                    final_metadata = with_materialized_cognitive_segments(
                        final_metadata,
                        fallback_segments=recovered_segments,
                    )

            logger.info(
                "[InterruptManager] Building interrupted event: reason=%s, terminals=%d, last_node=%s",
                reason,
                len(terminal_processors),
                last_executed_node_id,
            )

            return evt.pipeline_interrupted(
                final_response=final_response,
                terminal_processors=terminal_processors,
                pipeline_state=ctx.get_pipeline_state(include_cache=False, include_context=False),
                metadata=final_metadata,
                reason=reason,
                error_info=self._build_error_descriptor(error),
            )
        except Exception as e:
            logger.error("[InterruptManager] Failed to build interrupted event: %s", e)
            return None

    _ERROR_DESCRIPTOR_MESSAGE_MAX_CHARS = 500

    @classmethod
    def _build_error_descriptor(cls, error: BaseException | None) -> dict[str, Any] | None:
        if error is None:
            return None
        message = extract_error_message(error).strip()
        if len(message) > cls._ERROR_DESCRIPTOR_MESSAGE_MAX_CHARS:
            message = message[: cls._ERROR_DESCRIPTOR_MESSAGE_MAX_CHARS] + "…"
        descriptor: dict[str, Any] = {"error_type": type(error).__name__}
        if message:
            descriptor["message"] = message
        return descriptor



    def create_interrupt_requested_event(
        self,
        ctx: ExecutionContext,
        checkpoint_id: str,
        interrupt_info: dict[str, Any],
        source_node_id: str,
    ) -> Any:
        """
        Create interrupt_requested event.
        """
        if not isinstance(checkpoint_id, str) or not checkpoint_id.strip():
            raise CheckpointPersistenceError(
                "Cannot emit interrupt_requested without a persisted checkpoint"
            )
        raw_receipt = interrupt_info.get("durable_transition_receipt")
        try:
            receipt = transition_receipt_from_dict(raw_receipt)
        except (TypeError, ValueError) as exc:
            raise CheckpointPersistenceError(
                "Cannot emit interrupt_requested without a valid durable transition receipt"
            ) from exc
        validated_receipt = interrupt_info.get(GRAPH_HITL_VALIDATED_RECEIPT_FIELD)
        if not isinstance(validated_receipt, dict) or validated_receipt != raw_receipt:
            raise CheckpointPersistenceError(
                "Cannot emit interrupt_requested without commit-proven durable evidence"
            )

        expected_execution_id = str(getattr(ctx, "execution_id", "") or "").strip()
        expected_session_id = str(getattr(ctx, "session_id", "") or "").strip()
        expected_user_id = str(getattr(ctx, "user_id", "") or "").strip()
        expected_ai_instance_id = str(getattr(ctx, "ai_instance_id", "") or "").strip()
        expected_turn_id = str(getattr(ctx, "turn_id", "") or "").strip()
        expected_owner_pairs = (
            (expected_execution_id, receipt.execution_id, "execution"),
            (expected_session_id, receipt.session_id, "session"),
            (expected_user_id, receipt.user_id, "user"),
            (expected_ai_instance_id, receipt.ai_instance_id, "AI"),
            (expected_turn_id, receipt.turn_id, "turn"),
        )
        for expected, actual, label in expected_owner_pairs:
            if expected and expected != str(actual or "").strip():
                raise CheckpointPersistenceError(
                    f"Cannot emit interrupt_requested with a wrong-owner {label} receipt"
                )
        if receipt.transition_kind != GRAPH_HITL_ACTIONABLE_WAIT_TRANSITION_KIND:
            raise CheckpointPersistenceError(
                "Cannot emit interrupt_requested with the wrong durable transition kind"
            )
        if not any(
            ref.kind == GRAPH_HITL_CHECKPOINT_PARTICIPANT_KIND
            and ref.stable_id == checkpoint_id.strip()
            and ref.owner_scope == receipt.execution_id
            for ref in receipt.participant_refs
        ):
            raise CheckpointPersistenceError(
                "Cannot emit interrupt_requested without a checkpoint participant receipt"
            )
        receipt_dict = transition_receipt_to_dict(receipt)

        event = evt.interrupt_requested(
            checkpoint_id=checkpoint_id.strip(),
            source_node_id=source_node_id,
            continue_node_id=interrupt_info.get("continue_node_id"),
            reject_node_id=interrupt_info.get("reject_node_id"),
            interrupt_type=interrupt_info.get("interrupt_type", "approval"),
            message=interrupt_info.get("message", "계속 진행하시겠습니까?"),
            timeout_seconds=interrupt_info.get("timeout_seconds"),
            pending_output=interrupt_info.get("pending_output"),
            tool_name=interrupt_info.get("tool_name"),
            skeleton_args=interrupt_info.get("skeleton_args"),
            risk_level=interrupt_info.get("risk_level"),
            resume_token=interrupt_info.get("resume_token"),
            current_step=ctx.current_step,
            session_id=ctx.session_id,
            execution_id=ctx.execution_id,
            turn_id=getattr(ctx, "turn_id", None),
        )
        event.data["durable_transition_receipt"] = receipt_dict
        event.data["validation_status"] = "valid"
        event.data["journal_watermark"] = receipt.committed_seq
        return event
