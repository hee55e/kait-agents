"""Execution-time helpers for conversation stream orchestration."""

from .interrupted_persistence import (
    build_interrupted_fallback_terminal,
    extract_terminal_event_reason,
    has_renderable_interrupted_progress,
    has_visible_content,
    resolve_more_complete_stream_output,
    should_persist_interrupted,
)
from .interrupted_truth import (
    build_current_turn_truth_canonical_turn_transcript,
    build_interrupted_ai_metadata,
    build_interrupted_truth_canonical_turn_transcript,
    build_turn_truth_metadata,
)
from kait_os_main.core.common.interrupted_policy import (
    INTERRUPTED_REASON_POLICY_MATRIX,
    classify_interrupted_reason,
    derive_trigger_status_from_interrupted_reason,
    normalize_interrupted_reason,
    resolve_interrupted_reason_policy,
)
from kait_os_main.services.conversation.orchestrator_event_loop import iterate_processed_orchestrator_events
from .pipeline_end_state import build_pipeline_end_state
from .stream_recovery import (
    build_error_event_payload,
    build_user_facing_error_message,
    cleanup_request_context,
    is_token_error_message,
    persist_cancelled_stream_state,
    persist_failsafe_error_interaction,
    resolve_failsafe_target_session_id,
)
from .persistence_identity import resolve_ai_instance_name_for_persistence

__all__ = [
    "extract_terminal_event_reason",
    "should_persist_interrupted",
    "has_renderable_interrupted_progress",
    "has_visible_content",
    "resolve_more_complete_stream_output",
    "build_interrupted_fallback_terminal",
    "build_interrupted_ai_metadata",
    "build_turn_truth_metadata",
    "build_current_turn_truth_canonical_turn_transcript",
    "build_interrupted_truth_canonical_turn_transcript",
    "INTERRUPTED_REASON_POLICY_MATRIX",
    "normalize_interrupted_reason",
    "classify_interrupted_reason",
    "resolve_interrupted_reason_policy",
    "derive_trigger_status_from_interrupted_reason",
    "iterate_processed_orchestrator_events",
    "build_pipeline_end_state",
    "is_token_error_message",
    "build_user_facing_error_message",
    "build_error_event_payload",
    "resolve_failsafe_target_session_id",
    "persist_cancelled_stream_state",
    "persist_failsafe_error_interaction",
    "cleanup_request_context",
    "resolve_ai_instance_name_for_persistence",
]
