"""Interrupted native-search retry protocol and bounded policy.

Executor owns ordered live observation, counter/message mutations and traces;
loop runner owns slot allocation. No runtime, cycle, retry task or DB is owned
here. Search may be repeated, unlike tools-disabled final-answer recovery.
"""
from __future__ import annotations

from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.schemas.message import Message


_NATIVE_WEB_SEARCH_INTERRUPTION_PROMPT = (
    "The previous provider turn was interrupted while native web_search calls were still in progress. "
    "Treat every interrupted search as incomplete and unusable. Start a fresh provider response, repeat only the "
    "necessary web searches, and then produce the final answer. Do not claim or reuse results from the interrupted searches."
)


_NATIVE_WEB_SEARCH_INTERRUPTION_RETRY_CONFIG_KEYS = (
    "native_web_search_interruption_retries",
    "max_native_web_search_interruption_retries",
)


_DEFAULT_NATIVE_WEB_SEARCH_INTERRUPTION_RETRIES = 1


def message_is_retry(message: object | None) -> bool:
    metadata = getattr(message, "metadata", None)
    return bool(
        isinstance(metadata, dict)
        and metadata.get("runtime_transition_reason")
        == RuntimeTransitionReason.NATIVE_WEB_SEARCH_INTERRUPTION_RETRY.value
    )


def message_attempt(message: object | None) -> int | None:
    metadata = getattr(message, "metadata", None)
    if not isinstance(metadata, dict):
        return None
    raw_attempt = metadata.get("interruption_attempt")
    try:
        attempt = int(raw_attempt)
    except (TypeError, ValueError):
        return None
    return attempt if attempt > 0 else None


def segment_is_interrupted_in_progress_web_search(segment: dict[str, object]) -> bool:
    if str(segment.get("type") or "").strip().lower() != "native_tool_call":
        return False
    if str(segment.get("tool_name") or "").strip().lower() != "web_search":
        return False
    tool_args = segment.get("tool_args") if isinstance(segment.get("tool_args"), dict) else {}
    progress = segment.get("progress") if isinstance(segment.get("progress"), dict) else {}
    original_status = str(tool_args.get("status") or progress.get("status") or "").strip().lower()
    result = segment.get("result") if isinstance(segment.get("result"), dict) else {}
    return bool(
        original_status == "in_progress"
        and segment.get("completed") is True
        and segment.get("isSuccess") is False
        and str(segment.get("status") or "").strip().lower() == "failed"
        and str(result.get("status") or "").strip().lower() == "failed"
    )


def resolve_retry_budget(processor_config: object) -> int:
    if not isinstance(processor_config, dict):
        return _DEFAULT_NATIVE_WEB_SEARCH_INTERRUPTION_RETRIES
    for key in _NATIVE_WEB_SEARCH_INTERRUPTION_RETRY_CONFIG_KEYS:
        if key not in processor_config:
            continue
        raw_value = processor_config.get(key)
        if isinstance(raw_value, bool):
            return _DEFAULT_NATIVE_WEB_SEARCH_INTERRUPTION_RETRIES if raw_value else 0
        try:
            return min(max(int(raw_value), 0), _DEFAULT_NATIVE_WEB_SEARCH_INTERRUPTION_RETRIES)
        except (TypeError, ValueError):
            return _DEFAULT_NATIVE_WEB_SEARCH_INTERRUPTION_RETRIES
    return _DEFAULT_NATIVE_WEB_SEARCH_INTERRUPTION_RETRIES


def build_retry_message(
    *,
    attempt: int,
    request_local_http_sse_requested: bool = False,
) -> Message:
    metadata = {
        "kait_runtime_internal": True,
        "exclude_from_final_context": True,
        "exclude_from_canonical_turn_transcript": True,
        "exclude_from_compaction_original_user_prompt": True,
        "runtime_transition_reason": RuntimeTransitionReason.NATIVE_WEB_SEARCH_INTERRUPTION_RETRY.value,
        "runtime_internal_kind": "native_web_search_interruption_retry",
        "interrupted_native_tool": "web_search",
        "interruption_attempt": attempt,
        "disable_previous_response_id": True,
    }
    if request_local_http_sse_requested:
        metadata["disable_codex_websocket_for_request"] = True
    return Message(
        role="user",
        content=[
            {
                "type": "text",
                "text": f"{_NATIVE_WEB_SEARCH_INTERRUPTION_PROMPT} Recovery attempt: {attempt}.",
            }
        ],
        metadata=metadata,
    )


def segment_delta_is_retry_candidate(segment_delta: list[dict[str, object]]) -> bool:
    if any(
        str(segment.get("type") or "").strip().lower() == "native_tool_result"
        for segment in segment_delta
    ):
        return False
    native_segments = [
        segment
        for segment in segment_delta
        if str(segment.get("type") or "").strip().lower() == "native_tool_call"
    ]
    return bool(
        native_segments
        and all(segment_is_interrupted_in_progress_web_search(segment) for segment in native_segments)
    )
