"""Responses API streaming flow for OpenAI invocation."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
import warnings
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any, Mapping, cast
from urllib.parse import urlparse

from kait_os_main.core.common.enums import ChunkType
from kait_os_main.core.common.error_payload import (
    normalize_raw_error_snapshot,
    normalize_websocket_close_receipt,
)
from kait_os_main.core.common.observability import (
    emit_execution_trace,
    record_latency_probe,
    resolve_latency_threshold_ms,
)
from kait_os_main.core.common.token_usage import (
    USAGE_REPORTING_KEY,
    build_provider_tool_context_trace_from_request,
    build_usage_reporting_payload,
)
from kait_os_main.core.llm_direct.base import stream_lifetime
from kait_os_main.core.llm_direct.stream_admission import StreamAdmission
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps, to_json_compatible

from ....persistent_reasoning import (
    TIMING_ITEM_TYPES,
    background_wait_budget_seconds,
    build_deadline_expiry_retry_kwargs,
    build_timing_content_part,
    should_retry_persistent_deadline_expiry,
    summarize_timing_items,
)
from ..runtime import (
    prepare_media_request,
    resolve_openai_compatible_provider_name,
)
from ..runtime.provider_stream_retry_policy import (
    describe_retry_policy,
    extract_retry_after_seconds,
    resolve_api_retry_delay_seconds,
    resolve_api_retry_wall_clock_seconds,
    resolve_provider_api_retry_limit,
    resolve_transport_retry_limit,
)
from . import responses_image_materialization as image_materialization
from . import responses_stream_function_calls as function_calls
from . import responses_stream_reconciliation as reconciliation
from . import responses_stream_text as text_projection

logger = logging.getLogger(__name__)

_RESPONSE_RETRIEVE_TRANSPORT_RECOVERY_MAX_ATTEMPTS = 1200
_RESPONSE_RETRIEVE_TRANSPORT_RECOVERY_POLL_SECONDS = 0.5
_RESPONSE_RETRIEVE_PROVIDER_API_RECOVERY_MAX_ATTEMPTS = 1200
_RESPONSE_RETRIEVE_PROVIDER_API_RECOVERY_POLL_SECONDS = 0.5
_RESPONSE_RETRIEVE_RECOVERY_PROGRESS_ATTEMPT_INTERVAL = 20
# Retry budgets live in ..runtime.provider_stream_retry_policy so they stay
# configurable per provider instead of being literals on this hot path.
_PENDING_RESPONSE_STATUSES = {"in_progress", "queued"}
_COMPLETED_RESPONSE_STATUS = "completed"
# Provider SSE streams are drained ahead of KAIT's downstream event/journal/UI
# work, but the buffer must stay bounded because reasoning/tool payloads can be
# large when the local consumer stalls.
_RESPONSE_STREAM_DRAIN_QUEUE_MAXSIZE = 2048
# Argument growth can extend the idle window, never the absolute per-call cap.
_GENERIC_TOOL_CALL_ASSEMBLY_IDLE_SECONDS = 300.0
_GENERIC_TOOL_CALL_ASSEMBLY_TIMEOUT_SECONDS = 900.0

_SIMPLE_NATIVE_TOOL_EVENTS: dict[str, tuple[str, str, str]] = {
    "response.file_search_call.searching": ("native_tool_update", "file_search", "searching"),
    "response.attachment_search_call.searching": ("native_tool_update", "file_search", "searching"),
    "response.code_interpreter_call.interpreting": ("native_tool_update", "code_execution", "interpreting"),
    "response.image_generation_call.in_progress": ("native_tool_update", "image_generation", "in_progress"),
    "response.image_generation_call.generating": ("native_tool_update", "image_generation", "generating"),
}


@dataclass(slots=True)
class ResponsesStreamState:
    emitted_reasoning_snippets: set[str] = field(default_factory=set)
    streamed_text_parts: set[tuple[str, int]] = field(default_factory=set)
    streamed_text_by_part: dict[tuple[str, int], str] = field(default_factory=dict)
    streamed_refusal_parts: set[tuple[str, int]] = field(default_factory=set)
    streamed_annotations: list[dict[str, Any]] = field(default_factory=list)
    streamed_text: bool = False
    has_emitted_payload: bool = False
    emitted_payload_count: int = 0
    client_clock: Any = None
    admission: StreamAdmission | None = None
    did_retry_without_previous_response_id: bool = False
    did_retry_after_api_error: bool = False
    did_retry_after_transport_error: bool = False
    # Background mode stream resume: last observed provider event sequence_number.
    last_sequence_number: int | None = None
    background_stream_resume_count: int = 0
    # Persistent reasoning requests may run the full 24h deadline, so their
    # background resume/recovery budget is wall-clock bounded instead of the
    # ordinary short attempt cap. ``None`` keeps the existing short cap.
    background_wait_budget_seconds: float | None = None
    background_resume_started_at: float | None = None
    # Persistent reasoning: one bounded retry after a 400 that may be the
    # expired-deadline rejection (documented remedy: tool result followed by a
    # configuration_update item in the same input array).
    did_retry_after_deadline_expiry: bool = False
    api_retry_attempt_count: int = 0
    api_retry_attempt_count_by_reason: dict[str, int] = field(default_factory=dict)
    api_retry_window_started_at: float | None = None
    transport_retry_attempt_count: int = 0
    # Set by _retry_or_raise (sync) so the async stream loop can wait out the
    # backoff and surface one live retry notice before re-issuing the request.
    pending_retry_directive: dict[str, Any] | None = None
    active_transport: str | None = None
    response_id: str | None = None
    response_status: str | None = None
    final_response: Any | None = None
    # Some Codex terminals omit output already delivered in output_item.done.
    # Keep exact indexed items for this response only, not UI event projections.
    completed_output_items: dict[int, dict[str, Any]] = field(default_factory=dict)
    retry_provenance: list[dict[str, Any]] = field(default_factory=list)
    generic_function_call_activity_observed: bool = False
    generic_function_call_item_ids: set[str] = field(default_factory=set)
    generic_function_call_call_ids: set[str] = field(default_factory=set)
    generic_function_call_name_by_call_id: dict[str, str] = field(default_factory=dict)
    generic_function_call_call_id_by_item_id: dict[str, str] = field(default_factory=dict)
    generic_function_call_partial_arguments: dict[str, str] = field(default_factory=dict)
    pending_utf16_high_surrogate_by_channel: dict[str, str] = field(default_factory=dict)
    generic_function_call_partial_emit_lengths: dict[str, int] = field(default_factory=dict)
    surfaced_generic_tool_call_ids: set[str] = field(default_factory=set)
    surfaced_native_image_generation_item_ids: set[str] = field(default_factory=set)
    native_tool_activity_observed: bool = False
    surfaced_native_tool_event_signatures: dict[tuple[str, str, str], str] = field(default_factory=dict)
    final_native_tool_event_suppress_keys: set[tuple[str, str, str]] = field(default_factory=set)
    surfaced_reasoning_item_keys: dict[str, str] = field(default_factory=dict)
    # Visible summary parts, unlike lifecycle bookkeeping, advance only after a
    # nonempty delta survives extraction/UTF-16 assembly.
    surfaced_reasoning_summary_indices: dict[str, int] = field(default_factory=dict)
    last_visible_reasoning_item_key: str | None = None
    provider_event_count: int = 0
    text_delta_event_count: int = 0
    reasoning_event_count: int = 0
    last_upstream_event_type: str | None = None
    previous_upstream_event_type: str | None = None
    terminal_event_observed: bool = False
    terminal_event_type: str | None = None

    provider_error_event_observed: bool = False
    terminal_recovery_supported: bool | None = None
    terminal_recovery_skip_reason: str | None = None
    request_attempt: int = 0
    allow_previous_response_id: bool = False
    has_previous_response_id: bool = False
    previous_response_id_hash: str | None = None
    input_items: int | None = None
    request_input_type: str | None = None
    tool_count: int | None = None
    extra_body_tool_count: int | None = None
    requested_service_tier: str | None = None
    # Upstream diagnostic envelopes (quota windows / served routing) keyed by
    # provider event type.  Latest snapshot per stream state wins so a failure is
    # read against the attempt that actually failed.
    upstream_envelope_snapshots: dict[str, dict[str, Any]] = field(default_factory=dict)
    tool_context_trace: dict[str, Any] | None = None
    provider_transport_context: dict[str, Any] = field(default_factory=dict)
    provider_concurrency: dict[str, Any] | None = None
    # GPT-5.6 Multi-agent(beta): output_index/item_id별 agent 귀속과 message phase.
    # 명시적 commentary는 사용자 가시 content이고, 그 외 non-root 텍스트만 thinking으로 라우팅한다.
    agent_name_by_output_index: dict[int, str] = field(default_factory=dict)
    agent_name_by_item_id: dict[str, str] = field(default_factory=dict)
    message_phase_by_output_index: dict[int, str] = field(default_factory=dict)
    message_phase_by_item_id: dict[str, str] = field(default_factory=dict)

    # Some Responses streams omit message.phase on output_item.added and only
    # provide it on output_item.done. Non-root text must not be irreversibly
    # classified as thinking until that optional phase is finalized.
    pending_subagent_text_by_part: dict[tuple[str, int], str] = field(default_factory=dict)


def _provider_concurrency_trace_fields(state: ResponsesStreamState) -> dict[str, Any]:
    metadata = state.provider_concurrency
    if not isinstance(metadata, dict):
        return {}
    provider_queue_wait_ms = metadata.get("provider_queue_wait_ms")
    if provider_queue_wait_ms is None:
        queue_wait_seconds = metadata.get("queue_wait_seconds")
        if isinstance(queue_wait_seconds, (int, float)):
            provider_queue_wait_ms = round(max(0.0, float(queue_wait_seconds)) * 1000, 3)
    fields = {
        "lease_id": metadata.get("lease_id"),
        "provider_concurrency_key": metadata.get("key"),
        "provider_concurrency_limit": metadata.get("limit"),
        "provider_concurrency_queue_wait_seconds": metadata.get("queue_wait_seconds"),
        "provider_queue_wait_ms": provider_queue_wait_ms,
    }
    return {key: value for key, value in fields.items() if value is not None}


def _resolve_provider_base_url(provider: Any) -> str | None:
    config = getattr(provider, "config", None)
    nested_config = config.get("config") if isinstance(config, dict) and isinstance(config.get("config"), dict) else {}
    raw_base_url = (
        getattr(provider, "base_url", None)
        or getattr(provider, "_base_url", None)
        or (config.get("base_url") if isinstance(config, dict) else None)
        or nested_config.get("base_url")
        or getattr(getattr(provider, "client", None), "base_url", None)
    )
    if raw_base_url is None:
        return None
    text = str(raw_base_url).strip()
    return text or None


def _provider_base_url_host(provider: Any) -> str | None:
    raw_base_url = _resolve_provider_base_url(provider)
    if not raw_base_url:
        return None
    parsed = urlparse(raw_base_url if "://" in raw_base_url else f"https://{raw_base_url}")
    return (parsed.netloc or parsed.path or "").strip().lower() or None


_HTTP_SSE_TRANSPORT = "http_sse"
_DEFAULT_PROVIDER_STREAM_TRANSPORT = "provider_stream_transport"


def _provider_concurrency_trace_fields_factory(state: ResponsesStreamState):
    return lambda: _provider_concurrency_trace_fields(state)


def _hash_diagnostic_identifier(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if not normalized:
        return None
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]


def _request_diagnostic_counts(request_kwargs: dict[str, Any]) -> dict[str, Any]:
    request_input = request_kwargs.get("input")
    tools = request_kwargs.get("tools")
    extra_body = request_kwargs.get("extra_body")
    extra_body_tools = extra_body.get("tools") if isinstance(extra_body, dict) else None
    # A capacity-shaped provider error is only attributable when the tier we asked
    # for is on the record: a scarce premium/priority pool and a starved default
    # pool produce the same "overloaded" text.
    requested_service_tier = request_kwargs.get("service_tier")
    if requested_service_tier is None and isinstance(extra_body, dict):
        requested_service_tier = extra_body.get("service_tier")
    reasoning = request_kwargs.get("reasoning")
    return {
        "has_previous_response_id": "previous_response_id" in request_kwargs,
        "previous_response_id_hash": _hash_diagnostic_identifier(request_kwargs.get("previous_response_id")),
        "input_items": len(request_input) if isinstance(request_input, list) else None,
        "request_input_type": type(request_input).__name__ if request_input is not None else None,
        "tool_count": len(tools) if isinstance(tools, list) else None,
        "extra_body_tool_count": len(extra_body_tools) if isinstance(extra_body_tools, list) else None,
        "requested_service_tier": requested_service_tier if isinstance(requested_service_tier, str) else None,
        "reasoning_effort": reasoning.get("effort") if isinstance(reasoning, dict) else None,
    }


_UPSTREAM_DIAGNOSTIC_ENVELOPE_EVENT_TYPES = frozenset({"codex.rate_limits", "codex.response.metadata"})
_UPSTREAM_DIAGNOSTIC_ENVELOPE_MAX_CHARS = 4000
_UPSTREAM_DIAGNOSTIC_ENVELOPE_MAX_KEY_CHARS = 128
_UPSTREAM_DIAGNOSTIC_ENVELOPE_MAX_STRING_CHARS = 512


def _build_upstream_diagnostic_envelope(event: Any) -> dict[str, Any] | None:
    """Snapshot a small upstream diagnostic envelope event for failure attribution.

    ``codex.rate_limits`` and ``codex.response.metadata`` open every Codex stream
    and carry the only account/routing truth the backend volunteers: how full the
    quota windows are, and which tier actually served the request.  Without them a
    ``server_is_overloaded`` abort is unattributable — the provider's label is the
    entire evidence, so "real capacity shortage" and "our account was throttled"
    read identically.  Keep the snapshot bounded so a future payload growth cannot
    turn tracing into a log/memory problem.
    """

    try:
        snapshot = to_json_compatible(event)
        if not isinstance(snapshot, dict):
            return None
        serialized = safe_json_dumps(snapshot)
        if len(serialized) > _UPSTREAM_DIAGNOSTIC_ENVELOPE_MAX_CHARS:
            bounded: dict[str, Any] = {"envelope_truncated_from_chars": len(serialized)}
            for raw_key, raw_value in snapshot.items():
                if raw_value is not None and not isinstance(raw_value, (bool, int, float, str)):
                    continue
                key = str(raw_key)
                if len(key) > _UPSTREAM_DIAGNOSTIC_ENVELOPE_MAX_KEY_CHARS:
                    key = key[: _UPSTREAM_DIAGNOSTIC_ENVELOPE_MAX_KEY_CHARS - 3] + "..."
                value = raw_value
                if isinstance(value, str) and len(value) > _UPSTREAM_DIAGNOSTIC_ENVELOPE_MAX_STRING_CHARS:
                    value = value[: _UPSTREAM_DIAGNOSTIC_ENVELOPE_MAX_STRING_CHARS - 3] + "..."
                candidate = {**bounded, key: value}
                if len(safe_json_dumps(candidate)) <= _UPSTREAM_DIAGNOSTIC_ENVELOPE_MAX_CHARS:
                    bounded = candidate
            snapshot = bounded
        return snapshot
    except Exception:  # pragma: no cover - defensive, tracing must never raise
        logger.debug("[OpenAI Stream] Failed to snapshot upstream diagnostic envelope", exc_info=True)
        return None


def _tool_context_trace_has_applied_payload(trace: dict[str, Any] | None) -> bool:
    return isinstance(trace, dict) and bool(trace.get("applied"))


def _build_openai_responses_stream_tool_context_trace(
    provider: Any,
    request_kwargs: dict[str, Any],
    *,
    conversion_path: str,
) -> dict[str, Any]:
    return build_provider_tool_context_trace_from_request(
        provider=resolve_openai_compatible_provider_name(provider),
        provider_variant="openai_responses_stream",
        model_name=getattr(provider, "model", None),
        request_payload=request_kwargs,
        conversion_path=conversion_path,
    )


def _remember_request_diagnostics(
    state: ResponsesStreamState,
    *,
    request_kwargs: dict[str, Any],
    attempt: int,
    allow_previous_response_id: bool,
) -> dict[str, Any]:
    diagnostics = _request_diagnostic_counts(request_kwargs)
    # Diagnostic envelopes belong to one concrete provider request attempt.
    # Clear the prior attempt before create() so a pre-envelope failure cannot
    # inherit stale quota/routing evidence from an earlier retry.
    state.upstream_envelope_snapshots.clear()
    state.request_attempt = attempt
    state.allow_previous_response_id = bool(allow_previous_response_id)
    state.has_previous_response_id = bool(diagnostics.get("has_previous_response_id"))
    previous_response_id_hash = diagnostics.get("previous_response_id_hash")
    state.previous_response_id_hash = previous_response_id_hash if isinstance(previous_response_id_hash, str) else None
    input_items = diagnostics.get("input_items")
    state.input_items = input_items if isinstance(input_items, int) else None
    request_input_type = diagnostics.get("request_input_type")
    state.request_input_type = request_input_type if isinstance(request_input_type, str) else None
    tool_count = diagnostics.get("tool_count")
    state.tool_count = tool_count if isinstance(tool_count, int) else None
    extra_body_tool_count = diagnostics.get("extra_body_tool_count")
    state.extra_body_tool_count = extra_body_tool_count if isinstance(extra_body_tool_count, int) else None
    requested_service_tier = diagnostics.get("requested_service_tier")
    state.requested_service_tier = requested_service_tier if isinstance(requested_service_tier, str) else None
    return diagnostics


def _provider_responses_stream_transport_supported(provider: Any) -> bool:
    return callable(getattr(provider, "create_responses_stream_transport", None))


def _create_provider_responses_stream_transport(
    provider: Any,
    request_kwargs: dict[str, Any],
    state: ResponsesStreamState,
) -> Any | None:
    factory = getattr(provider, "create_responses_stream_transport", None)
    if not callable(factory):
        return None
    return factory(
        request_kwargs,
        stream_state=state,
        emit_trace=emit_execution_trace,
        trace_fields_factory=_provider_concurrency_trace_fields_factory(state),
    )


def _provider_stream_transport_name(transport: Any) -> str:
    raw_name = getattr(transport, "active_transport", None) or getattr(transport, "transport_name", None)
    if isinstance(raw_name, str) and raw_name.strip():
        return raw_name.strip()
    return _DEFAULT_PROVIDER_STREAM_TRANSPORT


def _provider_transport_label(provider: Any, state: ResponsesStreamState | None = None) -> str:
    resolver = getattr(provider, "resolve_responses_stream_transport_label", None)
    if callable(resolver):
        try:
            label = resolver(active_transport=state.active_transport if state is not None else None)
        except TypeError:
            label = resolver(state.active_transport if state is not None else None)
        if isinstance(label, str) and label.strip():
            return label.strip()
    if state is not None and state.active_transport and state.active_transport != _HTTP_SSE_TRANSPORT:
        return state.active_transport
    if _resolve_provider_base_url(provider):
        return "openai_compatible_custom_base_url"
    return "openai_responses_api"


def _mark_provider_stream_transport_cutoff(provider: Any, *, state: ResponsesStreamState, error: Exception) -> None:
    marker = getattr(provider, "mark_responses_stream_transport_cutoff", None)
    if not callable(marker):
        return
    try:
        marker(
            stream_state=state,
            error=error,
            emit_trace=emit_execution_trace,
            trace_fields_factory=_provider_concurrency_trace_fields_factory(state),
        )
    except Exception:
        logger.exception(
            "[OpenAI Stream] Provider stream transport cutoff hook failed; continuing with stream_error delivery"
        )

def _classify_stream_cutoff_fault_domain(*, error: Exception) -> tuple[str, str, list[str]]:
    error_type = type(error).__name__
    error_message = str(error)
    if _is_retryable_transport_error(error):
        evidence = [
            "provider stream iterator raised retryable transport error",
            f"error_type={error_type}",
        ]
        if error_message:
            evidence.append(f"error_message={error_message}")
        return "provider_or_network_transport", "provider_stream_transport_closed", evidence
    if _is_retryable_provider_api_error(error):
        evidence = [
            "provider stream raised retryable provider API error after response start",
            f"error_type={error_type}",
        ]
        if error_message:
            evidence.append(f"error_message={error_message}")
        return "provider_api", "provider_api_error_after_stream_start", evidence
    return "unknown", "unclassified_stream_error", [f"error_type={error_type}"]


def _build_stream_cutoff_debug_context(*, provider: Any, error: Exception, state: ResponsesStreamState) -> dict[str, Any]:
    fault_domain, cutoff_kind, evidence = _classify_stream_cutoff_fault_domain(error=error)
    context: dict[str, Any] = {
        "stream_cutoff_fault_domain": fault_domain,
        "stream_cutoff_kind": cutoff_kind,
        "stream_cutoff_evidence": evidence,
        "provider": _provider_name(provider),
        "model": getattr(provider, "model", None),
        "provider_transport": _provider_transport_label(provider, state),
        "provider_base_url_host": _provider_base_url_host(provider),
        "retry_decision": (
            "not_retried_after_user_visible_payload"
            if state.has_emitted_payload
            else "retry_allowed_before_user_visible_payload"
        ),
        "last_upstream_event": state.last_upstream_event_type,
        "terminal_event_observed": state.terminal_event_observed,
        "terminal_event_type": state.terminal_event_type,
    }
    if _has_retry_unsafe_stream_progress(state) and _looks_like_prompt_overflow_text(error):
        context.update(
            {
                "request_attempt": state.request_attempt,
                "allow_previous_response_id": state.allow_previous_response_id,
                "has_previous_response_id": state.has_previous_response_id,
                "previous_response_id_hash": state.previous_response_id_hash,
                "did_retry_without_previous_response_id": state.did_retry_without_previous_response_id,
                "input_items": state.input_items,
                "request_input_type": state.request_input_type,
                "tool_count": state.tool_count,
                "extra_body_tool_count": state.extra_body_tool_count,
                "previous_upstream_event": state.previous_upstream_event_type,
                "provider_event_count": state.provider_event_count,
                "text_delta_event_count": state.text_delta_event_count,
                "reasoning_event_count": state.reasoning_event_count,
            }
        )
    if state.active_transport and (
        state.active_transport != _HTTP_SSE_TRANSPORT
        or callable(getattr(provider, "resolve_responses_stream_transport_label", None))
    ):
        context["active_transport"] = state.active_transport
    if state.terminal_recovery_supported is False:
        context["same_response_recovery_blocked_reason"] = (
            state.terminal_recovery_skip_reason or "same_response_recovery_not_supported"
        )
    elif state.terminal_recovery_supported is True:
        context["same_response_recovery_blocked_reason"] = _resolve_same_response_recovery_result(state)
    if isinstance(state.provider_transport_context, dict):
        context.update({key: value for key, value in state.provider_transport_context.items() if value is not None})
    if isinstance(state.provider_concurrency, dict):
        context["provider_concurrency"] = _clone_json_dict(state.provider_concurrency)
        context.update(_provider_concurrency_trace_fields(state))
    if state.requested_service_tier:
        context["requested_service_tier"] = state.requested_service_tier
    if state.upstream_envelope_snapshots:
        context["upstream_envelope"] = _clone_json_dict(state.upstream_envelope_snapshots)
    return {key: value for key, value in context.items() if value is not None}


class _StreamAbortWithEvent(Exception):  # noqa: N818
    def __init__(self, event: dict[str, Any]):
        super().__init__(event.get("message") or event.get("error") or "stream aborted")
        self.event = event


class _ResponsesStreamEndedBeforeTerminalError(ConnectionError):  # noqa: N818
    """Synthetic transport error for streams that end without terminal lifecycle truth."""

    def __init__(self, state: ResponsesStreamState) -> None:
        response_id = state.response_id or "unknown"
        response_status = state.response_status or "unknown"
        last_event = state.last_upstream_event_type or "none"
        super().__init__(
            "OpenAI Responses stream ended before terminal response event "
            f"(response_id={response_id}, response_status={response_status}, last_event={last_event})"
        )


class _ResponsesStreamProviderError(RuntimeError):  # noqa: N818
    """Provider-authored Responses error surfaced before safe stream completion.

    Explicit ``response.error`` / ``error`` events are not assistant output.  When
    they arrive before any user-visible payload, they must propagate as a normal
    provider exception so Layer 1 overflow/retry policy can run instead of being
    swallowed as a metadata-only stream that later becomes
    ``NoFinalResponseTokenError``.
    """

    def __init__(
        self,
        message: str,
        *,
        provider_raw_error: Any = None,
        provider_raw_event: Any = None,
        code: str | None = None,
        param: str | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message or "OpenAI Responses provider error")
        self.provider_raw_error = provider_raw_error
        self.provider_raw_event = provider_raw_event
        if code:
            self.code = code
        if param:
            self.param = param
        if isinstance(status_code, int):
            self.status_code = status_code


def _clone_json_dict(value: dict[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], clone_json_value(value))


def _clone_json_dict_list(value: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], clone_json_value(value))


_RETRY_SAFE_PAYLOAD_TYPES = frozenset(
    {
        ChunkType.RESPONSE_METADATA.value,
        ChunkType.PROVIDER_RETRY.value,
    }
)


def _is_retry_unsafe_payload(payload: dict[str, Any]) -> bool:
    payload_type = payload.get("type") if isinstance(payload, dict) else None
    # Metadata-only and retry-notice events are replay-safe bookkeeping; they must
    # not consume the retry budget reserved for pre-output provider failures.
    return payload_type not in _RETRY_SAFE_PAYLOAD_TYPES


def _remember_emitted_payload(state: ResponsesStreamState, payload: dict[str, Any]) -> None:
    if not _is_retry_unsafe_payload(payload):
        return
    state.has_emitted_payload = True
    state.emitted_payload_count += 1


def _producer_observed_retry_unsafe_payload_count(state: ResponsesStreamState) -> int:
    """Count queued reasoning progress not yet observed by the outer consumer.

    Other retry-unsafe provider-event families already have producer-side state
    that the retry gate consults.  Reasoning uses item identity bookkeeping, so
    compare that state with the consumer-accounted payload count instead of
    mutating the public emission counter inside the fast-drain producer.
    """
    return len(state.surfaced_reasoning_item_keys)


def _effective_retry_unsafe_payload_count(state: ResponsesStreamState) -> int:
    return max(
        int(state.emitted_payload_count),
        _producer_observed_retry_unsafe_payload_count(state),
    )


def _has_retry_unsafe_stream_progress(state: ResponsesStreamState) -> bool:
    """Return true when provider events already exposed non-metadata progress.

    The fast-drain producer can observe a provider ``error`` immediately after
    yielding a content/tool payload but before the outer consumer has called
    ``_remember_emitted_payload``.  In that narrow window ``has_emitted_payload``
    is still false, so consult provider-event state as well before deciding that
    a provider error is safe to raise/recreate.
    """
    return bool(
        state.has_emitted_payload
        or state.streamed_text
        or state.streamed_text_parts
        or state.streamed_refusal_parts
        or state.surfaced_reasoning_item_keys
        or state.generic_function_call_activity_observed
        or state.surfaced_native_image_generation_item_ids
        or state.native_tool_activity_observed
        or state.surfaced_native_tool_event_signatures
        or state.surfaced_generic_tool_call_ids
    )


def _append_retry_provenance(
    state: ResponsesStreamState,
    *,
    stage: str,
    error: Exception,
    will_retry: bool,
) -> None:
    event = {
        "stage": stage,
        "error_type": type(error).__name__,
        "error": str(error),
        "provider_raw_error": normalize_raw_error_snapshot(error),
        "response_id": state.response_id,
        "response_status": state.response_status,
        "has_emitted_payload": state.has_emitted_payload,
        "emitted_payload_count": state.emitted_payload_count,
        # Backward-compatible alias. Historically this counted already-emitted
        # payloads that made retry unsafe, not actual retry attempts.
        "retry_unsafe_payload_count": state.emitted_payload_count,
        "will_retry": bool(will_retry),
    }
    state.retry_provenance.append(event)
    if len(state.retry_provenance) > 8:
        del state.retry_provenance[:-8]


def _should_finish_with_captured_final_response(*, error: Exception, state: ResponsesStreamState) -> bool:
    return (
        _has_completed_final_response(state)
        and _recoverable_stream_error_kind(error) is not None
    )


def _has_completed_final_response(state: ResponsesStreamState) -> bool:
    return (
        state.final_response is not None
        and str(state.response_status or "").strip().lower() == _COMPLETED_RESPONSE_STATUS
    )


def _stream_finished_without_terminal_response(state: ResponsesStreamState) -> bool:
    """Return True when the provider stream closed without terminal response authority.

    For Responses streaming, socket/SSE exhaustion is not a completion owner.
    A terminal response snapshot is required so downstream layers can distinguish
    completed output from pending/transport-cutoff state.
    """

    return state.final_response is None


def _recoverable_stream_error_kind(error: Exception) -> str | None:
    if _is_retryable_transport_error(error):
        return "transport error"
    if _is_retryable_provider_api_error(error):
        return "provider API error"
    return None


def _retrieve_recovery_attempt_budget(
    error_kind: str,
    *,
    wait_budget_seconds: float | None = None,
) -> tuple[int, float]:
    if error_kind == "provider API error":
        max_attempts = _RESPONSE_RETRIEVE_PROVIDER_API_RECOVERY_MAX_ATTEMPTS
        poll_seconds = _RESPONSE_RETRIEVE_PROVIDER_API_RECOVERY_POLL_SECONDS
    else:
        max_attempts = _RESPONSE_RETRIEVE_TRANSPORT_RECOVERY_MAX_ATTEMPTS
        poll_seconds = _RESPONSE_RETRIEVE_TRANSPORT_RECOVERY_POLL_SECONDS
    if wait_budget_seconds is not None and poll_seconds > 0:
        max_attempts = max(max_attempts, int(wait_budget_seconds / poll_seconds))
    return max_attempts, poll_seconds


def _retrieve_recovery_stage_prefix(error_kind: str) -> str:
    return "provider_api" if error_kind == "provider API error" else "transport"


def _supports_responses_retrieve_recovery(provider: Any) -> bool:
    capability = getattr(provider, "supports_responses_retrieve_recovery", None)
    if callable(capability):
        return bool(capability())
    if isinstance(capability, bool):
        return capability
    return True


_BACKGROUND_STREAM_RESUME_MAX_ATTEMPTS = 3
_BACKGROUND_STREAM_RESUME_RETRY_SECONDS = 2.0


async def _iter_resume_background_response_stream(
    provider: Any,
    state: ResponsesStreamState,
) -> AsyncGenerator[dict[str, Any], None]:
    """Resume an interrupted background response stream from the last sequence_number.

    Documented contract: a background response created with ``stream: true``
    (default ``soonest`` completion window) can be re-attached with
    ``responses.retrieve(response_id, stream=True, starting_after=cursor)``.

    Ordinary background requests keep the short attempt cap. Persistent
    reasoning requests may run the full 24h deadline, so they keep re-attaching
    until a terminal response arrives or the deadline budget is exhausted.
    """
    wait_budget_seconds = state.background_wait_budget_seconds
    while True:
        if wait_budget_seconds is None:
            if state.background_stream_resume_count >= _BACKGROUND_STREAM_RESUME_MAX_ATTEMPTS:
                return
        else:
            if state.background_resume_started_at is None:
                state.background_resume_started_at = time.monotonic()
            elif time.monotonic() - state.background_resume_started_at >= wait_budget_seconds:
                return

        response_id = str(state.response_id or "").strip()
        cursor = state.last_sequence_number
        if not response_id or cursor is None:
            return

        responses_client = getattr(getattr(provider, "client", None), "responses", None)
        retrieve = getattr(responses_client, "retrieve", None)
        if retrieve is None:
            return

        state.background_stream_resume_count += 1
        logger.warning(
            "[OpenAI Stream] Resuming background response stream: response_id=%s starting_after=%s attempt=%s",
            response_id,
            cursor,
            state.background_stream_resume_count,
        )
        resumed_stream = await retrieve(response_id, stream=True, starting_after=cursor)
        async with resumed_stream:
            async with stream_lifetime(
                aclosing(_iter_stream_events_fast_drained(provider, resumed_stream, state))
            ) as events:
                async for payload in events:
                    _remember_emitted_payload(state, payload)
                    yield payload
        if state.final_response is not None or state.terminal_event_observed:
            return
        if wait_budget_seconds is None:
            # Ordinary background requests keep the original attempt-capped
            # behaviour: each resume is one attempt, no extra wait loop.
            if state.background_stream_resume_count >= _BACKGROUND_STREAM_RESUME_MAX_ATTEMPTS:
                return
        else:
            await asyncio.sleep(_BACKGROUND_STREAM_RESUME_RETRY_SECONDS)


async def _iter_recover_final_response_after_retryable_stream_error(
    *,
    provider: Any,
    error: Exception,
    state: ResponsesStreamState,
) -> AsyncGenerator[dict[str, Any], None]:
    error_kind = _recoverable_stream_error_kind(error)
    if state.final_response is not None or error_kind is None:
        return

    response_id = str(state.response_id or "").strip()
    if not response_id:
        return

    if not _supports_responses_retrieve_recovery(provider):
        state.terminal_recovery_supported = False
        state.terminal_recovery_skip_reason = "provider_transport_does_not_support_responses_retrieve"
        logger.warning(
            "[OpenAI Stream] Skipping responses.retrieve recovery for provider transport that does not support direct retrieve: provider=%s response_id=%s response_status=%s",
            _provider_name(provider),
            response_id,
            state.response_status,
            extra={
                "openai_response_id": response_id,
                "response_status": state.response_status,
            },
        )
        return

    state.terminal_recovery_supported = True
    state.terminal_recovery_skip_reason = None

    responses_client = getattr(getattr(provider, "client", None), "responses", None)
    retrieve = getattr(responses_client, "retrieve", None)
    if retrieve is None:
        return

    max_attempts, poll_seconds = _retrieve_recovery_attempt_budget(
        error_kind, wait_budget_seconds=state.background_wait_budget_seconds
    )
    logger.warning(
        "[OpenAI Stream] Attempting responses.retrieve recovery after %s: response_id=%s response_status=%s emitted_payload_count=%s retry_provenance=%s",
        error_kind,
        response_id,
        state.response_status,
        state.emitted_payload_count,
        _clone_json_dict_list(state.retry_provenance),
        extra={
            "openai_response_id": response_id,
            "response_status": state.response_status,
        },
    )

    for attempt in range(1, max_attempts + 1):
        try:
            recovered_response = await retrieve(response_id, stream=False)
        except Exception as retrieve_error:
            logger.warning(
                "[OpenAI Stream] responses.retrieve recovery failed after %s: response_id=%s attempt=%s response_status=%s emitted_payload_count=%s error=%s",
                error_kind,
                response_id,
                attempt,
                state.response_status,
                state.emitted_payload_count,
                retrieve_error,
                extra={
                    "openai_response_id": response_id,
                    "response_status": state.response_status,
                },
            )
            if (
                attempt >= max_attempts
                or _recoverable_stream_error_kind(retrieve_error) is None
            ):
                return
            await asyncio.sleep(poll_seconds)
            continue

        recovered_status = provider._get_attr_or_item(recovered_response, "status")
        normalized_status = str(recovered_status or "").strip().lower()
        if normalized_status:
            state.response_status = normalized_status

        if normalized_status == _COMPLETED_RESPONSE_STATUS:
            state.final_response = recovered_response
            logger.warning(
                "[OpenAI Stream] Recovered completed response via responses.retrieve after %s: response_id=%s attempt=%s response_status=%s emitted_payload_count=%s",
                error_kind,
                response_id,
                attempt,
                state.response_status,
                state.emitted_payload_count,
                extra={
                    "openai_response_id": response_id,
                    "response_status": state.response_status,
                },
            )
            return

        if attempt >= max_attempts or normalized_status not in _PENDING_RESPONSE_STATUSES:
            if normalized_status in _PENDING_RESPONSE_STATUSES:
                _append_retry_provenance(
                    state,
                    stage=f"{_retrieve_recovery_stage_prefix(error_kind)}_retrieve_recovery_exhausted",
                    error=TimeoutError(
                        "responses.retrieve recovery remained "
                        f"{normalized_status or state.response_status or 'unknown'} "
                        f"after {attempt} attempts"
                    ),
                    will_retry=False,
                )
            logger.warning(
                "[OpenAI Stream] responses.retrieve recovery did not reach completed state after %s: response_id=%s attempt=%s status=%s emitted_payload_count=%s retry_provenance=%s",
                error_kind,
                response_id,
                attempt,
                normalized_status or state.response_status,
                state.emitted_payload_count,
                _clone_json_dict_list(state.retry_provenance),
                extra={
                    "openai_response_id": response_id,
                    "response_status": normalized_status or state.response_status,
                },
            )
            yield _build_response_metadata_event(provider, None, state=state)
            return

        if attempt % _RESPONSE_RETRIEVE_RECOVERY_PROGRESS_ATTEMPT_INTERVAL == 0:
            yield _build_response_metadata_event(provider, None, state=state)

        await asyncio.sleep(poll_seconds)


async def _try_recover_final_response_after_retryable_stream_error(
    *,
    provider: Any,
    error: Exception,
    state: ResponsesStreamState,
) -> bool:
    async for _ in _iter_recover_final_response_after_retryable_stream_error(
        provider=provider,
        error=error,
        state=state,
    ):
        pass
    return _has_completed_final_response(state)


async def _try_recover_final_response_after_transport_error(
    *,
    provider: Any,
    error: Exception,
    state: ResponsesStreamState,
) -> bool:
    return await _try_recover_final_response_after_retryable_stream_error(
        provider=provider,
        error=error,
        state=state,
    )


def _resolve_same_response_recovery_result(state: ResponsesStreamState) -> str:
    """Classify same-response recovery outcome for stream-error safety gates."""
    if state.terminal_recovery_supported is False:
        return "unsupported"
    if state.terminal_recovery_supported is True:
        stages = {
            str(item.get("stage") or "")
            for item in state.retry_provenance
            if isinstance(item, dict)
        }
        if any(stage.endswith("_retrieve_recovery_exhausted") for stage in stages):
            return "exhausted"
        return "failed"
    return "not_attempted"


def _provider_error_status_code(provider: Any, error_payload: Any, event: Any) -> int | None:
    for candidate in (
        provider._get_attr_or_item(error_payload, "status_code"),
        provider._get_attr_or_item(error_payload, "status"),
        provider._get_attr_or_item(event, "status_code"),
        provider._get_attr_or_item(event, "status"),
    ):
        if isinstance(candidate, int):
            return candidate
        if isinstance(candidate, str) and candidate.strip().isdigit():
            return int(candidate.strip())
    return None


def _looks_like_prompt_overflow_text(value: Any) -> bool:
    text = str(value or "").strip().lower()
    if not text:
        return False
    return (
        "context window" in text
        or "context length" in text
        or "maximum context" in text
        or "input is too large" in text
        or "input exceeds" in text
    )


def _build_provider_error_stream_error_event(
    *,
    provider: Any,
    event: Any,
    error_payload: Any,
    state: ResponsesStreamState,
) -> dict[str, Any]:
    message = provider._get_attr_or_item(error_payload, "message") or str(error_payload or event)
    error_message = str(message or "OpenAI Responses provider error").strip()
    emitted_payload_count = _effective_retry_unsafe_payload_count(state)
    has_user_visible_payload = _has_retry_unsafe_stream_progress(state)
    post_output_context_window_error = bool(
        has_user_visible_payload and _looks_like_prompt_overflow_text(error_message)
    )
    event_payload: dict[str, Any] = {
        "type": "stream_error",
        "error": error_message,
        "provider_raw_error": normalize_raw_error_snapshot(error_payload),
        "provider_raw_event": to_json_compatible(event),
        "partial_output_preserved": has_user_visible_payload,
        "chunks_received": emitted_payload_count,
        "emitted_payload_count": emitted_payload_count,
        "safe_to_non_stream_recreate": not has_user_visible_payload,
        # Preserve the provider's last lifecycle snapshot separately from the
        # independent stream error that actually ended this iterator.
        "response_lifecycle_terminal_event_observed": state.terminal_event_observed,
        "provider_error_event_observed": state.provider_error_event_observed,
        "stream_end_cause": "provider_error_event",
    }
    if post_output_context_window_error:
        event_payload["post_output_context_window_error"] = True
        event_payload["retry_blocked_reason"] = "post_output_payload_preserved"
    if _looks_like_prompt_overflow_text(error_message):
        event_payload["reason"] = "error_token_limit"
        event_payload["normalized_reason"] = "error_token_limit"
    if state.response_id:
        event_payload["openai_response_id"] = state.response_id
    if state.response_status:
        event_payload["response_status"] = state.response_status
    code = provider._get_attr_or_item(error_payload, "code")
    if isinstance(code, str) and code.strip():
        event_payload["provider_error_code"] = code.strip()
        event_payload.setdefault("code", code.strip())
    param = provider._get_attr_or_item(error_payload, "param")
    if isinstance(param, str) and param.strip():
        event_payload["param"] = param.strip()
    status_code = _provider_error_status_code(provider, error_payload, event)
    if isinstance(status_code, int):
        event_payload["status_code"] = status_code
    if state.retry_provenance:
        event_payload["retry_provenance"] = _clone_json_dict_list(state.retry_provenance)
    event_payload.update(_build_stream_cutoff_debug_context(provider=provider, error=RuntimeError(error_message), state=state))
    return event_payload


def _build_provider_error_exception_from_abort_event(event: dict[str, Any]) -> _ResponsesStreamProviderError:
    message = str(event.get("message") or event.get("error") or "OpenAI Responses provider error").strip()
    code = event.get("code") or event.get("provider_error_code")
    param = event.get("param")
    status_code = event.get("status_code")
    return _ResponsesStreamProviderError(
        message,
        provider_raw_error=event.get("provider_raw_error"),
        provider_raw_event=event.get("provider_raw_event"),
        code=code.strip() if isinstance(code, str) and code.strip() else None,
        param=param.strip() if isinstance(param, str) and param.strip() else None,
        status_code=status_code if isinstance(status_code, int) else None,
    )


def _abort_event_error_identity(event: Any) -> tuple[str | None, str | None, int | None]:
    """Pull (code, param, status_code) off an abort event for tracing only.

    Mirrors the extraction in ``_build_provider_error_exception_from_abort_event``
    but never raises: tracing must not be able to break the observed path.
    """

    if not isinstance(event, dict):
        return None, None, None
    try:
        code = event.get("code") or event.get("provider_error_code")
        param = event.get("param")
        status_code = event.get("status_code")
        return (
            code.strip() if isinstance(code, str) and code.strip() else None,
            param.strip() if isinstance(param, str) and param.strip() else None,
            status_code if isinstance(status_code, int) else None,
        )
    except Exception:  # pragma: no cover - defensive, tracing must never raise
        return None, None, None


def _apply_provider_error_reason_fields(event: dict[str, Any], error_message: str) -> None:
    if _looks_like_prompt_overflow_text(error_message):
        event["reason"] = "error_token_limit"
        event["normalized_reason"] = "error_token_limit"


def _build_transport_stream_error_event(*, provider: Any, error: Exception, state: ResponsesStreamState) -> dict[str, Any]:
    error_message = str(error).strip() or type(error).__name__
    emitted_payload_count = _effective_retry_unsafe_payload_count(state)
    has_user_visible_payload = _has_retry_unsafe_stream_progress(state)
    same_response_recovery_supported = state.terminal_recovery_supported
    same_response_recovery_attempted = same_response_recovery_supported is True
    same_response_recovery_result = _resolve_same_response_recovery_result(state)
    event: dict[str, Any] = {
        "type": "stream_error",
        "error": error_message,
        "provider_raw_error": normalize_raw_error_snapshot(error),
        "partial_output_preserved": has_user_visible_payload,
        "chunks_received": emitted_payload_count,
        "emitted_payload_count": emitted_payload_count,
        # Stream transport must never become the owner of response completion.
        # After any user-visible payload, blind non-stream create/retry can fork
        # the response or duplicate tool/native side effects; only same-response
        # recovery is safe.  These explicit gates let finalization/UI distinguish
        # unsupported/exhausted same-response recovery from an unsafe recreate.
        "same_response_recovery_supported": same_response_recovery_supported,
        "same_response_recovery_attempted": same_response_recovery_attempted,
        "same_response_recovery_result": same_response_recovery_result,
        "safe_to_non_stream_recreate": not has_user_visible_payload,
    }
    _apply_provider_error_reason_fields(event, error_message)
    if state.response_id:
        event["openai_response_id"] = state.response_id
    if state.response_status:
        event["response_status"] = state.response_status
    if state.retry_provenance:
        event["retry_provenance"] = _clone_json_dict_list(state.retry_provenance)
    if _tool_context_trace_has_applied_payload(state.tool_context_trace):
        event["tool_context_trace"] = _clone_json_dict(state.tool_context_trace)
    event.update(_build_stream_cutoff_debug_context(provider=provider, error=error, state=state))
    if state.terminal_recovery_supported is False:
        event["terminal_recovery_supported"] = False
    if state.terminal_recovery_skip_reason:
        event["terminal_recovery_skip_reason"] = state.terminal_recovery_skip_reason
    if state.generic_function_call_activity_observed:
        event["generic_function_call_activity_observed"] = True
        if state.generic_function_call_call_ids:
            event["generic_function_call_ids"] = sorted(state.generic_function_call_call_ids)
        event["generic_function_call_diagnostics"] = function_calls._build_generic_function_call_diagnostics(state)
    return normalize_websocket_close_receipt(event)


def _build_provider_api_retry_exhausted_stream_error_event(
    *,
    provider: Any,
    error: Exception,
    state: ResponsesStreamState,
    retry_reason: str,
    retry_reason_attempt_count: int,
    retry_limit: int,
    retry_elapsed_seconds: float,
    retry_projected_elapsed_seconds: float,
    retry_wall_clock_seconds: float,
    attempt_budget_exhausted: bool,
    wall_clock_budget_exhausted: bool,
) -> dict[str, Any]:
    """Build a durable pre-payload retry exhaustion receipt for safe upper-layer handling."""
    event = _build_transport_stream_error_event(provider=provider, error=error, state=state)
    raw_provider_error_code = str(getattr(error, "code", "") or "").strip() or None
    provider_error_code = "server_is_overloaded" if retry_reason == "overload" else raw_provider_error_code
    if attempt_budget_exhausted and wall_clock_budget_exhausted:
        exhaustion_reason = "attempt_and_wall_clock_budget"
    elif attempt_budget_exhausted:
        exhaustion_reason = "attempt_budget"
    else:
        exhaustion_reason = "wall_clock_budget"
    event.update(
        {
            "reason": "provider_api_retry_exhausted",
            "normalized_reason": "provider_api_retry_exhausted",
            "provider": _provider_name(provider),
            "provider_error_code": provider_error_code,
            "provider_retry_reason": retry_reason,
            "provider_retry_attempt_count": int(state.api_retry_attempt_count),
            "provider_retry_reason_attempt_count": int(retry_reason_attempt_count),
            "provider_retry_limit": int(retry_limit),
            "provider_retry_elapsed_seconds": round(retry_elapsed_seconds, 3),
            "provider_retry_projected_elapsed_seconds": round(retry_projected_elapsed_seconds, 3),
            "provider_retry_wall_clock_seconds": retry_wall_clock_seconds,
            "provider_retry_exhausted": True,
            "provider_retry_attempt_budget_exhausted": bool(attempt_budget_exhausted),
            "provider_retry_wall_clock_budget_exhausted": bool(wall_clock_budget_exhausted),
            "provider_retry_budget_exhaustion_reason": exhaustion_reason,
            "stream_cutoff_fault_domain": "provider_api",
            "stream_cutoff_kind": "provider_api_retry_exhausted_before_payload",
            "retry_decision": "retry_budget_exhausted_before_user_visible_payload",
            "partial_output_preserved": False,
            "chunks_received": 0,
            "emitted_payload_count": 0,
            "safe_to_non_stream_recreate": True,
        }
    )
    return {key: value for key, value in event.items() if value is not None}


def _provider_name(provider: Any) -> str:
    return resolve_openai_compatible_provider_name(provider)


def _normalized_provider_api_retry_reason(error: Exception) -> str | None:
    """Classify retryable provider faults into bounded policy buckets."""
    identity_parts = [
        str(error or ""),
        str(getattr(error, "code", "") or ""),
        str(getattr(error, "type", "") or ""),
        str(getattr(error, "error_type", "") or ""),
        str(getattr(error, "provider_raw_error", "") or ""),
        str(getattr(error, "provider_raw_event", "") or ""),
    ]
    identity = " ".join(identity_parts).lower()
    status_code = _extract_status_code_from_exception(error)

    if any(
        marker in identity
        for marker in (
            "server_overloaded",
            "server_is_overloaded",
            "servers are currently overloaded",
            "server is currently overloaded",
            "provider overloaded",
        )
    ) or ("please try again later" in identity and "overload" in identity):
        return "overload"

    if (
        isinstance(status_code, int)
        and status_code >= 500
        or any(
            marker in identity
            for marker in (
                "server_error",
                "internal_server_error",
                "upstream_server_error",
                "server encountered an error",
            )
        )
    ):
        return "server_error"

    if "an error occurred while processing your request" in identity:
        return "provider_api_error"
    if "help.openai.com" in identity and "request id" in identity:
        return "provider_api_error"
    return None


def _is_retryable_provider_api_error(error: Exception) -> bool:
    return _normalized_provider_api_retry_reason(error) is not None


def _extract_status_code_from_exception(error: Exception) -> int | None:
    """Best-effort status extraction for provider/transport exceptions.

    WebSocket libraries may raise `InvalidStatus` during handshake rejection.
    Current versions expose the status on a response object, while older or
    stringified variants only preserve text such as `server rejected WebSocket
    connection: HTTP 502`.  Treat 5xx handshake rejection as retryable transport
    so a provider-owned streaming transport can reconnect before any
    user-visible payload.
    """
    for candidate in (
        getattr(error, "status_code", None),
        getattr(error, "status", None),
    ):
        if isinstance(candidate, int):
            return candidate

    response = getattr(error, "response", None)
    for candidate in (
        getattr(response, "status_code", None),
        getattr(response, "status", None),
    ):
        if isinstance(candidate, int):
            return candidate

    match = re.search(r"\bhttp\s+(\d{3})\b", str(error or ""), re.IGNORECASE)
    if match:
        return int(match.group(1))
    return None


def _is_retryable_transport_error(error: Exception) -> bool:
    error_type = type(error).__name__.lower()
    error_text = f"{error_type}: {error}".lower()
    if error_type == "invalidstatus" and "websocket" in error_text:
        status_code = _extract_status_code_from_exception(error)
        if isinstance(status_code, int) and status_code >= 500:
            return True
    if error_type in {
        "remoteprotocolerror",
        "transporterror",
        "networkerror",
        "protocolerror",
        "connecterror",
        "readerror",
        "writeerror",
        "connectionerror",
        "connectionclosed",
        "connectionclosederror",
        "connectionclosedok",
        "websocketexception",
    }:
        return True
    return (
        "incomplete chunked read" in error_text
        or "peer closed connection" in error_text
        or "remote protocol error" in error_text
        or "server disconnected without sending a response" in error_text
        or "stream ended before terminal response event" in error_text
        or "responses stream ended before terminal response event" in error_text
        or "timed out during opening handshake" in error_text
        or "received 100" in error_text and "websocket" in error_text
    )


def _is_invalid_request_error(error: Exception) -> bool:
    status_code = getattr(error, "status_code", None)
    error_text = str(error or "").lower()
    if status_code == 400:
        return True
    return "invalid_request_error" in error_text


def _is_http_sse_transport(state: ResponsesStreamState) -> bool:
    return not (state.active_transport and state.active_transport != _HTTP_SSE_TRANSPORT)


def _transport_retry_limit_before_payload(provider: Any, state: ResponsesStreamState) -> int:
    return resolve_transport_retry_limit(provider, is_http_sse=_is_http_sse_transport(state))


async def _iter_provider_retry_interlude(
    state: ResponsesStreamState,
) -> AsyncGenerator[dict[str, Any], None]:
    """Emit one live retry notice, then wait out the resolved backoff.

    ``_retry_or_raise`` is synchronous, so it records the decision on the state
    and this async step performs the parts that need the event loop. The notice
    is emitted before sleeping so the surface shows the retry as it is scheduled
    rather than after the wait.
    """
    directive = state.pending_retry_directive
    state.pending_retry_directive = None
    if not directive:
        return

    yield {"type": ChunkType.PROVIDER_RETRY.value, **directive}

    delay_seconds = directive.get("delay_seconds")
    if isinstance(delay_seconds, (int, float)) and delay_seconds > 0:
        await asyncio.sleep(float(delay_seconds))


def _summarize_tool_for_debug(tool: Any, *, index: int) -> dict[str, Any]:
    if not isinstance(tool, dict):
        return {
            "index": index,
            "python_type": type(tool).__name__,
        }

    function_payload = tool.get("function")
    if not isinstance(function_payload, dict):
        function_payload = {}

    raw_name = tool.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raw_name = function_payload.get("name")
    normalized_name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else "<empty>"

    summary: dict[str, Any] = {
        "index": index,
        "type": str(tool.get("type") or "<missing>"),
        "name": normalized_name,
    }

    server_label = tool.get("server_label")
    if isinstance(server_label, str) and server_label.strip():
        summary["server_label"] = server_label.strip()

    execution = tool.get("execution")
    if isinstance(execution, str) and execution.strip():
        summary["execution"] = execution.strip()

    if isinstance(tool.get("defer_loading"), bool):
        summary["defer_loading"] = tool["defer_loading"]

    child_tools = tool.get("tools")
    if isinstance(child_tools, list):
        summary["tool_count"] = len(child_tools)

    return summary


def _summarize_tool_list_for_debug(tools: Any) -> list[dict[str, Any]]:
    if not isinstance(tools, list):
        return []
    return [_summarize_tool_for_debug(tool, index=index) for index, tool in enumerate(tools[:8])]


def _summarize_tool_type_counts_for_debug(tools: Any) -> dict[str, Any]:
    """Count every tool type in the full list, not just the first eight.

    The per-tool summary above is capped at eight entries, so a tool appended
    later (for example the hosted ``clock`` tool added by the persistent
    reasoning contract) is invisible in the log that is supposed to explain the
    rejected request. The counts keep that evidence available.
    """
    if not isinstance(tools, list):
        return {"total": 0, "types": {}}

    counts: dict[str, int] = {}
    for tool in tools:
        if isinstance(tool, dict):
            tool_type = str(tool.get("type") or "<missing>")
        else:
            tool_type = f"<{type(tool).__name__}>"
        counts[tool_type] = counts.get(tool_type, 0) + 1

    return {"total": len(tools), "types": counts}


def _log_invalid_request_context(provider: Any, *, request_kwargs: dict[str, Any], error: Exception) -> None:
    extra_body = request_kwargs.get("extra_body")
    request_tool_source = "tools"
    request_tools = request_kwargs.get("tools")
    if isinstance(extra_body, dict) and "tools" in extra_body:
        request_tool_source = "extra_body.tools"
        request_tools = extra_body.get("tools")

    native_tools: list[Any] = []
    try:
        native_tools = provider._build_native_tools_from_config()
    except Exception:
        native_tools = []

    bound_tools: list[Any] = []
    provider_config = getattr(provider, "config", None)
    if isinstance(provider_config, dict):
        maybe_bound_tools = provider_config.get("tools")
        if isinstance(maybe_bound_tools, list):
            bound_tools = maybe_bound_tools

    logger.error(
        "[OpenAI Stream] Invalid request before payload emission. model=%s request_tool_source=%s request_tool_counts=%s request_tools=%s native_tools=%s bound_tools=%s tool_choice=%s error=%s",
        getattr(provider, "model", None),
        request_tool_source,
        _summarize_tool_type_counts_for_debug(request_tools),
        _summarize_tool_list_for_debug(request_tools),
        _summarize_tool_list_for_debug(native_tools),
        _summarize_tool_list_for_debug(bound_tools),
        request_kwargs.get("tool_choice") or (extra_body.get("tool_choice") if isinstance(extra_body, dict) else None),
        error,
    )


@dataclass(slots=True)
class _ToolCallAssembly:
    started_at: float
    last_growth_at: float
    argument_chars: int = 0

    @property
    def cutoff(self) -> tuple[float, str]:
        total = self.started_at + _GENERIC_TOOL_CALL_ASSEMBLY_TIMEOUT_SECONDS
        idle = self.last_growth_at + _GENERIC_TOOL_CALL_ASSEMBLY_IDLE_SECONDS
        return (total, "total") if total <= idle else (idle, "idle")


def _track_tool_call_assembly(
    pending: dict[str, _ToolCallAssembly],
    state: ResponsesStreamState,
    payloads: list[dict[str, Any]],
    now: float,
) -> None:
    for payload in payloads:
        call_id = payload.get("id")
        if not isinstance(call_id, str):
            continue
        if payload.get("type") == "tool_call":
            pending.pop(call_id, None)
        elif payload.get("type") in {"tool_call_start", "tool_call_partial"}:
            if call_id not in pending and call_id not in state.surfaced_generic_tool_call_ids:
                pending[call_id] = _ToolCallAssembly(now, now)

    # The assembler accepts many small deltas before emitting one UI preview.
    # Observe its actual high-water mark, including a delta before any preview.
    if state.last_upstream_event_type in {"response.function_call_arguments.delta", "response.function_call_arguments.done"}:
        for call_id, arguments in state.generic_function_call_partial_arguments.items():
            if not arguments or call_id in state.surfaced_generic_tool_call_ids:
                continue
            clock = pending.get(call_id)
            if clock is None:
                pending[call_id] = _ToolCallAssembly(now, now, len(arguments))
            elif len(arguments) > clock.argument_chars:
                clock.argument_chars = len(arguments)
                clock.last_growth_at = now


async def _iter_stream_events_fast_drained(
    provider: Any,
    stream: Any,
    state: ResponsesStreamState,
) -> AsyncGenerator[dict[str, Any], None]:
    """Drain the provider stream into an ordered queue before slow consumers backpressure it.

    KAIT has substantial downstream work per payload (segment projection, journal
    writes, SSE delivery, live UI patches).  If provider reads are tied directly
    to that work, a slow local consumer can keep the upstream HTTP/SSE body
    unread long enough for proxies or the provider transport to close an
    otherwise healthy response before the terminal `response.completed` event is
    received.  This helper keeps provider-drain tempo independent while still
    yielding the exact same ordered payload sequence to callers.
    """
    sentinel = object()
    queue: asyncio.Queue[dict[str, Any] | BaseException | object] = asyncio.Queue(
        maxsize=_RESPONSE_STREAM_DRAIN_QUEUE_MAXSIZE
    )

    async def _put_with_backpressure_probe(item: dict[str, Any] | BaseException | object) -> None:
        queue_size_before = queue.qsize()
        started_at = time.perf_counter()
        await queue.put(item)
        duration_ms = (time.perf_counter() - started_at) * 1000
        notice_threshold_ms = resolve_latency_threshold_ms(
            "KAIT_OPENAI_STREAM_QUEUE_PUT_NOTICE_MS",
            50.0,
        )
        near_capacity = bool(
            _RESPONSE_STREAM_DRAIN_QUEUE_MAXSIZE > 0
            and queue_size_before >= int(_RESPONSE_STREAM_DRAIN_QUEUE_MAXSIZE * 0.8)
        )
        if duration_ms >= notice_threshold_ms or near_capacity:
            payload_type = "exception" if isinstance(item, BaseException) else getattr(item, "get", lambda *_: None)("type")
            record_latency_probe(
                logger,
                phase="openai_stream_queue_backpressure",
                operation="responses_stream_drain",
                duration_ms=duration_ms,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_OPENAI_STREAM_QUEUE_PUT_WARNING_MS",
                    250.0,
                ),
                notice_threshold_ms=notice_threshold_ms,
                extra_fields={
                    **_provider_concurrency_trace_fields(state),
                    "provider": resolve_openai_compatible_provider_name(provider),
                    "queue_size_before": queue_size_before,
                    "queue_maxsize": _RESPONSE_STREAM_DRAIN_QUEUE_MAXSIZE,
                    "payload_type": str(payload_type or "unknown"),
                    "near_capacity": near_capacity,
                },
            )

    async def _producer() -> None:
        loop = asyncio.get_running_loop()
        pending: dict[str, _ToolCallAssembly] = {}
        assembly_timeout = asyncio.timeout(None)
        try:
            async with assembly_timeout:
                async for event in stream:
                    # Buffered transports need not yield to the timer before the next event.
                    now = loop.time()
                    cutoff = assembly_timeout.when()
                    if cutoff is not None and now >= cutoff:
                        break
                    payloads = await _events_from_stream_event(provider, event, state)
                    _track_tool_call_assembly(pending, state, payloads, now)
                    next_cutoff = min((clock.cutoff[0] for clock in pending.values()), default=None)
                    if next_cutoff != cutoff:
                        assembly_timeout.reschedule(next_cutoff)
                    for payload in payloads:
                        await _put_with_backpressure_probe(payload)
                else:
                    await _put_with_backpressure_probe(sentinel)
                    return
        except TimeoutError as exc:
            if not assembly_timeout.expired():
                await _put_with_backpressure_probe(exc)
                return
        except Exception as exc:
            await _put_with_backpressure_probe(exc)
            return

        call_id, clock = min(pending.items(), key=lambda item: item[1].cutoff[0])
        _, timeout_kind = clock.cutoff
        now = loop.time()
        reason = "tool_call_assembly_timeout"
        if timeout_kind == "idle":
            detail = f"No growth in tool arguments for {_GENERIC_TOOL_CALL_ASSEMBLY_IDLE_SECONDS:g}s."
        else:
            detail = f"Tool call preparation reached KAIT's {_GENERIC_TOOL_CALL_ASSEMBLY_TIMEOUT_SECONDS:g}s total limit."
        error = RuntimeError(f"{detail} The unfinished call was not run.")
        event = _build_transport_stream_error_event(provider=provider, error=error, state=state)
        event.update(
            reason=reason,
            stream_cutoff_fault_domain="local_runtime",
            stream_cutoff_kind=reason,
            stream_cutoff_evidence=[detail],
            tool_call_assembly={
                "call_id": call_id,
                "timeout_kind": timeout_kind,
                "elapsed_seconds": round(now - clock.started_at, 3),
                "idle_seconds": round(now - clock.last_growth_at, 3),
                "argument_chars": clock.argument_chars,
            },
            transport_failure_reason=reason,
            transport_retryable=False,
            safe_to_non_stream_recreate=False,
            retry_decision="not_retried_non_retryable_transport_error",
        )
        await _put_with_backpressure_probe(_StreamAbortWithEvent(event))

    producer = asyncio.create_task(_producer())
    try:
        while True:
            item = await queue.get()
            if item is sentinel:
                break
            if isinstance(item, BaseException):
                raise item
            yield cast(dict[str, Any], item)
    finally:
        if not producer.done():
            producer.cancel()
            try:
                await producer
            except asyncio.CancelledError:
                pass


async def prepare_initial_response_round(provider, stream_kwargs, source_messages):
    """Shared by delivery and local-only envelope evaluation on opted-in transports."""
    # Local provenance only, never SDK kwargs or diagnostic state. Raw input
    # overrides and follow-up rounds have no one-to-one source contract.
    extra = stream_kwargs.get("extra_body")
    if "input" in stream_kwargs or (extra is not None and (not isinstance(extra, dict) or "input" in extra)):
        source_messages = None
    # Prepare once on the request copy; all stream retries reuse it.
    suppress_tools = stream_kwargs.get("_suppress_media_tools") is True
    # The sampler attaches receipts only to this invocation's detached list.
    # Do not put them into API parameters, provider config or canonical history.
    if source_messages:
        source_messages = list(source_messages)
    video = await prepare_media_request(provider, stream_kwargs, replay_sources=source_messages)
    # Media admission consumes its copy of this policy, not the clock's.
    if suppress_tools and callable(getattr(provider, "create_client_clock", None)):
        stream_kwargs["_suppress_media_tools"] = True
    active_request_kwargs = provider._prepare_responses_kwargs(
        stream_kwargs,
        allow_previous_response_id=True,
    )
    if video and not video.start(active_request_kwargs):
        video = None
    clock_factory = getattr(provider, "create_client_clock", None)
    clock = clock_factory(stream_kwargs, active_request_kwargs) if callable(clock_factory) else None
    return active_request_kwargs, source_messages, video, clock


async def stream_responses_api(
    provider: Any,
    stream_kwargs: dict[str, Any],
    *,
    provider_concurrency: Mapping[str, Any] | None = None,
    source_messages: list[Any] | None = None,
    admission: StreamAdmission | None = None,
) -> AsyncGenerator[dict[str, Any], None]:
    logger.debug("[OpenAI astream] Using Responses API stream for %s", provider.model)
    active_request_kwargs, source_messages, video, clock = await prepare_initial_response_round(
        provider, stream_kwargs, source_messages,
    )
    continuing = False
    while True:
        if continuing:
            restore = getattr(provider, "restore_round_transport_policy", None)
            if callable(restore):
                restore(stream_kwargs, active_request_kwargs)
        state = ResponsesStreamState(
            provider_concurrency=dict(provider_concurrency) if isinstance(provider_concurrency, Mapping) else None,
            has_emitted_payload=continuing,
            admission=admission if not continuing else None,
            native_tool_activity_observed=continuing,
            client_clock=clock,
            background_wait_budget_seconds=background_wait_budget_seconds(active_request_kwargs),
        )
        async with aclosing(_stream_response_round(
            provider, stream_kwargs, active_request_kwargs, state,
            source_messages=None if continuing else source_messages,
        )) as events:
            async for payload in events:
                yield payload
        if state.final_response is None and not state.terminal_event_observed:
            return
        if state.final_response is None:
            break
        if clock is not None:
            follow, terminal = clock.advance(active_request_kwargs, state.final_response)
        elif video:
            follow, terminal = await video.advance(active_request_kwargs, state.final_response)
        else:
            break
        if follow is None:
            state.final_response = terminal
            break
        active_request_kwargs = follow
        continuing = True
    async for payload in _emit_final_response_events(provider, state):
        _remember_emitted_payload(state, payload)
        yield payload


async def _stream_response_round(
    provider: Any, stream_kwargs: dict[str, Any], active_request_kwargs: dict[str, Any], state: ResponsesStreamState,
    *, source_messages: list[Any] | None = None,
) -> AsyncGenerator[dict[str, Any], None]:
    allow_previous_response_id = "previous_response_id" in active_request_kwargs
    stream_started = time.perf_counter()
    attempt = 0
    while True:
        attempt += 1
        attempt_started = time.perf_counter()
        state.tool_context_trace = _build_openai_responses_stream_tool_context_trace(
            provider,
            active_request_kwargs,
            conversion_path=(
                "openai.responses.create.kwargs.stream.retry_without_previous_response_id"
                if state.did_retry_without_previous_response_id
                else "openai.responses.create.kwargs.stream"
            ),
        )
        request_diagnostics = _remember_request_diagnostics(
            state,
            request_kwargs=active_request_kwargs,
            attempt=attempt,
            allow_previous_response_id=allow_previous_response_id,
        )
        emit_execution_trace(
            "provider.openai.responses_stream.create_started",
            **_provider_concurrency_trace_fields(state),
            provider=_provider_name(provider),
            model=getattr(provider, "model", None),
            attempt=attempt,
            allow_previous_response_id=allow_previous_response_id,
            did_retry_without_previous_response_id=state.did_retry_without_previous_response_id,
            tool_assembly_idle_seconds=_GENERIC_TOOL_CALL_ASSEMBLY_IDLE_SECONDS,
            tool_assembly_total_seconds=_GENERIC_TOOL_CALL_ASSEMBLY_TIMEOUT_SECONDS,
            **request_diagnostics,
        )
        try:
            provider_stream_transport = _create_provider_responses_stream_transport(provider, active_request_kwargs, state)
            if provider_stream_transport is not None:
                if source_messages:
                    bind_sources = getattr(provider_stream_transport, "bind_request_sources", None)
                    extra = active_request_kwargs.get("extra_body")
                    if callable(bind_sources) and (extra is None or isinstance(extra, dict) and "input" not in extra):
                        bind_sources(source_messages)
                state.active_transport = _provider_stream_transport_name(provider_stream_transport)
                if (state.admission is not None
                        and getattr(provider_stream_transport, 'supports_local_admission', None) is not True):
                    await state.admission.start()
                async with stream_lifetime(provider_stream_transport) as stream:
                    async with stream_lifetime(aclosing(_iter_stream_events_fast_drained(provider, stream, state))) as events:
                        async for payload in events:
                            _remember_emitted_payload(state, payload)
                            yield payload
            else:
                state.active_transport = _HTTP_SSE_TRANSPORT
                if state.admission is not None:
                    await state.admission.start()
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    stream = await provider.client.responses.create(stream=True, **active_request_kwargs)
                    emit_execution_trace(
                        "provider.openai.responses_stream.create_returned",
                        **_provider_concurrency_trace_fields(state),
                        provider=_provider_name(provider),
                        model=getattr(provider, "model", None),
                        attempt=attempt,
                        duration_ms=int((time.perf_counter() - attempt_started) * 1000),
                    )
                    async with stream:
                        async with stream_lifetime(aclosing(_iter_stream_events_fast_drained(provider, stream, state))) as events:
                            async for payload in events:
                                _remember_emitted_payload(state, payload)
                                yield payload
            emit_execution_trace(
                "provider.openai.responses_stream.iteration_completed",
                **_provider_concurrency_trace_fields(state),
                provider=_provider_name(provider),
                model=getattr(provider, "model", None),
                attempt=attempt,
                response_id=state.response_id,
                response_status=state.response_status,
                provider_event_count=state.provider_event_count,
                text_delta_event_count=state.text_delta_event_count,
                reasoning_event_count=state.reasoning_event_count,
                emitted_payload_count=state.emitted_payload_count,
                duration_ms=int((time.perf_counter() - attempt_started) * 1000),
            )
            if _stream_finished_without_terminal_response(state):
                if active_request_kwargs.get("background") is True:
                    async for resumed_payload in _iter_resume_background_response_stream(provider, state):
                        _remember_emitted_payload(state, resumed_payload)
                        yield resumed_payload
                    if state.final_response is not None:
                        break
                terminal_error = _ResponsesStreamEndedBeforeTerminalError(state)
                emit_execution_trace(
                    "provider.openai.responses_stream.ended_without_terminal_response",
                    **_provider_concurrency_trace_fields(state),
                    status="warning",
                    provider=_provider_name(provider),
                    model=getattr(provider, "model", None),
                    attempt=attempt,
                    response_id=state.response_id,
                    response_status=state.response_status,
                    has_emitted_payload=state.has_emitted_payload,
                    emitted_payload_count=state.emitted_payload_count,
                    provider_event_count=state.provider_event_count,
                    last_upstream_event=state.last_upstream_event_type,
                    terminal_event_observed=state.terminal_event_observed,
                    terminal_event_type=state.terminal_event_type,
                    error_type=type(terminal_error).__name__,
                    error_message=str(terminal_error),
                    duration_ms=int((time.perf_counter() - stream_started) * 1000),
                )
                if state.has_emitted_payload:
                    _append_retry_provenance(
                        state,
                        stage="transport_stream_ended_before_terminal_after_payload",
                        error=terminal_error,
                        will_retry=False,
                    )
                    stream_error_event = _build_transport_stream_error_event(
                        provider=provider,
                        error=terminal_error,
                        state=state,
                    )
                    _remember_emitted_payload(state, stream_error_event)
                    yield stream_error_event
                    return

                try:
                    active_request_kwargs = _retry_or_raise(
                        provider,
                        error=terminal_error,
                        state=state,
                        allow_previous_response_id=allow_previous_response_id,
                        active_request_kwargs=active_request_kwargs,
                        stream_kwargs=stream_kwargs,
                    )
                except _StreamAbortWithEvent as abort:
                    _remember_emitted_payload(state, abort.event)
                    yield abort.event
                    return
                except Exception as final_error:
                    _append_retry_provenance(
                        state,
                        stage="transport_stream_ended_before_terminal_exhausted",
                        error=final_error,
                        will_retry=False,
                    )
                    stream_error_event = _build_transport_stream_error_event(
                        provider=provider,
                        error=final_error,
                        state=state,
                    )
                    _remember_emitted_payload(state, stream_error_event)
                    yield stream_error_event
                    return
                async for retry_payload in _iter_provider_retry_interlude(state):
                    _remember_emitted_payload(state, retry_payload)
                    yield retry_payload
                continue
            break
        except _StreamAbortWithEvent as abort:
            # The provider's own error code/status decide whether an abort is a
            # retryable overload or a terminal request fault. They already reach
            # the exception via _build_provider_error_exception_from_abort_event;
            # emitting them here is what makes the distinction measurable.
            abort_error_code, abort_error_param, abort_error_status = _abort_event_error_identity(abort.event)
            emit_execution_trace(
                "provider.openai.responses_stream.abort_event",
                **_provider_concurrency_trace_fields(state),
                status="warning",
                provider=_provider_name(provider),
                model=getattr(provider, "model", None),
                attempt=attempt,
                response_id=state.response_id,
                response_status=state.response_status,
                abort_event_type=abort.event.get("type"),
                tool_call_assembly=abort.event.get("tool_call_assembly"),
                error_message=str(abort),
                provider_error_code=abort_error_code,
                provider_error_param=abort_error_param,
                provider_error_status_code=abort_error_status,
                provider_event_count=state.provider_event_count,
                emitted_payload_count=state.emitted_payload_count,
                api_retry_attempt_count=state.api_retry_attempt_count,
                requested_service_tier=state.requested_service_tier,
                upstream_envelope=_clone_json_dict(state.upstream_envelope_snapshots) or None,
                retry_policy=describe_retry_policy(
                    provider,
                    is_http_sse=_is_http_sse_transport(state),
                ),
                duration_ms=int((time.perf_counter() - stream_started) * 1000),
            )
            if (
                not _has_retry_unsafe_stream_progress(state)
                and isinstance(abort.event, dict)
                and abort.event.get("type") == "error"
            ):
                provider_error = _build_provider_error_exception_from_abort_event(abort.event)
                try:
                    active_request_kwargs = _retry_or_raise(
                        provider,
                        error=provider_error,
                        state=state,
                        allow_previous_response_id=allow_previous_response_id,
                        active_request_kwargs=active_request_kwargs,
                        stream_kwargs=stream_kwargs,
                    )
                except _StreamAbortWithEvent as final_abort:
                    _remember_emitted_payload(state, final_abort.event)
                    yield final_abort.event
                    return
                except Exception as final_error:
                    raise final_error from abort
                async for retry_payload in _iter_provider_retry_interlude(state):
                    _remember_emitted_payload(state, retry_payload)
                    yield retry_payload
                continue
            _remember_emitted_payload(state, abort.event)
            yield abort.event
            return
        except Exception as error:
            emit_execution_trace(
                "provider.openai.responses_stream.exception",
                **_provider_concurrency_trace_fields(state),
                status="error",
                provider=_provider_name(provider),
                model=getattr(provider, "model", None),
                attempt=attempt,
                response_id=state.response_id,
                response_status=state.response_status,
                recoverable_kind=_recoverable_stream_error_kind(error),
                has_emitted_payload=state.has_emitted_payload,
                emitted_payload_count=state.emitted_payload_count,
                provider_event_count=state.provider_event_count,
                last_upstream_event=state.last_upstream_event_type,
                terminal_event_observed=state.terminal_event_observed,
                terminal_event_type=state.terminal_event_type,
                provider_transport_context=_clone_json_dict(state.provider_transport_context) if state.provider_transport_context else None,
                error_type=type(error).__name__,
                error_message=str(error),
                duration_ms=int((time.perf_counter() - stream_started) * 1000),
            )
            if _should_finish_with_captured_final_response(error=error, state=state):
                logger.warning(
                    "[OpenAI Stream] Stream ended after captured completed response; completing from final response snapshot"
                )
                break
            if (
                active_request_kwargs.get("background") is True
                and state.final_response is None
                and _recoverable_stream_error_kind(error) is not None
            ):
                async for resumed_payload in _iter_resume_background_response_stream(provider, state):
                    _remember_emitted_payload(state, resumed_payload)
                    yield resumed_payload
                if state.final_response is not None:
                    break
            async for recovery_payload in _iter_recover_final_response_after_retryable_stream_error(
                provider=provider,
                error=error,
                state=state,
            ):
                _remember_emitted_payload(state, recovery_payload)
                yield recovery_payload
            if _has_completed_final_response(state):
                break
            try:
                active_request_kwargs = _retry_or_raise(
                    provider,
                    error=error,
                    state=state,
                    allow_previous_response_id=allow_previous_response_id,
                    active_request_kwargs=active_request_kwargs,
                    stream_kwargs=stream_kwargs,
                )
            except _StreamAbortWithEvent as abort:
                if (state.admission is not None and attempt == 1 and source_messages
                        and not state.provider_event_count and not state.response_id and not state.response_status
                        and not state.terminal_event_observed and not _has_retry_unsafe_stream_progress(state)):
                    state.admission.raise_if_unsent(error, abort.event)
                _remember_emitted_payload(state, abort.event)
                yield abort.event
                return
            async for retry_payload in _iter_provider_retry_interlude(state):
                _remember_emitted_payload(state, retry_payload)
                yield retry_payload

    emit_execution_trace(
        "provider.openai.responses_stream.finished",
        **_provider_concurrency_trace_fields(state),
        provider=_provider_name(provider),
        model=getattr(provider, "model", None),
        attempt=attempt,
        response_id=state.response_id,
        response_status=state.response_status,
        provider_event_count=state.provider_event_count,
        text_delta_event_count=state.text_delta_event_count,
        reasoning_event_count=state.reasoning_event_count,
        emitted_payload_count=state.emitted_payload_count,
        has_final_response=state.final_response is not None,
        duration_ms=int((time.perf_counter() - stream_started) * 1000),
    )


def _retry_or_raise(
    provider: Any,
    *,
    error: Exception,
    state: ResponsesStreamState,
    allow_previous_response_id: bool,
    stream_kwargs: dict[str, Any],
    active_request_kwargs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    effective_previous_response_id = allow_previous_response_id and not state.did_retry_without_previous_response_id
    can_retry_cleanly = not state.has_emitted_payload
    transport_retry_limit = _transport_retry_limit_before_payload(provider, state)
    api_retry_reason = _normalized_provider_api_retry_reason(error)
    api_retry_limit = resolve_provider_api_retry_limit(
        provider,
        reason=api_retry_reason or "provider_api_error",
    )
    api_retry_wall_clock_seconds = resolve_api_retry_wall_clock_seconds(provider)

    def prepare_clean_retry(*, allow_previous_response_id: bool) -> dict[str, Any]:
        state.pending_subagent_text_by_part.clear()
        state.pending_utf16_high_surrogate_by_channel.clear()
        return provider._prepare_responses_kwargs(
            stream_kwargs,
            allow_previous_response_id=allow_previous_response_id,
        )

    if can_retry_cleanly and should_retry_persistent_deadline_expiry(
        active_request_kwargs or stream_kwargs,
        error,
        already_retried=state.did_retry_after_deadline_expiry,
    ):
        deadline_retry_kwargs = build_deadline_expiry_retry_kwargs(
            active_request_kwargs or stream_kwargs
        )
        if deadline_retry_kwargs is not None:
            state.did_retry_after_deadline_expiry = True
            _append_retry_provenance(
                state,
                stage="persistent_deadline_expiry_retry",
                error=error,
                will_retry=True,
            )
            logger.warning(
                "[OpenAI Stream] Persistent reasoning deadline expired; retrying once "
                "with the tool result followed by a configuration_update item in the same input."
            )
            return deadline_retry_kwargs

    if (
        not _has_retry_unsafe_stream_progress(state)
        and state.provider_transport_context.get("transport_retryable") is False
    ):
        # Provider-owned deterministic transport refusal outranks generic
        # reconnect handling. No unchanged replay or speculative HTTP fallback.
        _append_retry_provenance(
            state,
            stage="transport_non_retryable_before_payload",
            error=error,
            will_retry=False,
        )
        event = _build_transport_stream_error_event(provider=provider, error=error, state=state)
        event["safe_to_non_stream_recreate"] = False
        event["retry_decision"] = "not_retried_non_retryable_transport_error"
        raise _StreamAbortWithEvent(event)

    if (
        allow_previous_response_id
        and not state.did_retry_without_previous_response_id
        and can_retry_cleanly
        and provider._is_previous_response_context_miss_error(error)
    ):
        logger.warning(
            "[OpenAI Stream] previous_response_id context miss detected. "
            "Retrying stream with full input history (without previous_response_id)."
        )
        state.did_retry_without_previous_response_id = True
        return prepare_clean_retry(allow_previous_response_id=False)

    if (
        state.transport_retry_attempt_count < transport_retry_limit
        and can_retry_cleanly
        and _is_retryable_transport_error(error)
    ):
        state.transport_retry_attempt_count += 1
        _append_retry_provenance(
            state,
            stage="transport_retry_before_payload",
            error=error,
            will_retry=True,
        )
        diagnostic = {
            "error_type": type(error).__name__,
            "error": str(error),
            "response_id": state.response_id,
            "response_status": state.response_status,
            "has_emitted_payload": state.has_emitted_payload,
            "emitted_payload_count": state.emitted_payload_count,
            "retry_unsafe_payload_count": state.emitted_payload_count,
            "did_retry_after_transport_error": state.did_retry_after_transport_error,
            "transport_retry_attempt_count": state.transport_retry_attempt_count,
            "transport_retry_limit": transport_retry_limit,
            "did_retry_after_api_error": state.did_retry_after_api_error,
            "did_retry_without_previous_response_id": state.did_retry_without_previous_response_id,
            "allow_previous_response_id": allow_previous_response_id,
            "active_transport": state.active_transport,
            "retry_provenance": _clone_json_dict_list(state.retry_provenance),
        }
        logger.warning(
            "[OpenAI Stream] Reconnecting stream transport after transport error before stream payload emission: diagnostic=%s",
            diagnostic,
        )
        state.did_retry_after_transport_error = True
        # Reconnect timing is unchanged (no added delay); the directive exists so
        # the live surface can show a transport reconnect the same way it shows a
        # provider API retry.
        state.pending_retry_directive = {
            "reason": "transport_error",
            "attempt": state.transport_retry_attempt_count,
            "limit": transport_retry_limit,
            "delay_seconds": 0.0,
            "error_type": type(error).__name__,
            "response_id": state.response_id,
        }
        return prepare_clean_retry(
            allow_previous_response_id=effective_previous_response_id
        )

    if can_retry_cleanly and api_retry_reason is not None:
        reason_attempt_count = state.api_retry_attempt_count_by_reason.get(api_retry_reason, 0)
        next_reason_attempt = reason_attempt_count + 1
        retry_delay_seconds = resolve_api_retry_delay_seconds(
            provider,
            attempt=next_reason_attempt,
            retry_after=extract_retry_after_seconds(error),
        )
        retry_decided_at = time.perf_counter()
        retry_window_started_at = state.api_retry_window_started_at
        retry_elapsed_seconds = (
            max(0.0, retry_decided_at - retry_window_started_at)
            if retry_window_started_at is not None
            else 0.0
        )
        projected_retry_elapsed_seconds = retry_elapsed_seconds + retry_delay_seconds
        within_attempt_budget = reason_attempt_count < api_retry_limit
        within_wall_clock_budget = projected_retry_elapsed_seconds <= api_retry_wall_clock_seconds
        provider_error_code = str(getattr(error, "code", "") or "").strip() or None

        if within_attempt_budget and within_wall_clock_budget:
            if retry_window_started_at is None:
                state.api_retry_window_started_at = retry_decided_at
            state.api_retry_attempt_count += 1
            state.api_retry_attempt_count_by_reason[api_retry_reason] = next_reason_attempt
            _append_retry_provenance(
                state,
                stage="provider_api_retry_before_payload",
                error=error,
                will_retry=True,
            )
            diagnostic = {
                "error_type": type(error).__name__,
                "error": str(error),
                "response_id": state.response_id,
                "response_status": state.response_status,
                "has_emitted_payload": state.has_emitted_payload,
                "emitted_payload_count": state.emitted_payload_count,
                "retry_unsafe_payload_count": state.emitted_payload_count,
                "did_retry_after_transport_error": state.did_retry_after_transport_error,
                "did_retry_after_api_error": state.did_retry_after_api_error,
                "api_retry_reason": api_retry_reason,
                "api_retry_attempt_count": state.api_retry_attempt_count,
                "api_retry_reason_attempt_count": next_reason_attempt,
                "api_retry_limit": api_retry_limit,
                "api_retry_elapsed_seconds": round(retry_elapsed_seconds, 3),
                "api_retry_projected_elapsed_seconds": round(projected_retry_elapsed_seconds, 3),
                "api_retry_wall_clock_seconds": api_retry_wall_clock_seconds,
                "retry_delay_seconds": round(retry_delay_seconds, 3),
                "provider_error_code": provider_error_code,
                "requested_service_tier": state.requested_service_tier,
                "upstream_envelope": _clone_json_dict(state.upstream_envelope_snapshots) or None,
                "did_retry_without_previous_response_id": state.did_retry_without_previous_response_id,
                "allow_previous_response_id": allow_previous_response_id,
                "retry_provenance": _clone_json_dict_list(state.retry_provenance),
            }
            logger.warning(
                "[OpenAI Stream] Retrying after provider API error before stream payload emission: diagnostic=%s",
                diagnostic,
            )
            state.did_retry_after_api_error = True
            state.pending_retry_directive = {
                "reason": api_retry_reason,
                "attempt": next_reason_attempt,
                "total_attempt": state.api_retry_attempt_count,
                "limit": api_retry_limit,
                "elapsed_seconds": round(retry_elapsed_seconds, 3),
                "projected_elapsed_seconds": round(projected_retry_elapsed_seconds, 3),
                "wall_clock_limit_seconds": api_retry_wall_clock_seconds,
                "delay_seconds": round(retry_delay_seconds, 3),
                "error_type": type(error).__name__,
                "provider_error_code": provider_error_code,
                "response_id": state.response_id,
            }
            return prepare_clean_retry(
                allow_previous_response_id=effective_previous_response_id
            )

        _append_retry_provenance(
            state,
            stage="provider_api_retry_before_payload_exhausted",
            error=error,
            will_retry=False,
        )
        logger.warning(
            "[OpenAI Stream] Provider API retry rejected before payload: diagnostic=%s",
            {
                "error_type": type(error).__name__,
                "error": str(error),
                "api_retry_reason": api_retry_reason,
                "api_retry_reason_attempt_count": reason_attempt_count,
                "api_retry_limit": api_retry_limit,
                "api_retry_elapsed_seconds": round(retry_elapsed_seconds, 3),
                "api_retry_projected_elapsed_seconds": round(projected_retry_elapsed_seconds, 3),
                "api_retry_wall_clock_seconds": api_retry_wall_clock_seconds,
                "attempt_budget_exhausted": not within_attempt_budget,
                "wall_clock_budget_exhausted": not within_wall_clock_budget,
                "retry_delay_seconds": round(retry_delay_seconds, 3),
                "provider_error_code": provider_error_code,
                "requested_service_tier": state.requested_service_tier,
                "upstream_envelope": _clone_json_dict(state.upstream_envelope_snapshots) or None,
            },
        )

        if api_retry_reason == "overload":
            raise _StreamAbortWithEvent(
                _build_provider_api_retry_exhausted_stream_error_event(
                    provider=provider,
                    error=error,
                    state=state,
                    retry_reason=api_retry_reason,
                    retry_reason_attempt_count=reason_attempt_count,
                    retry_limit=api_retry_limit,
                    retry_elapsed_seconds=retry_elapsed_seconds,
                    retry_projected_elapsed_seconds=projected_retry_elapsed_seconds,
                    retry_wall_clock_seconds=api_retry_wall_clock_seconds,
                    attempt_budget_exhausted=not within_attempt_budget,
                    wall_clock_budget_exhausted=not within_wall_clock_budget,
                )
            )

    if (
        can_retry_cleanly
        and _is_retryable_transport_error(error)
        and state.active_transport not in {None, _HTTP_SSE_TRANSPORT}
    ):
        _append_retry_provenance(
            state,
            stage="transport_retry_before_payload_exhausted",
            error=error,
            will_retry=False,
        )
        diagnostic = {
            "error_type": type(error).__name__,
            "error": str(error),
            "response_id": state.response_id,
            "response_status": state.response_status,
            "has_emitted_payload": state.has_emitted_payload,
            "emitted_payload_count": state.emitted_payload_count,
            "retry_unsafe_payload_count": state.emitted_payload_count,
            "did_retry_after_transport_error": state.did_retry_after_transport_error,
            "transport_retry_attempt_count": state.transport_retry_attempt_count,
            "transport_retry_limit": transport_retry_limit,
            "did_retry_after_api_error": state.did_retry_after_api_error,
            "did_retry_without_previous_response_id": state.did_retry_without_previous_response_id,
            "allow_previous_response_id": allow_previous_response_id,
            "active_transport": state.active_transport,
            "retry_provenance": _clone_json_dict_list(state.retry_provenance),
        }
        logger.warning(
            "[OpenAI Stream] Stream transport reconnect attempts exhausted before payload; surfacing stream_error: diagnostic=%s",
            diagnostic,
        )
        raise _StreamAbortWithEvent(
            _build_transport_stream_error_event(
                provider=provider,
                error=error,
                state=state,
            )
        )

    if not can_retry_cleanly and (_is_retryable_transport_error(error) or _is_retryable_provider_api_error(error)):
        stage = (
            "transport_stream_error_after_payload"
            if _is_retryable_transport_error(error)
            else "provider_api_stream_error_after_payload"
        )
        _append_retry_provenance(
            state,
            stage=stage,
            error=error,
            will_retry=False,
        )
        cutoff_context = _build_stream_cutoff_debug_context(provider=provider, error=error, state=state)
        diagnostic = {
            "error_type": type(error).__name__,
            "error": str(error),
            "response_id": state.response_id,
            "response_status": state.response_status,
            "has_emitted_payload": state.has_emitted_payload,
            "emitted_payload_count": state.emitted_payload_count,
            "retry_unsafe_payload_count": state.emitted_payload_count,
            "did_retry_after_transport_error": state.did_retry_after_transport_error,
            "did_retry_after_api_error": state.did_retry_after_api_error,
            "did_retry_without_previous_response_id": state.did_retry_without_previous_response_id,
            "retry_provenance": _clone_json_dict_list(state.retry_provenance),
            **cutoff_context,
        }
        emit_execution_trace(
            "provider.openai.responses_stream.cutoff_classified",
            status="warning",
            response_id=state.response_id,
            response_status=state.response_status,
            error_type=type(error).__name__,
            error_message=str(error),
            has_emitted_payload=state.has_emitted_payload,
            emitted_payload_count=state.emitted_payload_count,
            retry_provenance=_clone_json_dict_list(state.retry_provenance),
            **cutoff_context,
        )
        logger.warning(
            "[OpenAI Stream] %s after user-visible payload; surfacing partial output as stream_error: diagnostic=%s",
            "Transport error" if _is_retryable_transport_error(error) else "Provider API error",
            diagnostic,
            extra={
                "openai_response_id": state.response_id,
                "response_status": state.response_status,
            },
        )
        stream_error_event = _build_transport_stream_error_event(
            provider=provider,
            error=error,
            state=state,
        )
        if (
            _is_retryable_transport_error(error)
            and state.active_transport not in {None, _HTTP_SSE_TRANSPORT}
        ):
            _mark_provider_stream_transport_cutoff(provider, state=state, error=error)
        raise _StreamAbortWithEvent(stream_error_event)

    if active_request_kwargs is not None and can_retry_cleanly and _is_invalid_request_error(error):
        _log_invalid_request_context(
            provider,
            request_kwargs=active_request_kwargs,
            error=error,
        )

    raise error


async def _events_from_stream_event(
    provider: Any,
    event: Any,
    state: ResponsesStreamState,
) -> list[dict[str, Any]]:
    event_type = provider._get_attr_or_item(event, "type", "")
    normalized_event_type = str(event_type or "").strip()
    sequence_number = provider._get_attr_or_item(event, "sequence_number")
    if isinstance(sequence_number, int) and not isinstance(sequence_number, bool):
        state.last_sequence_number = sequence_number
    state.provider_event_count += 1
    if normalized_event_type:
        state.previous_upstream_event_type = state.last_upstream_event_type
        state.last_upstream_event_type = normalized_event_type
    if normalized_event_type in {"response.completed", "response.failed", "response.incomplete", "response.done"}:
        state.terminal_event_observed = True
        state.terminal_event_type = normalized_event_type

    if normalized_event_type in {"response.error", "error"}:
        state.provider_error_event_observed = True
    if normalized_event_type in {"response.output_text.delta", "response.message.delta"}:
        state.text_delta_event_count += 1
    if normalized_event_type.startswith("response.reasoning"):
        state.reasoning_event_count += 1
    should_trace_event = (
        normalized_event_type
        and not normalized_event_type.endswith(".delta")
        or state.provider_event_count <= 3
        or state.provider_event_count % 100 == 0
    )
    if should_trace_event:
        emit_execution_trace(
            "provider.openai.responses_stream.event_seen",
            **_provider_concurrency_trace_fields(state),
            provider=_provider_name(provider),
            model=getattr(provider, "model", None),
            provider_event_index=state.provider_event_count,
            provider_event_type=normalized_event_type,
            response_id=state.response_id,
            response_status=state.response_status,
            text_delta_event_count=state.text_delta_event_count,
            reasoning_event_count=state.reasoning_event_count,
            emitted_payload_count=state.emitted_payload_count,
        )

    if normalized_event_type in _UPSTREAM_DIAGNOSTIC_ENVELOPE_EVENT_TYPES:
        envelope = _build_upstream_diagnostic_envelope(event)
        if envelope is not None:
            # Latest wins: an in-stream retry re-issues the request, so the failure
            # must be read against the attempt that actually failed.
            state.upstream_envelope_snapshots[normalized_event_type] = envelope
            emit_execution_trace(
                "provider.openai.responses_stream.upstream_envelope",
                **_provider_concurrency_trace_fields(state),
                provider=_provider_name(provider),
                model=getattr(provider, "model", None),
                request_attempt=state.request_attempt,
                requested_service_tier=state.requested_service_tier,
                provider_event_index=state.provider_event_count,
                provider_event_type=normalized_event_type,
                response_id=state.response_id,
                upstream_envelope=envelope,
            )

    if event_type in {"response.created", "response.in_progress", "response.completed", "response.failed", "response.incomplete", "response.done"}:
        return _events_from_response_lifecycle(provider, event, state)

    if (state.client_clock is not None and event_type != "response.output_item.done"
            and state.client_clock.consumes(event, normalized_event_type, provider._get_attr_or_item)):
        return []

    if event_type in {"response.output_text.delta", "response.message.delta"}:
        return text_projection._events_from_text_delta(provider, event, state)

    if event_type == "response.output_text.done":
        return text_projection._events_from_text_done(provider, event, state)

    if event_type == "response.output_text.annotation.added":
        return text_projection._events_from_output_text_annotation_added(provider, event, state)

    if event_type == "response.function_call_arguments.delta":
        return function_calls._events_from_function_call_arguments_delta(provider, event, state)

    if event_type == "response.function_call_arguments.done":
        return function_calls._events_from_function_call_arguments_done(provider, event, state)

    if event_type == "response.refusal.delta":
        return text_projection._events_from_refusal_delta(provider, event, state)

    if event_type == "response.refusal.done":
        return text_projection._events_from_refusal_done(provider, event, state)

    if event_type.startswith("response.reasoning"):
        return _events_from_reasoning(provider, event, state)

    if event_type == "response.output_item.added":
        return _events_from_output_item_added(provider, event, state)

    if event_type == "response.output_item.done":
        return await _events_from_output_item_done(provider, event, state)

    if event_type == "response.function_call_output.added":
        return function_calls._events_from_function_call_output(provider, event, state)

    if event_type in {
        "response.mcp_list_tools.in_progress",
        "response.mcp_list_tools.completed",
        "response.mcp_list_tools.failed",
        "response.mcp_call.in_progress",
        "response.mcp_call.completed",
        "response.mcp_call.failed",
        "response.mcp_call.arguments.delta",
        "response.mcp_call.arguments.done",
    }:
        return reconciliation._remember_and_return_native_tool_events(
            _events_from_mcp_stream_status(provider, event, event_type, state),
            state,
        )

    if event_type in {"response.error", "error"}:
        error_payload = provider._get_attr_or_item(event, "error") or event
        if not _has_retry_unsafe_stream_progress(state):
            message = provider._get_attr_or_item(error_payload, "message") or str(error_payload)
            abort_event: dict[str, Any] = {
                "type": "error",
                "message": message,
                "provider_raw_error": normalize_raw_error_snapshot(error_payload),
                "provider_raw_event": to_json_compatible(event),
            }
            error_code = provider._get_attr_or_item(error_payload, "code")
            if isinstance(error_code, str) and error_code.strip():
                abort_event["code"] = error_code.strip()
            error_param = provider._get_attr_or_item(error_payload, "param")
            if isinstance(error_param, str) and error_param.strip():
                abort_event["param"] = error_param.strip()
            status_code = _provider_error_status_code(provider, error_payload, event)
            if isinstance(status_code, int):
                abort_event["status_code"] = status_code
        else:
            abort_event = _build_provider_error_stream_error_event(
                provider=provider,
                event=event,
                error_payload=error_payload,
                state=state,
            )
        raise _StreamAbortWithEvent(abort_event)

    special_events = await _events_from_special_native_tool_event(provider, event, event_type, state)
    if special_events is not None:
        return special_events

    return []


def _events_from_response_lifecycle(
    provider: Any,
    event: Any,
    state: ResponsesStreamState,
) -> list[dict[str, Any]]:
    event_type = provider._get_attr_or_item(event, "type")
    response = provider._get_attr_or_item(event, "response")
    response_id = provider._get_attr_or_item(response, "id")
    response_status = provider._get_attr_or_item(response, "status")
    if isinstance(response_id, str) and response_id.strip():
        if state.response_id and state.response_id != response_id.strip():
            state.completed_output_items.clear()
        state.response_id = response_id.strip()
    if isinstance(response_status, str) and response_status.strip():
        state.response_status = response_status.strip()
    if event_type in {"response.completed", "response.failed", "response.incomplete", "response.done"} and response is not None:
        state.final_response = response
        # Recover only an explicitly empty completed snapshot, from exact
        # same-response done items with a complete positional sequence.
        output = provider._get_attr_or_item(response, "output")
        if response_status == "completed" and output == [] and state.completed_output_items:
            indexes = sorted(state.completed_output_items)
            if indexes != list(range(len(indexes))):
                raise ValueError("Completed Responses output item sequence is incomplete")
            restored = to_json_compatible(response)
            if not isinstance(restored, dict):
                raise ValueError("Completed Responses snapshot is not an object")
            state.final_response = {**restored, "output": [
                clone_json_value(state.completed_output_items[index]) for index in indexes
            ]}

    if event_type != "response.created":
        return []

    data: dict[str, Any] = {"type": "response_metadata"}
    if state.response_id:
        data["openai_response_id"] = state.response_id
    if state.response_status:
        data["response_status"] = state.response_status
    service_tier = provider._get_attr_or_item(response, "service_tier")
    if isinstance(service_tier, str) and service_tier.strip():
        data["service_tier"] = service_tier.strip()
    if state.retry_provenance:
        data["retry_provenance"] = _clone_json_dict_list(state.retry_provenance)
    if _tool_context_trace_has_applied_payload(state.tool_context_trace):
        data["tool_context_trace"] = _clone_json_dict(state.tool_context_trace)
    return [data] if len(data) > 1 else []



def _reasoning_item_dedupe_key(provider: Any, item_or_event: Any) -> str | None:
    reasoning_id = provider._get_attr_or_item(item_or_event, "id") or provider._get_attr_or_item(item_or_event, "item_id")
    if isinstance(reasoning_id, str) and reasoning_id.strip():
        return reasoning_id.strip()
    return None


def _reasoning_stream_channel(provider: Any, event: Any, event_type: str) -> str:
    reasoning_key = _reasoning_item_dedupe_key(provider, event) or "default"
    event_family, separator, event_phase = event_type.rpartition(".")
    if not separator or event_phase not in {"delta", "done"}:
        event_family = event_type
    return f"reasoning:{reasoning_key}:{event_family}"



def _remember_reasoning_item(provider: Any, item_or_event: Any, state: ResponsesStreamState) -> None:
    key = _reasoning_item_dedupe_key(provider, item_or_event)
    if not key:
        return
    thinking_part = provider._build_thinking_content_part(item_or_event, response_id=state.response_id)
    if isinstance(thinking_part, dict):
        state.surfaced_reasoning_item_keys[key] = reconciliation._reasoning_content_signature(thinking_part)
    else:
        state.surfaced_reasoning_item_keys.setdefault(key, "")






def _events_from_reasoning(
    provider: Any,
    event: Any,
    state: ResponsesStreamState,
) -> list[dict[str, Any]]:
    # Every "response.reasoning*" sub-event (".delta", ".done", ".part.added", ".part.done", ...)
    # routes through here uniformly. A non-delta event (e.g. "...summary_text.done") reports the
    # FULL accumulated text of a summary paragraph that was already streamed token-by-token via
    # preceding ".delta" events for the same reasoning item. Re-extracting and re-emitting that
    # full text here duplicates it in the live thinking stream: _build_thinking_event's dedup only
    # used to catch only exact matches against previously emitted snippets, and the whole accumulated text is
    # never byte-identical to any single delta fragment already recorded, so it always looks "new".
    # Once something has already been streamed for this reasoning item's identity, only a genuine
    # ".delta" event should add new visible text; other event kinds only update bookkeeping/metadata.
    event_type = str(provider._get_attr_or_item(event, "type", "") or "")
    reasoning_key = _reasoning_item_dedupe_key(provider, event)
    reasoning_channel = _reasoning_stream_channel(provider, event, event_type)
    already_surfaced = bool(reasoning_key and reasoning_key in state.surfaced_reasoning_item_keys)
    if already_surfaced and not event_type.endswith(".delta"):
        text_projection._clear_pending_utf16_stream_fragment(state, channel=reasoning_channel)
        reasoning_summary = provider._extract_reasoning_from_event(event)
        if isinstance(reasoning_summary, str):
            text_projection._normalize_complete_utf16_surrogates(reasoning_summary)
        _remember_reasoning_item(provider, event, state)
        return []

    reasoning_summary = provider._extract_reasoning_from_event(event)
    if isinstance(reasoning_summary, str):
        if event_type.endswith(".delta"):
            reasoning_summary = text_projection._coalesce_utf16_stream_fragment(
                state,
                channel=reasoning_channel,
                fragment=reasoning_summary,
            )
            if not reasoning_summary:
                return []
        else:
            text_projection._clear_pending_utf16_stream_fragment(state, channel=reasoning_channel)
            reasoning_summary = text_projection._normalize_complete_utf16_surrogates(reasoning_summary)
    logger.debug(
        "[OpenAI Responses] reasoning event_type=%s extracted_summary_len=%s",
        event_type,
        len(reasoning_summary) if isinstance(reasoning_summary, str) else 0,
    )
    thinking_event = provider._build_thinking_event(reasoning_summary, state.emitted_reasoning_snippets)
    if not thinking_event:
        return []

    if event_type.endswith(".delta"):
        # Preserve raw-delta provenance through StreamingHandler to Studio.
        # Without it snapshot echo merging drops legitimate repeated spaces,
        # blank lines, words or punctuation even though extraction is lossless.
        thinking_event["thinking_delta"] = True
    if event_type.endswith(".delta") and reasoning_key:
        summary_index = provider._get_attr_or_item(event, "summary_index")
        if event_type == "response.reasoning_summary_text.delta" and type(summary_index) is int and summary_index >= 0:
            previous_index = state.surfaced_reasoning_summary_indices.get(reasoning_key)
            if previous_index is not None and summary_index != previous_index:
                # Match join_reasoning_texts()'s completed summary projection.
                # This is a paragraph boundary, never a token whitespace repair.
                thinking_event["content"] = "\n" + thinking_event["content"]
            state.surfaced_reasoning_summary_indices[reasoning_key] = summary_index
        if state.last_visible_reasoning_item_key not in (None, reasoning_key):
            thinking_event["new_thinking_item"] = True
        state.last_visible_reasoning_item_key = reasoning_key
    thinking_part = provider._build_thinking_content_part(event, response_id=state.response_id)
    if isinstance(thinking_part, dict):
        for key in (
            "provider",
            "openai_input_item_type",
            "id",
            "openai_response_id",
            "status",
            "encrypted_content",
            "summary",
        ):
            value = thinking_part.get(key)
            if value not in (None, "", []):
                thinking_event[key] = value
    _remember_reasoning_item(provider, event, state)
    if state.response_id and "openai_response_id" not in thinking_event:
        thinking_event["openai_response_id"] = state.response_id
    logger.debug(
        "[OpenAI Responses] yielded thinking_event item_id=%s content_len=%s",
        thinking_event.get("id"),
        len(thinking_event.get("content")) if isinstance(thinking_event.get("content"), str) else 0,
    )
    return [thinking_event]


def _events_from_multi_agent_output_item(
    provider: Any,
    item: Any,
    *,
    phase: str,
) -> list[dict[str, Any]]:
    item_type = provider._get_attr_or_item(item, "type")
    if item_type not in {"multi_agent_call", "multi_agent_call_output", "agent_message"}:
        return []

    native_tool_event = provider._build_multi_agent_native_tool_event(item)
    if not native_tool_event:
        return []

    if phase == "added" and item_type == "multi_agent_call":
        native_tool_event["type"] = "native_tool_call"
    return [native_tool_event]


def _events_from_output_item_added(
    provider: Any,
    event: Any,
    state: ResponsesStreamState,
) -> list[dict[str, Any]]:
    item = provider._get_attr_or_item(event, "item", {})
    item_type = provider._get_attr_or_item(item, "type")
    text_projection._remember_item_agent_attribution(provider, event, item, state)
    if item_type != "function_call":
        code_interpreter_events = _events_from_code_interpreter_output_item(provider, item, phase="added")
        if code_interpreter_events:
            reconciliation._remember_native_tool_events(code_interpreter_events, state)
            return code_interpreter_events
        image_generation_events = _events_from_image_generation_output_item(provider, item, phase="added")
        if image_generation_events:
            reconciliation._remember_native_tool_events(image_generation_events, state)
            return image_generation_events
        apply_patch_events = _events_from_apply_patch_output_item(provider, item, phase="added")
        if apply_patch_events:
            reconciliation._remember_native_tool_events(apply_patch_events, state)
            return apply_patch_events
        programmatic_events = _events_from_programmatic_tool_calling_output_item(provider, item, phase="added")
        if programmatic_events:
            reconciliation._remember_native_tool_events(programmatic_events, state)
            return programmatic_events
        multi_agent_events = _events_from_multi_agent_output_item(provider, item, phase="added")
        if multi_agent_events:
            reconciliation._remember_native_tool_events(multi_agent_events, state)
            return multi_agent_events
        tool_search_events = _events_from_tool_search_output_item(provider, item, phase="added")
        if tool_search_events:
            reconciliation._remember_native_tool_events(tool_search_events, state)
            return tool_search_events
        web_search_events = _events_from_web_search_output_item(provider, item, phase="added")
        if web_search_events:
            reconciliation._remember_native_tool_events(web_search_events, state)
            return web_search_events
        file_search_events = _events_from_file_search_output_item(provider, item, phase="added")
        if file_search_events:
            reconciliation._remember_native_tool_events(file_search_events, state)
            return file_search_events
        video_read_events = _events_from_video_read_output_item(provider, item, phase="added")
        if video_read_events:
            reconciliation._remember_native_tool_events(video_read_events, state)
            return video_read_events
        computer_events = _events_from_computer_output_item(provider, item, phase="added")
        if computer_events:
            reconciliation._remember_native_tool_events(computer_events, state)
            return computer_events
        shell_events = _events_from_shell_output_item(provider, item, phase="added")
        if shell_events:
            reconciliation._remember_native_tool_events(shell_events, state)
            return shell_events
        mcp_events = _events_from_mcp_output_item(provider, item, phase="added")
        reconciliation._remember_native_tool_events(mcp_events, state)
        return mcp_events

    return function_calls.events_from_function_call_added(provider, item, state)


async def _events_from_output_item_done(
    provider: Any,
    event: Any,
    state: ResponsesStreamState,
) -> list[dict[str, Any]]:
    item = provider._get_attr_or_item(event, "item", {})
    item_type = provider._get_attr_or_item(item, "type")
    text_projection._remember_item_agent_attribution(provider, event, item, state)
    index = provider._get_attr_or_item(event, "output_index")
    item_id = provider._get_attr_or_item(item, "id")
    if (state.response_id and type(index) is int and 0 <= index < 4096
            and isinstance(item_id, str) and item_id and isinstance(item_type, str) and item_type):
        completed = to_json_compatible(item)
        if isinstance(completed, dict):
            previous = state.completed_output_items.get(index)
            if previous is not None and previous != completed:
                raise ValueError("Conflicting completed Responses output item identity")
            state.completed_output_items[index] = clone_json_value(completed)

    if state.client_clock is not None and state.client_clock.consumes(event, "response.output_item.done", provider._get_attr_or_item):
        return []

    if item_type == "message":
        return text_projection._release_pending_subagent_text_for_item(provider, event, item, state)

    if item_type in TIMING_ITEM_TYPES:
        timing_part = build_timing_content_part(
            item,
            provider_name=_provider_name(provider),
            get=provider._get_attr_or_item,
            response_id=state.response_id,
        )
        if timing_part is not None:
            return [{"type": "content", "content": [timing_part], "content_snapshot": True}]
        return []

    if item_type == "reasoning":
        reasoning_key = _reasoning_item_dedupe_key(provider, item)
        already_surfaced = bool(reasoning_key and reasoning_key in state.surfaced_reasoning_item_keys)
        if already_surfaced:
            thinking_part = provider._build_thinking_content_part(item, response_id=state.response_id)
            _remember_reasoning_item(provider, item, state)
            if isinstance(thinking_part, dict):
                return [{"type": "content", "content": [thinking_part], "content_snapshot": True}]
            return []

        reasoning_summary = provider._extract_reasoning_summary(item)
        thinking_event = provider._build_thinking_event(reasoning_summary, state.emitted_reasoning_snippets)
        if thinking_event:
            thinking_part = provider._build_thinking_content_part(item, response_id=state.response_id)
            if isinstance(thinking_part, dict):
                for key in (
                    "provider",
                    "openai_input_item_type",
                    "id",
                    "openai_response_id",
                    "status",
                    "encrypted_content",
                    "summary",
                ):
                    value = thinking_part.get(key)
                    if value not in (None, "", []):
                        thinking_event[key] = value
            _remember_reasoning_item(provider, item, state)
        return [thinking_event] if thinking_event else []

    if item_type != "function_call":
        code_interpreter_events = _events_from_code_interpreter_output_item(provider, item, phase="done")
        if code_interpreter_events:
            reconciliation._remember_native_tool_events(code_interpreter_events, state)
            return code_interpreter_events
        if provider._get_attr_or_item(item, "type") == "image_generation_call":
            events = await image_materialization._build_image_generation_completed_events(provider, item)
            _mark_native_image_generation_item_surfaced(provider, item, state)
            reconciliation._remember_native_tool_events(events, state)
            return events
        apply_patch_events = _events_from_apply_patch_output_item(provider, item, phase="done")
        if apply_patch_events:
            reconciliation._remember_native_tool_events(apply_patch_events, state)
            return apply_patch_events
        programmatic_events = _events_from_programmatic_tool_calling_output_item(provider, item, phase="done")
        if programmatic_events:
            reconciliation._remember_native_tool_events(programmatic_events, state)
            return programmatic_events
        multi_agent_events = _events_from_multi_agent_output_item(provider, item, phase="done")
        if multi_agent_events:
            reconciliation._remember_native_tool_events(multi_agent_events, state)
            return multi_agent_events
        tool_search_events = _events_from_tool_search_output_item(provider, item, phase="done")
        if tool_search_events:
            reconciliation._remember_native_tool_events(tool_search_events, state)
            return tool_search_events
        web_search_events = _events_from_web_search_output_item(provider, item, phase="done")
        if web_search_events:
            reconciliation._remember_native_tool_events(web_search_events, state)
            return web_search_events
        file_search_events = _events_from_file_search_output_item(provider, item, phase="done")
        if file_search_events:
            reconciliation._remember_native_tool_events(file_search_events, state)
            return file_search_events
        video_read_events = _events_from_video_read_output_item(provider, item, phase="done")
        if video_read_events:
            reconciliation._remember_native_tool_events(video_read_events, state)
            return video_read_events
        computer_events = _events_from_computer_output_item(provider, item, phase="done")
        if computer_events:
            reconciliation._remember_native_tool_events(computer_events, state)
            return computer_events
        shell_events = _events_from_shell_output_item(provider, item, phase="done")
        if shell_events:
            reconciliation._remember_native_tool_events(shell_events, state)
            return shell_events
        mcp_events = _events_from_mcp_output_item(provider, item, phase="done")
        reconciliation._remember_native_tool_events(mcp_events, state)
        return mcp_events

    return function_calls.events_from_function_call_done(provider, item, state)


def _events_from_mcp_stream_status(
    provider: Any,
    event: Any,
    event_type: str,
    state: ResponsesStreamState,
) -> list[dict[str, Any]]:
    item_id = provider._get_attr_or_item(event, "item_id")

    if event_type == "response.mcp_list_tools.in_progress":
        return [
            {
                "type": "native_tool_call",
                "tool_name": "mcp",
                "provider": _provider_name(provider),
                "data": {"status": "listing_tools", "item_id": item_id},
            }
        ]

    if event_type == "response.mcp_list_tools.completed":
        return [
            {
                "type": "native_tool_update",
                "tool_name": "mcp",
                "provider": _provider_name(provider),
                "data": {"status": "listed_tools", "item_id": item_id},
            }
        ]

    if event_type == "response.mcp_list_tools.failed":
        return [
            {
                "type": "native_tool_result",
                "tool_name": "mcp",
                "provider": _provider_name(provider),
                "data": {"status": "failed", "item_id": item_id},
            }
        ]

    if event_type == "response.mcp_call.in_progress":
        return [
            {
                "type": "native_tool_call",
                "tool_name": "mcp",
                "provider": _provider_name(provider),
                "data": {"status": "calling", "item_id": item_id},
            }
        ]

    if event_type == "response.mcp_call.completed":
        return [
            {
                "type": "native_tool_update",
                "tool_name": "mcp",
                "provider": _provider_name(provider),
                "data": {"status": "completed", "item_id": item_id},
            }
        ]

    if event_type == "response.mcp_call.failed":
        return [
            {
                "type": "native_tool_result",
                "tool_name": "mcp",
                "provider": _provider_name(provider),
                "data": {"status": "failed", "item_id": item_id},
            }
        ]

    mcp_arguments_channel = f"mcp_arguments:{item_id or 'default'}"
    if event_type == "response.mcp_call.arguments.delta":
        delta = provider._get_attr_or_item(event, "delta")
        if isinstance(delta, str):
            delta = text_projection._coalesce_utf16_stream_fragment(
                state,
                channel=mcp_arguments_channel,
                fragment=delta,
            )
            if not delta:
                return []
        return [
            {
                "type": "native_tool_update",
                "tool_name": "mcp",
                "provider": _provider_name(provider),
                "data": {
                    "status": "arguments_delta",
                    "item_id": item_id,
                    "delta": delta,
                },
            }
        ]

    if event_type == "response.mcp_call.arguments.done":
        text_projection._clear_pending_utf16_stream_fragment(state, channel=mcp_arguments_channel)
        arguments = provider._get_attr_or_item(event, "arguments")
        if isinstance(arguments, str):
            arguments = text_projection._normalize_complete_utf16_surrogates(arguments)
        return [
            {
                "type": "native_tool_update",
                "tool_name": "mcp",
                "provider": _provider_name(provider),
                "data": {
                    "status": "arguments_ready",
                    "item_id": item_id,
                    "arguments": provider._parse_jsonish_payload(arguments),
                },
            }
        ]

    return []


def _events_from_mcp_output_item(
    provider: Any,
    item: Any,
    *,
    phase: str,
) -> list[dict[str, Any]]:
    item_type = provider._get_attr_or_item(item, "type")
    server_label = provider._get_attr_or_item(item, "server_label")
    item_id = provider._get_attr_or_item(item, "id")

    if item_type == "mcp_list_tools":
        if phase == "added":
            return [
                {
                    "type": "native_tool_call",
                    "tool_name": "mcp",
                    "provider": _provider_name(provider),
                    "data": {
                        "status": "listing_tools",
                        "item_id": item_id,
                        "server_label": server_label,
                    },
                }
            ]

        return [
            {
                "type": "native_tool_update",
                "tool_name": "mcp",
                "provider": _provider_name(provider),
                "data": {
                    "status": "listed_tools",
                    "item_id": item_id,
                    "server_label": server_label,
                    "tools": provider._get_attr_or_item(item, "tools", []) or [],
                },
            }
        ]

    if item_type == "mcp_call":
        if phase == "added":
            return [
                {
                    "type": "native_tool_call",
                    "tool_name": "mcp",
                    "provider": _provider_name(provider),
                    "data": {
                        "status": "calling",
                        "item_id": item_id,
                        "server_label": server_label,
                        "name": provider._get_attr_or_item(item, "name"),
                    },
                }
            ]

        error_payload = provider._get_attr_or_item(item, "error")
        return [
            {
                "type": "native_tool_result",
                "tool_name": "mcp",
                "provider": _provider_name(provider),
                "data": {
                    "status": "failed" if error_payload else "completed",
                    "item_id": item_id,
                    "server_label": server_label,
                    "approval_request_id": provider._get_attr_or_item(item, "approval_request_id"),
                    "name": provider._get_attr_or_item(item, "name"),
                    "arguments": provider._parse_jsonish_payload(provider._get_attr_or_item(item, "arguments")),
                    "output": provider._parse_jsonish_payload(provider._get_attr_or_item(item, "output")),
                    "error": error_payload,
                },
            }
        ]

    if item_type == "mcp_approval_request" and phase == "done":
        approval_request_id = provider._get_attr_or_item(item, "approval_request_id") or item_id
        return [
            {
                "type": "native_tool_update",
                "tool_name": "mcp",
                "provider": _provider_name(provider),
                "data": {
                    "status": "approval_requested",
                    "item_id": item_id,
                    "approval_request_id": approval_request_id,
                    "server_label": server_label,
                    "name": provider._get_attr_or_item(item, "name"),
                    "arguments": provider._parse_jsonish_payload(provider._get_attr_or_item(item, "arguments")),
                },
            }
        ]

    return []


def _events_from_web_search_output_item(
    provider: Any,
    item: Any,
    *,
    phase: str,
) -> list[dict[str, Any]]:
    item_type = provider._get_attr_or_item(item, "type")
    if item_type != "web_search_call":
        return []

    native_tool_event = provider._build_web_search_native_tool_event(item)
    if not native_tool_event:
        return []

    if phase == "added":
        native_tool_event = {
            **native_tool_event,
            "type": "native_tool_call",
            "data": {
                **(native_tool_event.get("data") or {}),
                "status": provider._get_attr_or_item(item, "status") or "in_progress",
            },
        }

    return [native_tool_event]

def _events_from_file_search_output_item(
    provider: Any,
    item: Any,
    *,
    phase: str,
) -> list[dict[str, Any]]:
    item_type = provider._get_attr_or_item(item, "type")
    if item_type not in {"file_search_call", "attachment_search_call"}:
        return []

    status = provider._get_attr_or_item(item, "status")
    data = {
        "status": status or ("in_progress" if phase == "added" else None),
        "item_id": provider._get_attr_or_item(item, "id"),
        "queries": provider._normalize_string_sequence(provider._get_attr_or_item(item, "queries")),
        "results": provider._normalize_file_search_results(provider._get_attr_or_item(item, "results")),
    }

    event_type = "native_tool_update"
    if phase == "added":
        event_type = "native_tool_call"
    elif status in {"completed", "failed", "incomplete"}:
        event_type = "native_tool_result"

    return [
        {
            "type": event_type,
            "tool_name": "file_search",
            "provider": _provider_name(provider),
            "data": data,
        }
    ]


def _events_from_video_read_output_item(
    provider: Any,
    item: Any,
    *,
    phase: str,
) -> list[dict[str, Any]]:
    """Surface a hosted ``video_read_call`` so the read is visible and retry-safe.

    Without this branch the item matches no native-tool handler and is dropped
    silently: the owner sees an answer with no trace of which clip region was
    read, and ``native_tool_activity_observed`` stays false so a provider error
    after a read looks safe to retry. A retried read re-bills the same frames,
    so the activity must count as progress.
    """
    item_type = provider._get_attr_or_item(item, "type")
    if item_type != "video_read_call" or provider._get_attr_or_item(item, "execution") == "client":
        # Client results are emitted after local execution, not at request time.
        return []

    native_tool_event = provider._build_video_read_native_tool_event(item)
    if not native_tool_event:
        return []

    if phase == "added":
        native_tool_event = {
            **native_tool_event,
            "type": "native_tool_call",
            "data": {
                **(native_tool_event.get("data") or {}),
                "status": provider._get_attr_or_item(item, "status") or "in_progress",
            },
        }

    return [native_tool_event]


def _events_from_code_interpreter_output_item(
    provider: Any,
    item: Any,
    *,
    phase: str,
) -> list[dict[str, Any]]:
    item_type = provider._get_attr_or_item(item, "type")
    if item_type != "code_interpreter_call":
        return []

    native_tool_event = provider._build_code_interpreter_native_tool_event(item)
    if not native_tool_event:
        return []

    if phase == "added":
        native_tool_event = {
            **native_tool_event,
            "type": "native_tool_call",
            "data": {
                **(native_tool_event.get("data") or {}),
                "status": provider._get_attr_or_item(item, "status") or "in_progress",
            },
        }

    return [native_tool_event]


def _events_from_image_generation_output_item(
    provider: Any,
    item: Any,
    *,
    phase: str,
) -> list[dict[str, Any]]:
    item_type = provider._get_attr_or_item(item, "type")
    if item_type != "image_generation_call":
        return []

    if phase == "done":
        return []

    native_tool_event = provider._build_image_generation_native_tool_event(item, phase=phase)
    return [native_tool_event] if native_tool_event else []


def _events_from_tool_search_output_item(
    provider: Any,
    item: Any,
    *,
    phase: str,
) -> list[dict[str, Any]]:
    item_type = provider._get_attr_or_item(item, "type")
    if item_type not in {"tool_search_call", "tool_search_output"}:
        return []

    status = provider._get_attr_or_item(item, "status")
    data: dict[str, Any] = {
        "status": status or ("loaded" if item_type == "tool_search_output" and phase == "done" else "in_progress"),
        "item_id": provider._get_attr_or_item(item, "id"),
        "item_type": item_type,
        "execution": provider._get_attr_or_item(item, "execution"),
        "call_id": provider._get_attr_or_item(item, "call_id"),
    }

    arguments = provider._get_attr_or_item(item, "arguments")
    normalized_arguments = provider._parse_jsonish_payload(arguments)
    if normalized_arguments is not None:
        data["arguments"] = normalized_arguments

    query = provider._get_attr_or_item(item, "query")
    if isinstance(query, str) and query.strip():
        data["query"] = query.strip()

    tools = provider._normalize_tool_search_loaded_tools(provider._get_attr_or_item(item, "tools"))
    if tools:
        data["tools"] = tools
        data["tool_count"] = len(tools)

    event_type = "native_tool_update"
    if phase == "added":
        event_type = "native_tool_call"
    elif item_type == "tool_search_output" or status in {"completed", "failed", "incomplete"}:
        event_type = "native_tool_result"

    return [
        {
            "type": event_type,
            "tool_name": "tool_search",
            "provider": _provider_name(provider),
            "data": data,
        }
    ]


def _events_from_apply_patch_output_item(
    provider: Any,
    item: Any,
    *,
    phase: str,
) -> list[dict[str, Any]]:
    item_type = provider._get_attr_or_item(item, "type")
    if item_type != "apply_patch_call":
        return []

    status = provider._get_attr_or_item(item, "status")
    data: dict[str, Any] = {
        "status": status or ("in_progress" if phase == "added" else None),
        "item_id": provider._get_attr_or_item(item, "id"),
        "call_id": provider._get_attr_or_item(item, "call_id"),
    }
    operation = provider._normalize_apply_patch_operation(provider._get_attr_or_item(item, "operation"))
    if operation:
        data["operation"] = operation

    event_type = "native_tool_update"
    if phase == "added":
        event_type = "native_tool_call"
    elif status in {"completed", "failed", "incomplete"}:
        event_type = "native_tool_result"

    return [
        {
            "type": event_type,
            "tool_name": "apply_patch",
            "provider": _provider_name(provider),
            "data": data,
        }
    ]


def _events_from_programmatic_tool_calling_output_item(
    provider: Any,
    item: Any,
    *,
    phase: str,
) -> list[dict[str, Any]]:
    item_type = provider._get_attr_or_item(item, "type")
    if item_type not in {"program", "program_output"}:
        return []

    native_tool_event = provider._build_programmatic_tool_calling_native_tool_event(item)
    if not native_tool_event:
        return []

    if phase == "added":
        native_tool_event["type"] = "native_tool_call"
    return [native_tool_event]


def _events_from_shell_output_item(
    provider: Any,
    item: Any,
    *,
    phase: str,
) -> list[dict[str, Any]]:
    item_type = provider._get_attr_or_item(item, "type")
    item_id = provider._get_attr_or_item(item, "id")
    call_id = provider._get_attr_or_item(item, "call_id")
    tool_id = call_id or item_id

    if item_type == "shell_call":
        return [
            {
                "type": "native_tool_call" if phase == "added" else "native_tool_update",
                "tool_name": "shell",
                "provider": _provider_name(provider),
                "data": {
                    "status": "calling" if phase == "added" else provider._get_attr_or_item(item, "status"),
                    "item_id": item_id,
                    "tool_id": tool_id,
                    "call_id": call_id,
                    "action": provider._normalize_shell_action(provider._get_attr_or_item(item, "action")),
                    "created_by": provider._get_attr_or_item(item, "created_by"),
                },
            }
        ]

    if item_type == "shell_call_output":
        if phase == "added":
            return [
                {
                    "type": "native_tool_update",
                    "tool_name": "shell",
                    "provider": _provider_name(provider),
                    "data": {
                        "status": "producing_output",
                        "item_id": item_id,
                        "tool_id": tool_id,
                        "call_id": call_id,
                        "max_output_length": provider._get_attr_or_item(item, "max_output_length"),
                    },
                }
            ]

        return [
            {
                "type": "native_tool_result",
                "tool_name": "shell",
                "provider": _provider_name(provider),
                "data": {
                    "status": provider._get_attr_or_item(item, "status"),
                    "item_id": item_id,
                    "tool_id": tool_id,
                    "call_id": call_id,
                    "max_output_length": provider._get_attr_or_item(item, "max_output_length"),
                    "output": provider._normalize_shell_output(provider._get_attr_or_item(item, "output", [])),
                    "created_by": provider._get_attr_or_item(item, "created_by"),
                },
            }
        ]

    return []


def _events_from_computer_output_item(
    provider: Any,
    item: Any,
    *,
    phase: str,
) -> list[dict[str, Any]]:
    item_type = provider._get_attr_or_item(item, "type")
    if item_type != "computer_call":
        return []

    item_id = provider._get_attr_or_item(item, "id")
    call_id = provider._get_attr_or_item(item, "call_id")
    tool_id = call_id or item_id
    actions = provider._normalize_computer_actions(provider._get_attr_or_item(item, "actions"))
    if not actions:
        actions = provider._normalize_computer_actions(provider._get_attr_or_item(item, "action"))

    data: dict[str, Any] = {
        "status": "calling" if phase == "added" else provider._get_attr_or_item(item, "status"),
        "item_id": item_id,
        "tool_id": tool_id,
        "call_id": call_id,
        "pending_safety_checks": provider._normalize_computer_pending_safety_checks(
            provider._get_attr_or_item(item, "pending_safety_checks")
        ),
    }
    if actions:
        data["actions"] = actions
        if len(actions) == 1:
            data["action"] = actions[0]

    return [
        {
            "type": "native_tool_call" if phase == "added" else "native_tool_update",
            "tool_name": "computer_use",
            "provider": _provider_name(provider),
            "data": data,
        }
    ]


async def _events_from_special_native_tool_event(
    provider: Any,
    event: Any,
    event_type: str,
    state: ResponsesStreamState,
) -> list[dict[str, Any]] | None:
    simple_event = _build_simple_native_status_event(event_type, provider, event)
    if simple_event:
        return reconciliation._remember_and_return_native_tool_events([simple_event], state)

    if event_type in {
        "response.code_interpreter_call.code_delta",
        "response.code_interpreter_call_code.delta",
    }:
        item_id = provider._get_attr_or_item(event, "item_id")
        code_delta = provider._get_attr_or_item(event, "delta")
        if isinstance(code_delta, str):
            code_delta = text_projection._coalesce_utf16_stream_fragment(
                state,
                channel=f"code_interpreter:{item_id or 'default'}",
                fragment=code_delta,
            )
        events = [
            _build_code_interpreter_delta_event(
                code_delta,
                provider,
                item_id=item_id,
            )
        ] if code_delta else []
        return reconciliation._remember_and_return_native_tool_events(events, state)

    if event_type == "response.code_interpreter_call_code.done":
        item_id = provider._get_attr_or_item(event, "item_id")
        text_projection._clear_pending_utf16_stream_fragment(
            state,
            channel=f"code_interpreter:{item_id or 'default'}",
        )
        code = provider._get_attr_or_item(event, "code")
        if isinstance(code, str):
            code = text_projection._normalize_complete_utf16_surrogates(code)
        events = [
            _build_code_interpreter_delta_event(
                code,
                provider,
                item_id=item_id,
            )
        ] if code else []
        return reconciliation._remember_and_return_native_tool_events(events, state)

    if event_type == "response.image_generation_call.completed":
        event_result = provider._get_attr_or_item(event, "result")
        event_item = provider._get_attr_or_item(event, "item")
        if event_result is not None or event_item is not None:
            item = event_item or event
            events = await image_materialization._build_image_generation_completed_events(provider, item)
            _mark_native_image_generation_item_surfaced(provider, item, state)
            reconciliation._remember_native_tool_events(events, state)
            return events
        return []

    if event_type in {"image_generation.partial_image", "response.image_generation_call.partial_image"}:
        return reconciliation._remember_and_return_native_tool_events([_build_partial_image_event(provider, event)], state)

    if event_type == "response.computer_call.action":
        return reconciliation._remember_and_return_native_tool_events([_build_computer_action_event(provider, event)], state)

    return None


def _build_simple_native_status_event(event_type: str, provider: Any, event: Any | None = None) -> dict[str, Any] | None:
    mapping = _SIMPLE_NATIVE_TOOL_EVENTS.get(event_type)
    if not mapping:
        return None

    output_type, tool_name, status = mapping
    data = {"status": status}
    if event is not None:
        item_id = provider._get_attr_or_item(event, "item_id")
        if item_id is not None:
            data["item_id"] = item_id
            if isinstance(item_id, str) and item_id.strip():
                data["tool_id"] = item_id.strip()
    return {
        "type": output_type,
        "tool_name": tool_name,
        "provider": _provider_name(provider),
        "data": data,
    }


def _build_code_interpreter_delta_event(
    code_delta: Any,
    provider: Any,
    *,
    item_id: Any = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {"code_delta": code_delta, "status": "executing"}
    if item_id is not None:
        data["item_id"] = item_id
    return {
        "type": "native_tool_update",
        "tool_name": "code_execution",
        "provider": _provider_name(provider),
        "data": data,
    }


def _build_partial_image_event(provider: Any, event: Any) -> dict[str, Any]:
    partial_index = provider._get_attr_or_item(event, "partial_image_index")
    b64_json = provider._get_attr_or_item(event, "partial_image_b64") or provider._get_attr_or_item(event, "b64_json")
    return {
        "type": "native_tool_update",
        "tool_name": "image_generation",
        "provider": _provider_name(provider),
        "data": {
            "status": "partial",
            "item_id": provider._get_attr_or_item(event, "item_id"),
            "partial_index": partial_index,
            "partial_image": b64_json,
        },
    }


def _build_computer_action_event(provider: Any, event: Any) -> dict[str, Any]:
    actions = provider._normalize_computer_actions(provider._get_attr_or_item(event, "action"))
    action_payload = actions[0] if actions else {}
    logger.info("[OpenAI Stream] Computer use action: %s", action_payload.get("type"))
    call_id = provider._get_attr_or_item(event, "call_id")
    item_id = provider._get_attr_or_item(event, "item_id")
    tool_id = call_id or item_id
    data: dict[str, Any] = {
        "status": "executing",
        "item_id": item_id,
        "tool_id": tool_id,
        "call_id": call_id,
        "pending_safety_checks": provider._normalize_computer_pending_safety_checks(
            provider._get_attr_or_item(event, "pending_safety_checks")
        ),
    }
    if actions:
        data["actions"] = actions
        data["action"] = action_payload
    return {
        "type": "native_tool_update",
        "tool_name": "computer_use",
        "provider": _provider_name(provider),
        "data": data,
    }


def _native_image_generation_item_id(provider: Any, item: Any) -> str:
    item_id = provider._get_attr_or_item(item, "id")
    return str(item_id or "").strip()


def _mark_native_image_generation_item_surfaced(
    provider: Any,
    item: Any,
    state: ResponsesStreamState,
) -> None:
    item_id = _native_image_generation_item_id(provider, item)
    if item_id:
        state.surfaced_native_image_generation_item_ids.add(item_id)


def _iter_response_output_items(provider: Any, response: Any) -> list[Any]:
    output = provider._get_attr_or_item(response, "output")
    return list(output) if isinstance(output, list) else []


def _final_response_parse_view_with_surfaced_image_ids(
    provider: Any,
    final_response: Any,
    surfaced_native_image_generation_item_ids: set[str],
) -> Any:
    if not final_response:
        return final_response
    output = provider._get_attr_or_item(final_response, "output")
    if not isinstance(output, list) or not surfaced_native_image_generation_item_ids:
        return final_response

    filtered_output: list[Any] = []
    removed = False
    for item in output:
        if provider._get_attr_or_item(item, "type") == "image_generation_call":
            item_id = _native_image_generation_item_id(provider, item)
            if item_id and item_id in surfaced_native_image_generation_item_ids:
                removed = True
                continue
        filtered_output.append(item)

    if not removed:
        return final_response

    parse_view: dict[str, Any] = {"output": filtered_output}
    for key in ("id", "output_text", "sources", "citations", "usage", "status", "model"):
        value = provider._get_attr_or_item(final_response, key)
        if value is not None:
            parse_view[key] = value
    return parse_view


async def _emit_final_response_native_image_generation_events(
    provider: Any,
    state: ResponsesStreamState,
) -> AsyncGenerator[dict[str, Any], None]:
    if not state.final_response:
        return
    for item in _iter_response_output_items(provider, state.final_response):
        if provider._get_attr_or_item(item, "type") != "image_generation_call":
            continue
        item_id = _native_image_generation_item_id(provider, item)
        if item_id and item_id in state.surfaced_native_image_generation_item_ids:
            continue
        events = await image_materialization._build_image_generation_completed_events(provider, item)
        if events:
            _mark_native_image_generation_item_surfaced(provider, item, state)
            reconciliation._remember_native_tool_events(events, state)
            for event in events:
                key = reconciliation._native_tool_event_dedupe_key(event)
                if key is not None:
                    state.final_native_tool_event_suppress_keys.add(key)
        for event in events:
            yield event











async def _emit_final_response_events(
    provider: Any,
    state: ResponsesStreamState,
) -> AsyncGenerator[dict[str, Any], None]:
    if state.final_response is not None:
        # A complete provider snapshot is authoritative over withheld trailing
        # high-surrogate fragments from deltas that did not receive a lane-local
        # `.done` event.
        state.pending_utf16_high_surrogate_by_channel.clear()
    elif state.pending_utf16_high_surrogate_by_channel:
        channels = ", ".join(sorted(state.pending_utf16_high_surrogate_by_channel))
        raise UnicodeError(f"stream ended with unpaired UTF-16 high surrogate in {channels}")
    if not state.final_response:
        if (
            state.response_id
            or state.response_status
            or state.streamed_annotations
            or state.generic_function_call_activity_observed
        ):
            parsed_metadata = {"annotations": list(state.streamed_annotations)} if state.streamed_annotations else None
            yield _build_response_metadata_event(provider, None, parsed_metadata=parsed_metadata, state=state)
        return

    already_surfaced_native_image_item_ids = set(state.surfaced_native_image_generation_item_ids)
    async for payload in _emit_final_response_native_image_generation_events(provider, state):
        yield payload

    content, tool_calls, metadata = provider._parse_responses_result(
        _final_response_parse_view_with_surfaced_image_ids(
            provider,
            state.final_response,
            already_surfaced_native_image_item_ids,
        ),
        preserve_output_text_identity=state.streamed_text,
    )
    content = reconciliation._filter_final_response_content_for_stream_state(content, state)
    if state.streamed_annotations and not reconciliation._content_has_text_annotations(content):
        content = reconciliation._attach_text_annotations_to_content(content, list(state.streamed_annotations))
    final_native_tool_events = reconciliation._coerce_final_native_tool_events(metadata, state)
    if content:
        updated_content, image_events = await image_materialization._replace_data_url_images(provider, content)
        if state.streamed_text:
            content_to_emit = reconciliation._final_snapshot_content_parts_for_streamed_text(updated_content, state)
        else:
            content_to_emit = updated_content
        for image_event in image_events:
            yield image_event
        leading_content, trailing_content = reconciliation._split_final_content_around_native_tool_events(
            content_to_emit,
            final_native_tool_events,
        )
        if leading_content and (
            not state.streamed_text
            or reconciliation._content_has_text_annotations(leading_content)
            or isinstance(leading_content, list)
        ):
            yield {"type": "content", "content": leading_content}
        for payload in final_native_tool_events:
            yield payload
        if trailing_content and (
            not state.streamed_text
            or reconciliation._content_has_text_annotations(trailing_content)
            or isinstance(trailing_content, list)
        ):
            yield {"type": "content", "content": trailing_content}
    else:
        for payload in final_native_tool_events:
            yield payload

    if tool_calls:
        pending_tool_calls = [
            tool_call
            for tool_call in tool_calls
            if not (
                isinstance(tool_call.get("id"), str)
                and tool_call.get("id") in state.surfaced_generic_tool_call_ids
            )
        ]
        for tool_call in pending_tool_calls:
            tool_call_id = tool_call.get("id")
            if isinstance(tool_call_id, str) and tool_call_id:
                state.surfaced_generic_tool_call_ids.add(tool_call_id)
        for payload in _build_final_tool_call_events(provider, pending_tool_calls):
            yield payload

    yield _build_response_metadata_event(provider, state.final_response, parsed_metadata=metadata, state=state)


def _build_final_tool_call_events(provider: Any, tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for tool_call in tool_calls:
        tool_name = tool_call.get("name")
        tool_args = tool_call.get("args", {})

        event_payload = {
            "type": "tool_call",
            "id": tool_call.get("id"),
            "name": tool_name,
            "args": tool_args,
        }
        caller = tool_call.get("caller")
        if isinstance(caller, (dict, str)) and caller:
            event_payload["caller"] = clone_json_value(caller)
        invalid_tool_arguments = tool_call.get("invalid_tool_arguments")
        if isinstance(invalid_tool_arguments, dict) and invalid_tool_arguments:
            event_payload["invalid_tool_arguments"] = invalid_tool_arguments

        events.append(event_payload)

    return events


def _build_stream_usage_reporting(provider: Any, usage: Any) -> dict[str, Any] | None:
    """Read raw fields before compatibility zeros."""
    provider_classifier = getattr(provider, "_response_usage_reporting", None)
    if callable(provider_classifier):
        reporting = provider_classifier(usage)
        return reporting if isinstance(reporting, dict) and reporting else None

    prompt_details = provider._get_attr_or_item(usage, "prompt_tokens_details")
    output_details = provider._get_attr_or_item(usage, "completion_tokens_details")
    raw_values = {
        "input_tokens": provider._get_attr_or_item(usage, "prompt_tokens", None),
        "output_tokens": provider._get_attr_or_item(usage, "completion_tokens", None),
        "total_tokens": provider._get_attr_or_item(usage, "total_tokens", None),
        "cached_tokens": (
            provider._get_attr_or_item(prompt_details, "cached_tokens", None) if prompt_details else None
        ),
        "cache_write_tokens": (
            provider._get_attr_or_item(prompt_details, "cache_write_tokens", None) if prompt_details else None
        ),
        "reasoning_tokens": (
            provider._get_attr_or_item(output_details, "reasoning_tokens", None) if output_details else None
        ),
    }
    return build_usage_reporting_payload(raw_values)


def _build_response_metadata_event(
    provider: Any,
    final_response: Any | None,
    *,
    parsed_metadata: dict[str, Any] | None = None,
    state: ResponsesStreamState | None = None,
) -> dict[str, Any]:
    meta_event: dict[str, Any] = {"type": "response_metadata"}

    response_id = provider._get_attr_or_item(final_response, "id")
    if not response_id and state is not None:
        response_id = state.response_id
    if response_id:
        logger.info("[OpenAI Stream] ✅ Response ID: %s", response_id)
        meta_event["openai_response_id"] = response_id

    system_fingerprint = provider._get_attr_or_item(final_response, "system_fingerprint")
    if isinstance(system_fingerprint, str) and system_fingerprint.strip():
        meta_event["system_fingerprint"] = system_fingerprint.strip()

    response_status = provider._get_attr_or_item(final_response, "status")
    if not response_status and state is not None:
        response_status = state.response_status
    if isinstance(response_status, str) and response_status.strip():
        meta_event["response_status"] = response_status.strip()

    service_tier = provider._get_attr_or_item(final_response, "service_tier")
    if isinstance(service_tier, str) and service_tier.strip():
        meta_event["service_tier"] = service_tier.strip()

    # status=incomplete reason(max_output_tokens 등)과 effective reasoning.context
    # 확인 계약을 스트림 최종 메타에도 동일하게 노출한다.
    incomplete_details = provider._get_attr_or_item(final_response, "incomplete_details")
    if incomplete_details is not None:
        incomplete_reason = provider._get_attr_or_item(incomplete_details, "reason")
        if isinstance(incomplete_reason, str) and incomplete_reason.strip():
            meta_event["incomplete_details"] = {"reason": incomplete_reason.strip()}

    timing_summary = summarize_timing_items(
        provider._get_attr_or_item(final_response, "output"),
        get=provider._get_attr_or_item,
    )
    if state is not None and state.client_clock is not None:
        meta_event["persistent_reasoning"] = state.client_clock.metadata()
    elif timing_summary:
        meta_event["persistent_reasoning"] = timing_summary

    response_reasoning = provider._get_attr_or_item(final_response, "reasoning")
    if response_reasoning is not None:
        effective_reasoning_context = provider._get_attr_or_item(response_reasoning, "context")
        if isinstance(effective_reasoning_context, str) and effective_reasoning_context.strip():
            meta_event["openai_reasoning_context"] = effective_reasoning_context.strip()

    usage = provider._get_attr_or_item(final_response, "usage")
    if usage:
        usage_normalizer = getattr(provider, "_normalize_response_usage", None)
        if callable(usage_normalizer):
            normalized_usage = usage_normalizer(usage)
        else:
            prompt_tokens = provider._get_attr_or_item(usage, "prompt_tokens", 0)
            prompt_details = provider._get_attr_or_item(usage, "prompt_tokens_details")
            cached_tokens = provider._get_attr_or_item(prompt_details, "cached_tokens", 0) if prompt_details else 0
            cache_write_tokens = (
                provider._get_attr_or_item(prompt_details, "cache_write_tokens", 0) if prompt_details else 0
            )
            normalized_usage = {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": provider._get_attr_or_item(usage, "completion_tokens", 0),
                "total_tokens": provider._get_attr_or_item(usage, "total_tokens", 0),
                "cached_tokens": cached_tokens,
            }
            if cache_write_tokens:
                normalized_usage["cache_write_tokens"] = cache_write_tokens
        if normalized_usage:
            meta_event["usage"] = normalized_usage

        usage_reporting = _build_stream_usage_reporting(provider, usage)
        if usage_reporting:
            meta_event[USAGE_REPORTING_KEY] = usage_reporting

    if isinstance(state, ResponsesStreamState) and state.generic_function_call_activity_observed:
        meta_event["generic_function_call_activity_observed"] = True
        if state.generic_function_call_call_ids:
            meta_event["generic_function_call_ids"] = sorted(state.generic_function_call_call_ids)
        meta_event["generic_function_call_diagnostics"] = function_calls._build_generic_function_call_diagnostics(state)
    if isinstance(state, ResponsesStreamState) and state.retry_provenance:
        meta_event["retry_provenance"] = _clone_json_dict_list(state.retry_provenance)
    if isinstance(state, ResponsesStreamState) and _tool_context_trace_has_applied_payload(state.tool_context_trace):
        meta_event["tool_context_trace"] = _clone_json_dict(state.tool_context_trace)

    if isinstance(parsed_metadata, dict):
        for key, value in parsed_metadata.items():
            if key in {"usage", "native_tools"}:
                continue
            if key in meta_event:
                continue
            meta_event[key] = value

    return meta_event
