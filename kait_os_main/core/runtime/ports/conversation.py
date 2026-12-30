from __future__ import annotations

from typing import Any

from ._helpers import require_provider
from .keys import (
    CANONICAL_TURN_TRANSCRIPT_ASSISTANT_CONTENT_RESOLVER,
    CANONICAL_TURN_TRANSCRIPT_BUILDER,
    CANONICAL_TURN_TRANSCRIPT_NORMALIZER,
    CANONICAL_TURN_TRANSCRIPT_TERMINAL_CONTENT_RESOLVER,
    CANONICAL_TURN_TRANSCRIPT_UNRESOLVED_TOOL_IDS_COLLECTOR,
)


def build_canonical_turn_transcript(
    *,
    assistant_output: Any,
    cognitive_segments: list[dict[str, Any]] | None,
    existing_canonical_turn_transcript: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    provider = require_provider(CANONICAL_TURN_TRANSCRIPT_BUILDER)
    return provider(
        assistant_output=assistant_output,
        cognitive_segments=cognitive_segments,
        existing_canonical_turn_transcript=existing_canonical_turn_transcript,
    )


def normalize_canonical_turn_transcript(
    canonical_turn_transcript: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    provider = require_provider(CANONICAL_TURN_TRANSCRIPT_NORMALIZER)
    return provider(canonical_turn_transcript)


def collect_unresolved_tool_turn_ids(
    canonical_turn_transcript: list[dict[str, Any]] | None,
) -> list[str]:
    provider = require_provider(CANONICAL_TURN_TRANSCRIPT_UNRESOLVED_TOOL_IDS_COLLECTOR)
    return provider(canonical_turn_transcript)


def resolve_assistant_content_from_canonical_turn_transcript(
    *,
    canonical_turn_transcript: list[dict[str, Any]] | None,
    fallback_content: Any = None,
) -> Any:
    provider = require_provider(CANONICAL_TURN_TRANSCRIPT_ASSISTANT_CONTENT_RESOLVER)
    return provider(
        canonical_turn_transcript=canonical_turn_transcript,
        fallback_content=fallback_content,
    )


def resolve_terminal_final_response_from_canonical_turn_transcript(
    *,
    canonical_turn_transcript: list[dict[str, Any]] | None,
    fallback_content: Any = None,
) -> Any:
    provider = require_provider(CANONICAL_TURN_TRANSCRIPT_TERMINAL_CONTENT_RESOLVER)
    return provider(
        canonical_turn_transcript=canonical_turn_transcript,
        fallback_content=fallback_content,
    )
