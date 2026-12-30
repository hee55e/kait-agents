"""Stream parsing and result projection for external conversations."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from kait_os_main.core.common.content import UniversalContent, ensure_ucf, extract_text
from kait_os_main.core.common.persistable_processors import resolve_persistable_processors
from kait_os_main.core.common.terminal_finality import (
    is_graph_authorized_worker_wait_silent_close_event,
)
from kait_os_main.utils.sse_helper import sse
from kait_os_main.services.events.event_types import is_canonical_idle_terminal_event

from ..contracts.models import ExternalDeliveryOutcome, ExternalMessageResult
from ..execution.attachments import (
    extend_unique_attachments,
    extract_attachments_from_content,
    extract_attachments_from_event_data,
    extract_attachments_from_markdown,
)

_TOKEN_EVENT_TYPES = {"llm_token", "intermediate_token", "content", "content_chunk", "final_chunk"}
_FINAL_EVENT_TYPES = {"pipeline_end", "pipeline_complete", "final_response"}
_ATTACHMENT_EVENT_TYPES = {"ai_attachment", "tool_result", "tool_error"}
_FINAL_RESPONSE_EVENT_TYPES = _FINAL_EVENT_TYPES | {"pipeline_interrupted"}
_TERMINAL_EVENT_TYPES = _FINAL_EVENT_TYPES | {"pipeline_interrupted", "error"}
_GOAL_SILENT_CLOSE_METADATA_KEY = "goal_silent_close"
_GOAL_SILENT_CLOSE_EVENT_TYPES = _FINAL_RESPONSE_EVENT_TYPES | {"pipeline_status_update"}
_WORKER_WAIT_SILENT_CLOSE_EVENT_TYPES = _FINAL_EVENT_TYPES | {"pipeline_status_update"}


def _is_accepted_terminal_event(
    event_type: str,
    event_data: dict[str, Any],
) -> bool:
    return event_type in _TERMINAL_EVENT_TYPES or is_canonical_idle_terminal_event(
        event_type,
        event_data,
    )


@dataclass
class _StreamState:
    """Mutable stream aggregation state."""

    response_chunks: list[str] = field(default_factory=list)
    has_stream_tokens: bool = False
    final_response_content: UniversalContent = ""
    collected_attachments: list[dict[str, Any]] = field(default_factory=list)
    goal_silent_close: bool = False
    worker_wait_silent_close: bool = False
    terminal_event_type: str | None = None
    terminal_event_data: dict[str, Any] = field(default_factory=dict)
    declared_delivery_outcome: ExternalDeliveryOutcome | None = None


def _parse_stream_event(raw_event: Any) -> tuple[str, dict[str, Any]] | None:
    payload = raw_event.decode("utf-8") if isinstance(raw_event, bytes) else raw_event
    if not isinstance(payload, str):
        return None

    parsed = sse.parse_event_data(payload)
    if not isinstance(parsed, dict):
        return None

    event_type = parsed.get("event")
    if not isinstance(event_type, str):
        return None

    event_data = parsed.get("data")
    if not isinstance(event_data, dict):
        event_data = {}
    return event_type, event_data


def _event_has_intentional_goal_silent_close(
    event_type: str,
    event_data: dict[str, Any],
) -> bool:
    if event_type not in _GOAL_SILENT_CLOSE_EVENT_TYPES or not isinstance(event_data, dict):
        return False

    metadata_candidates: list[dict[str, Any]] = []
    event_metadata = event_data.get("metadata")
    if isinstance(event_metadata, dict):
        metadata_candidates.append(event_metadata)
    for processor in resolve_persistable_processors(event_data, dict_only=True):
        processor_metadata = processor.get("metadata")
        if isinstance(processor_metadata, dict):
            metadata_candidates.append(processor_metadata)

    return any(
        isinstance(metadata.get(_GOAL_SILENT_CLOSE_METADATA_KEY), dict)
        and metadata[_GOAL_SILENT_CLOSE_METADATA_KEY].get("intentional") is True
        for metadata in metadata_candidates
    )


def _event_has_verified_worker_wait_silent_close(
    event_type: str,
    event_data: dict[str, Any],
) -> bool:
    if event_type not in _WORKER_WAIT_SILENT_CLOSE_EVENT_TYPES:
        return False
    return is_graph_authorized_worker_wait_silent_close_event(event_type, event_data)


def _accumulate_stream_event(
    state: _StreamState,
    event_type: str,
    event_data: dict[str, Any],
) -> None:
    if _is_accepted_terminal_event(event_type, event_data):
        state.terminal_event_type = event_type
        state.terminal_event_data = dict(event_data)
        declared_outcome = _extract_declared_delivery_outcome(event_data)
        if declared_outcome is not None:
            state.declared_delivery_outcome = declared_outcome

    if _event_has_intentional_goal_silent_close(event_type, event_data):
        state.goal_silent_close = True

    if event_type in {"pipeline_interrupted", "error"}:
        state.worker_wait_silent_close = False

    if _event_has_verified_worker_wait_silent_close(event_type, event_data):
        state.worker_wait_silent_close = True

    if event_type in _TOKEN_EVENT_TYPES:
        _accumulate_token_event(state, event_type, event_data)
        return

    if event_type in _FINAL_RESPONSE_EVENT_TYPES or is_canonical_idle_terminal_event(
        event_type,
        event_data,
    ):
        _accumulate_final_event(state, event_data)
        return

    if event_type in _ATTACHMENT_EVENT_TYPES:
        extend_unique_attachments(
            state.collected_attachments,
            extract_attachments_from_event_data(event_data),
        )
        return

    if event_type == "error":
        message = event_data.get("message") or event_data.get("error")
        has_existing_stream_text = any(
            isinstance(chunk, str) and chunk.strip() for chunk in state.response_chunks
        )
        has_existing_final_text = bool(extract_text(state.final_response_content).strip())
        if message and not (has_existing_stream_text or has_existing_final_text):
            state.response_chunks = [f"[오류] {message}"]


def _extract_declared_delivery_outcome(
    event_data: dict[str, Any],
) -> ExternalDeliveryOutcome | None:
    metadata_candidates: list[dict[str, Any]] = [event_data]
    event_metadata = event_data.get("metadata")
    if isinstance(event_metadata, dict):
        metadata_candidates.append(event_metadata)
    for processor in resolve_persistable_processors(event_data, dict_only=True):
        processor_metadata = processor.get("metadata")
        if isinstance(processor_metadata, dict):
            metadata_candidates.append(processor_metadata)

    for metadata in reversed(metadata_candidates):
        declared = metadata.get("messenger_delivery_outcome")
        if isinstance(declared, dict):
            declared = declared.get("outcome")
        normalized = str(declared or "").strip().lower()
        if normalized == "complete":
            return "complete"
        if normalized == "partial":
            return "partial"
        if normalized == "timeout":
            return "timeout"
        if normalized == "failed":
            return "failed"
    return None


def _extract_terminal_reason(state: _StreamState) -> str:
    event_data = state.terminal_event_data if isinstance(state.terminal_event_data, dict) else {}
    metadata = event_data.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    stream_error = metadata.get("stream_error")
    stream_error = stream_error if isinstance(stream_error, dict) else {}
    for value in (
        event_data.get("reason"),
        event_data.get("interrupt_reason"),
        metadata.get("interrupt_reason"),
        stream_error.get("reason"),
    ):
        normalized = str(value or "").strip().lower()
        if normalized:
            return normalized
    return ""


def _has_coherent_partial_result(state: _StreamState) -> bool:
    final_response_text = extract_text(state.final_response_content).strip()
    return bool(final_response_text or state.collected_attachments)


def _resolve_external_delivery_outcome(
    state: _StreamState,
) -> tuple[ExternalDeliveryOutcome, bool, bool]:
    if state.declared_delivery_outcome is not None:
        if state.declared_delivery_outcome == "partial" and not _has_coherent_partial_result(state):
            return "timeout", True, False
        return state.declared_delivery_outcome, True, False
    if state.worker_wait_silent_close:
        return "partial", False, True
    if state.terminal_event_type in _FINAL_EVENT_TYPES:
        return "complete", True, False
    if is_canonical_idle_terminal_event(
        state.terminal_event_type or "",
        state.terminal_event_data,
    ):
        return "complete", True, False
    if state.terminal_event_type == "pipeline_interrupted":
        if _has_coherent_partial_result(state):
            return "partial", True, False
        reason = _extract_terminal_reason(state)
        if "timeout" in reason or "deadline" in reason:
            return "timeout", True, False
        return "failed", True, False
    if state.terminal_event_type == "error":
        return "failed", True, False
    if state.goal_silent_close:
        return "complete", True, False
    return "failed", True, False


def _accumulate_token_event(
    state: _StreamState,
    event_type: str,
    event_data: dict[str, Any],
) -> None:
    if event_type == "final_chunk" and state.has_stream_tokens:
        return

    token = _extract_token_text(event_data)
    if not token:
        return

    state.response_chunks.append(token)
    if event_type != "final_chunk":
        state.has_stream_tokens = True


def _accumulate_final_event(state: _StreamState, event_data: dict[str, Any]) -> None:
    final_response = event_data.get("final_response")
    if final_response in (None, ""):
        return

    state.final_response_content = ensure_ucf(final_response)
    state.response_chunks = [extract_text(state.final_response_content)]
    extend_unique_attachments(
        state.collected_attachments,
        extract_attachments_from_content(state.final_response_content),
    )


def _extract_token_text(data: dict[str, Any]) -> str:
    delta = data.get("delta")
    if isinstance(delta, dict):
        delta_text = delta.get("text")
        if delta.get("type") == "text" and delta_text:
            return str(delta_text)
        if delta_text:
            return str(delta_text)

    for key in ("content", "token", "text"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _build_external_message_result(
    *,
    state: _StreamState,
    session_id: UUID,
) -> ExternalMessageResult:
    full_response = "".join(state.response_chunks).strip()

    if not full_response:
        fallback_text = extract_text(state.final_response_content)
        if fallback_text:
            full_response = fallback_text

    if not full_response and not state.goal_silent_close and not state.worker_wait_silent_close:
        full_response = "[AI 응답 없음]"

    extend_unique_attachments(
        state.collected_attachments,
        extract_attachments_from_markdown(full_response),
    )

    resolved_content: UniversalContent = (
        state.final_response_content if state.final_response_content not in (None, "") else full_response
    )
    outcome, terminal, continuation_available = _resolve_external_delivery_outcome(state)
    return ExternalMessageResult(
        text=full_response,
        content=resolved_content,
        session_id=session_id,
        attachments=state.collected_attachments,
        outcome=outcome,
        terminal=terminal,
        continuation_available=continuation_available,
        terminal_event_observed=_is_accepted_terminal_event(
            state.terminal_event_type or "",
            state.terminal_event_data,
        ),
    )


def _build_timeout_recovery_result(
    *,
    state: _StreamState,
    session_id: UUID,
) -> ExternalMessageResult | None:
    # Raw token fragments can end mid-sentence and are not a coherent partial
    # delivery contract. Recover only an authoritative final snapshot or attachment.
    if not _has_coherent_partial_result(state):
        return None

    result = _build_external_message_result(state=state, session_id=session_id)
    result.outcome = "partial"
    result.terminal = True
    result.continuation_available = False
    result.terminal_event_observed = False
    return result


def _normalize_user_message(user_message: UniversalContent) -> UniversalContent:
    if user_message in (None, ""):
        return ""
    try:
        return ensure_ucf(user_message)
    except Exception:
        return str(user_message)
