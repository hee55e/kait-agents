"""Terminal-output helpers for conversation flow."""

from .terminal_processors import (
    build_canonical_turn_transcript,
    build_persistable_processor_metadata,
    collect_unresolved_tool_turn_ids,
    extract_tool_calls_for_db,
    normalize_canonical_turn_transcript,
    resolve_assistant_content_from_canonical_turn_transcript,
    resolve_terminal_final_response_from_canonical_turn_transcript,
)
from .terminal_stream_flow import (
    derive_terminal_event_state,
    persist_terminal_event_outcome,
    should_emit_session_updated,
)

__all__ = [
    "build_canonical_turn_transcript",
    "build_persistable_processor_metadata",
    "collect_unresolved_tool_turn_ids",
    "extract_tool_calls_for_db",
    "derive_terminal_event_state",
    "persist_terminal_event_outcome",
    "normalize_canonical_turn_transcript",
    "resolve_assistant_content_from_canonical_turn_transcript",
    "resolve_terminal_final_response_from_canonical_turn_transcript",
    "should_emit_session_updated",
]
