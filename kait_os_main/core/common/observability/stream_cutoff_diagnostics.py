"""Stream cutoff diagnostics over existing append-only runtime traces.

This module is a read-model helper. It does not introduce a new storage owner;
it classifies provider/internal/client cutoff evidence already present in engine
problem and observability JSONL traces so a broken stream is immediately
attributable instead of becoming an opaque "unknown interruption".
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, date, datetime, tzinfo
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from kait_os_main.utils.text_coercion import coerce_optional_text

from .trace_reader import TraceReadStats, source_integrity_summary
from .warning_trace_clusters import (
    iter_jsonl_trace_records,
    resolve_default_warning_trace_files,
    resolve_warning_trace_receipt_timezone,
    resolve_warning_trace_runtime_root,
)

_STREAM_CUTOFF_PHASES = {
    "provider.openai.responses_stream.exception",
    "provider.openai.responses_stream.cutoff_classified",
}
_TRANSPORT_ERROR_MARKERS = (
    "remoteprotocolerror",
    "transporterror",
    "peer closed connection",
    "incomplete chunked read",
    "server disconnected without sending a response",
    "timed out during opening handshake",
    "server rejected websocket connection",
    "no close frame received or sent",
    "websocket stream closed before response.completed",
    "keepalive ping timeout",
)
_PROVIDER_API_ERROR_MARKERS = (
    "provider api error",
    "help.openai.com",
    "servers are currently overloaded",
    "an error occurred while processing your request",
)
_CONTEXT_OVERFLOW_MARKERS = (
    "exceeds the context window",
    "maximum context length",
    "context length exceeded",
    "too many tokens",
)
_ERROR_PARTIAL_STREAM_RE = re.compile(r"\berror_partial_stream\b", re.IGNORECASE)
_RESPONSE_ID_RE = re.compile(r"\b(?:response_id|openai_response_id)(?:=|['\"]?\s*:\s*['\"]?)(?P<value>resp_[\w-]+)")
_RESPONSE_STATUS_RE = re.compile(r"\bresponse_status(?:=|['\"]?\s*:\s*['\"]?)(?P<value>[a-zA-Z_]+)")
_EXECUTION_ID_RE = re.compile(r"\bexecution_id(?:=|['\"]?\s*:\s*['\"]?)(?P<value>[0-9a-fA-F-]{8,})")
_EMITTED_PAYLOAD_COUNT_RE = re.compile(r"\bemitted_payload_count(?:=|['\"]?\s*:\s*['\"]?)(?P<value>\d+)")
_HAS_EMITTED_PAYLOAD_RE = re.compile(r"\bhas_emitted_payload(?:=|['\"]?\s*:\s*['\"]?)(?P<value>true|false)", re.IGNORECASE)
_TERMINAL_RECOVERY_SKIP_REASON_RE = re.compile(r"terminal_recovery_skip_reason['\"]?:\s*['\"](?P<value>[^'\"]+)")
_LAST_UPSTREAM_EVENT_RE = re.compile(
    r"\b(?:last_upstream_event|last_upstream_event_type|provider_event_type)"
    r"(?:=|['\"]?\s*:\s*['\"]?)(?P<value>[a-zA-Z0-9_.:-]+)"
)
_TERMINAL_EVENT_OBSERVED_RE = re.compile(
    r"\bterminal_event_observed(?:=|['\"]?\s*:\s*['\"]?)(?P<value>true|false)",
    re.IGNORECASE,
)
_TERMINAL_EVENT_TYPE_RE = re.compile(
    r"\bterminal_event_type(?:=|['\"]?\s*:\s*['\"]?)(?P<value>[a-zA-Z0-9_.:-]+)"
)
_WEBSOCKET_CLOSE_CODE_RE = re.compile(
    r"\b(?:codex_websocket_close_code|websocket_close_code|close_code)"
    r"(?:=|['\"]?\s*:\s*['\"]?)(?P<value>[0-9a-zA-Z_-]+)"
)
_WEBSOCKET_CLOSE_REASON_RE = re.compile(
    r"\b(?:codex_websocket_close_reason|websocket_close_reason|close_reason)"
    r"(?:=|['\"]?\s*:\s*['\"]?)(?P<value>[^,'\"})\]]+)"
)
_HAS_CANONICAL_TURN_TRANSCRIPT_RE = re.compile(
    r"\bhas_canonical_turn_transcript(?:=|['\"]?\s*:\s*['\"]?)(?P<value>true|false)",
    re.IGNORECASE,
)
_CANONICAL_TURN_TRANSCRIPT_COMPLETE_RE = re.compile(
    r"\bcanonical_turn_transcript_complete(?:=|['\"]?\s*:\s*['\"]?)(?P<value>true|false)",
    re.IGNORECASE,
)
_STUDIO_DISPLAYED_RE = re.compile(
    r"\b(?:studio_displayed|studio_visible|studio_rendered|studio_display_visible)"
    r"(?:=|['\"]?\s*:\s*['\"]?)(?P<value>true|false)",
    re.IGNORECASE,
)
_TERMINAL_RESPONSE_EVENT_TYPES = {"response.done", "response.completed", "response.failed", "response.incomplete"}
# Test/fixture rows from provider contract tests can be emitted into local trace
# files when tests run against the same workspace.  Default diagnostics must not
# let those rows drown out real runtime failures.
_SYNTHETIC_RESPONSE_ID_RE = re.compile(r"^resp_(?:\d+|[a-z_]+\d*)$", re.IGNORECASE)
_TEST_MESSAGE_MARKERS = (
    "unexpected responses.retrieve call in test",
    "test_openai_responses_streaming_contract",
    "our servers are currently overloaded. please try again later.",
    "request id 2efe9a79-429c-47d8-8f16-1212e8bcbaa5",
)
_SYNTHETIC_TEST_MODELS = {"gpt-5.4"}


def _coerce_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
    return None


def _coerce_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_timestamp(value: Any) -> datetime | None:
    text = coerce_optional_text(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _record_date(value: Any, *, receipt_timezone: tzinfo | None = None) -> date | None:
    parsed = _parse_timestamp(value)
    if parsed is None:
        return None
    if receipt_timezone is not None:
        parsed = parsed.astimezone(receipt_timezone)
    return parsed.date()


def _regex_value(pattern: re.Pattern[str], text: str) -> str | None:
    match = pattern.search(text)
    if not match:
        return None
    return coerce_optional_text(match.group("value"))


def _record_message(record: Mapping[str, Any]) -> str:
    return coerce_optional_text(record.get("message")) or ""


def _first_text_field(record: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = coerce_optional_text(record.get(key))
        if value:
            return value
    return None


def _bool_field_from_record_or_message(
    record: Mapping[str, Any],
    key: str,
    *,
    message: str,
    pattern: re.Pattern[str],
) -> bool | None:
    value = _coerce_bool(record.get(key))
    if value is not None:
        return value
    return _coerce_bool(_regex_value(pattern, message))


def _canonical_turn_transcript_status(record: Mapping[str, Any], message: str) -> str | None:
    explicit = coerce_optional_text(record.get("canonical_turn_transcript_status"))
    if explicit:
        return explicit
    complete = _bool_field_from_record_or_message(
        record,
        "canonical_turn_transcript_complete",
        message=message,
        pattern=_CANONICAL_TURN_TRANSCRIPT_COMPLETE_RE,
    )
    if complete is True:
        return "complete"
    if complete is False:
        return "incomplete"
    observed = _bool_field_from_record_or_message(
        record,
        "has_canonical_turn_transcript",
        message=message,
        pattern=_HAS_CANONICAL_TURN_TRANSCRIPT_RE,
    )
    if observed is True:
        return "observed_not_verified"
    if observed is False:
        return "missing"
    return None


def _studio_display_status(record: Mapping[str, Any], message: str) -> str | None:
    explicit = coerce_optional_text(record.get("studio_display_status"))
    if explicit:
        return explicit
    displayed = (
        _coerce_bool(record.get("studio_displayed"))
        if record.get("studio_displayed") is not None
        else _coerce_bool(record.get("studio_visible"))
    )
    if displayed is None:
        displayed = _coerce_bool(_regex_value(_STUDIO_DISPLAYED_RE, message))
    if displayed is True:
        return "visible"
    if displayed is False:
        return "not_visible"
    return None


def _infer_fault_domain(record: Mapping[str, Any], message: str) -> tuple[str, str, list[str]]:
    explicit_fault_domain = coerce_optional_text(record.get("stream_cutoff_fault_domain"))
    explicit_kind = coerce_optional_text(record.get("stream_cutoff_kind"))
    explicit_evidence = record.get("stream_cutoff_evidence")
    if explicit_fault_domain:
        evidence = [str(item) for item in explicit_evidence] if isinstance(explicit_evidence, list) else []
        return explicit_fault_domain, explicit_kind or "classified_stream_cutoff", evidence

    error_type = coerce_optional_text(record.get("error_type")) or ""
    error_message = coerce_optional_text(record.get("error_message")) or message
    searchable = " ".join([error_type, error_message, message]).lower()
    if any(marker in searchable for marker in _TRANSPORT_ERROR_MARKERS):
        evidence = ["retryable provider stream transport error evidence found"]
        if error_type:
            evidence.append(f"error_type={error_type}")
        if error_message:
            evidence.append(f"error_message={error_message}")
        return "provider_or_network_transport", "provider_stream_transport_closed", evidence
    if any(marker in searchable for marker in _CONTEXT_OVERFLOW_MARKERS):
        evidence = ["provider rejected request because input exceeded model context window"]
        if error_type:
            evidence.append(f"error_type={error_type}")
        if error_message:
            evidence.append(f"error_message={error_message}")
        return "kait_prompt_context_budget", "provider_context_window_exceeded", evidence
    if any(marker in searchable for marker in _PROVIDER_API_ERROR_MARKERS):
        evidence = ["retryable provider API error evidence found"]
        if error_type:
            evidence.append(f"error_type={error_type}")
        if error_message:
            evidence.append(f"error_message={error_message}")
        return "provider_api", "provider_api_error_after_stream_start", evidence
    if _ERROR_PARTIAL_STREAM_RE.search(message):
        return "unknown_partial_stream", "error_partial_stream_without_error_type", ["message contains error_partial_stream"]
    return "unknown", "unclassified_stream_cutoff", []


def _is_fixture_like_stream_cutoff_record(record: Mapping[str, Any]) -> bool:
    response_id = (
        coerce_optional_text(record.get("response_id"))
        or coerce_optional_text(record.get("openai_response_id"))
        or _regex_value(_RESPONSE_ID_RE, _record_message(record))
    )
    if response_id and _SYNTHETIC_RESPONSE_ID_RE.match(response_id):
        return True
    model = (coerce_optional_text(record.get("model")) or "").lower()
    # The local OpenAI Responses contract tests use gpt-5.4 plus synthetic/no
    # response IDs and can write trace rows into the same runtime log folder.
    if model in _SYNTHETIC_TEST_MODELS and not response_id:
        return True
    message = _record_message(record).lower()
    error_message = (coerce_optional_text(record.get("error_message")) or "").lower()
    searchable = f"{message} {error_message}"
    return any(marker in searchable for marker in _TEST_MESSAGE_MARKERS)


def _is_stream_cutoff_candidate(record: Mapping[str, Any]) -> bool:
    phase = coerce_optional_text(record.get("phase"))
    message = _record_message(record)
    if phase in _STREAM_CUTOFF_PHASES:
        return True
    if _ERROR_PARTIAL_STREAM_RE.search(message):
        return True
    if "stream_error" in message and any(marker in message.lower() for marker in _TRANSPORT_ERROR_MARKERS):
        return True
    return False


def _infer_provider_transport_from_key(value: Any) -> str | None:
    text = (coerce_optional_text(value) or "").lower()
    if "chatgpt.com/backend-api/codex" in text:
        return "chatgpt_codex_oauth_responses_compatible"
    if text:
        return None
    return None


def _infer_provider_base_url_host_from_key(value: Any) -> str | None:
    text = (coerce_optional_text(value) or "").lower()
    if "chatgpt.com/backend-api/codex" in text:
        return "chatgpt.com"
    return None


def normalize_stream_cutoff_record(
    record: Mapping[str, Any],
    *,
    source_path: str | Path | None = None,
    include_fixtures: bool = False,
) -> dict[str, Any] | None:
    """Return a normalized cutoff diagnostic row, or None if irrelevant."""

    if not _is_stream_cutoff_candidate(record):
        return None
    if not include_fixtures and _is_fixture_like_stream_cutoff_record(record):
        return None

    message = _record_message(record)
    fault_domain, cutoff_kind, evidence = _infer_fault_domain(record, message)
    has_emitted_payload = _coerce_bool(record.get("has_emitted_payload"))
    emitted_payload_count = _coerce_int(record.get("emitted_payload_count"))
    if emitted_payload_count is None:
        emitted_payload_count = _coerce_int(_regex_value(_EMITTED_PAYLOAD_COUNT_RE, message))
    if has_emitted_payload is None:
        has_emitted_payload = _coerce_bool(_regex_value(_HAS_EMITTED_PAYLOAD_RE, message))
    if has_emitted_payload is None and emitted_payload_count is not None:
        has_emitted_payload = emitted_payload_count > 0

    response_id = (
        coerce_optional_text(record.get("response_id"))
        or coerce_optional_text(record.get("openai_response_id"))
        or _regex_value(_RESPONSE_ID_RE, message)
    )
    response_status = coerce_optional_text(record.get("response_status")) or _regex_value(_RESPONSE_STATUS_RE, message)
    execution_id = coerce_optional_text(record.get("execution_id")) or _regex_value(_EXECUTION_ID_RE, message)
    terminal_recovery_skip_reason = (
        coerce_optional_text(record.get("terminal_recovery_skip_reason"))
        or _regex_value(_TERMINAL_RECOVERY_SKIP_REASON_RE, message)
    )
    last_upstream_event = (
        _first_text_field(record, "last_upstream_event", "last_upstream_event_type", "provider_event_type")
        or _regex_value(_LAST_UPSTREAM_EVENT_RE, message)
    )
    terminal_event_observed = _bool_field_from_record_or_message(
        record,
        "terminal_event_observed",
        message=message,
        pattern=_TERMINAL_EVENT_OBSERVED_RE,
    )
    terminal_event_type = _first_text_field(record, "terminal_event_type") or _regex_value(
        _TERMINAL_EVENT_TYPE_RE, message
    )
    if terminal_event_observed is None and terminal_event_type in _TERMINAL_RESPONSE_EVENT_TYPES:
        terminal_event_observed = True
    if terminal_event_observed is None and _is_stream_cutoff_candidate(record):
        terminal_event_observed = False
    websocket_close_code = (
        _first_text_field(record, "websocket_close_code", "codex_websocket_close_code")
        or _regex_value(_WEBSOCKET_CLOSE_CODE_RE, message)
    )
    websocket_close_reason = (
        _first_text_field(record, "websocket_close_reason", "codex_websocket_close_reason")
        or _regex_value(_WEBSOCKET_CLOSE_REASON_RE, message)
    )
    canonical_turn_transcript_status = _canonical_turn_transcript_status(record, message)
    studio_display_status = _studio_display_status(record, message)

    retry_decision = coerce_optional_text(record.get("retry_decision"))
    if retry_decision is None:
        retry_decision = (
            "not_retried_after_user_visible_payload"
            if has_emitted_payload
            else "retry_allowed_before_user_visible_payload"
        )

    provider_concurrency_key = coerce_optional_text(record.get("provider_concurrency_key"))
    provider_transport = (
        coerce_optional_text(record.get("provider_transport"))
        or _infer_provider_transport_from_key(provider_concurrency_key)
    )
    provider_base_url_host = (
        coerce_optional_text(record.get("provider_base_url_host"))
        or _infer_provider_base_url_host_from_key(provider_concurrency_key)
    )

    normalized: dict[str, Any] = {
        "timestamp": coerce_optional_text(record.get("timestamp")),
        "source_path": str(source_path) if source_path else coerce_optional_text(record.get("source_path")),
        "level": coerce_optional_text(record.get("level")),
        "logger": coerce_optional_text(record.get("logger")),
        "phase": coerce_optional_text(record.get("phase")),
        "trace_event": coerce_optional_text(record.get("trace_event")),
        "execution_id": execution_id,
        "provider": coerce_optional_text(record.get("provider")),
        "model": coerce_optional_text(record.get("model")),
        "provider_transport": provider_transport,
        "provider_base_url_host": provider_base_url_host,
        "provider_concurrency_key": provider_concurrency_key,
        "provider_concurrency_limit": _coerce_int(record.get("provider_concurrency_limit")),
        "lease_id": coerce_optional_text(record.get("lease_id")),
        "response_id": response_id,
        "response_status": response_status,
        "fault_domain": fault_domain,
        "cutoff_kind": cutoff_kind,
        "evidence": evidence,
        "error_type": coerce_optional_text(record.get("error_type")),
        "error_message": coerce_optional_text(record.get("error_message")) or (message if fault_domain != "unknown" else None),
        "has_emitted_payload": has_emitted_payload,
        "emitted_payload_count": emitted_payload_count,
        "provider_event_count": _coerce_int(record.get("provider_event_count")),
        "retry_decision": retry_decision,
        "same_response_recovery_supported": _coerce_bool(record.get("same_response_recovery_supported")),
        "same_response_recovery_attempted": _coerce_bool(record.get("same_response_recovery_attempted")),
        "same_response_recovery_result": coerce_optional_text(record.get("same_response_recovery_result")),
        "terminal_recovery_skip_reason": terminal_recovery_skip_reason,
        "last_upstream_event": last_upstream_event,
        "terminal_event_observed": terminal_event_observed,
        "terminal_event_type": terminal_event_type,
        "websocket_close_code": websocket_close_code,
        "websocket_close_reason": websocket_close_reason,
        "canonical_turn_transcript_status": canonical_turn_transcript_status,
        "studio_display_status": studio_display_status,
        "message_excerpt": message[:500] if message else None,
    }
    return {key: value for key, value in normalized.items() if value is not None}


def iter_stream_cutoff_records(
    records: Iterable[Mapping[str, Any]],
    *,
    source_path: str | Path | None = None,
    target_date: date | None = None,
    receipt_timezone: tzinfo | None = None,
    include_fixtures: bool = False,
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for record in records:
        if target_date is not None:
            record_day = _record_date(record.get("timestamp"), receipt_timezone=receipt_timezone)
            if record_day != target_date:
                continue
        item = normalize_stream_cutoff_record(record, source_path=source_path, include_fixtures=include_fixtures)
        if item is not None:
            normalized.append(item)
    return sorted(normalized, key=lambda item: item.get("timestamp") or "", reverse=True)


def iter_stream_cutoff_trace_files(
    trace_paths: Sequence[str | Path],
    *,
    target_date: date | None = None,
    receipt_timezone: tzinfo | None = None,
    include_fixtures: bool = False,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in trace_paths:
        path_obj = Path(path)
        records = iter_jsonl_trace_records([path_obj])
        rows.extend(
            iter_stream_cutoff_records(
                records,
                source_path=path_obj,
                target_date=target_date,
                receipt_timezone=receipt_timezone,
                include_fixtures=include_fixtures,
            )
        )
    return sorted(rows, key=lambda item: item.get("timestamp") or "", reverse=True)


def summarize_stream_cutoffs(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    fault_domains = Counter(str(row.get("fault_domain") or "unknown") for row in rows)
    cutoff_kinds = Counter(str(row.get("cutoff_kind") or "unknown") for row in rows)
    providers = Counter(str(row.get("provider") or "unknown") for row in rows)
    transports = Counter(str(row.get("provider_transport") or "unknown") for row in rows)
    return {
        "count": len(rows),
        "fault_domains": dict(fault_domains),
        "cutoff_kinds": dict(cutoff_kinds),
        "providers": dict(providers),
        "provider_transports": dict(transports),
    }



def _record_response_id(record: Mapping[str, Any]) -> str | None:
    message = _record_message(record)
    return (
        coerce_optional_text(record.get("response_id"))
        or coerce_optional_text(record.get("openai_response_id"))
        or _regex_value(_RESPONSE_ID_RE, message)
    )


def _record_execution_id(record: Mapping[str, Any]) -> str | None:
    return coerce_optional_text(record.get("execution_id")) or _regex_value(_EXECUTION_ID_RE, _record_message(record))


def _record_matches_cutoff_identity(record: Mapping[str, Any], cutoff_row: Mapping[str, Any]) -> bool:
    cutoff_response_id = coerce_optional_text(cutoff_row.get("response_id"))
    if cutoff_response_id and _record_response_id(record) == cutoff_response_id:
        return True
    cutoff_execution_id = coerce_optional_text(cutoff_row.get("execution_id"))
    if cutoff_execution_id and _record_execution_id(record) == cutoff_execution_id:
        return True
    return False


def _sort_trace_records(records: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return sorted(records, key=lambda item: coerce_optional_text(item.get("timestamp")) or "")


def _records_not_after_cutoff(
    records: Iterable[Mapping[str, Any]],
    cutoff_row: Mapping[str, Any],
) -> list[Mapping[str, Any]]:
    cutoff_timestamp = coerce_optional_text(cutoff_row.get("timestamp"))
    matched = [record for record in records if _record_matches_cutoff_identity(record, cutoff_row)]
    if not cutoff_timestamp:
        return _sort_trace_records(matched)
    before_or_equal = [
        record for record in matched if (coerce_optional_text(record.get("timestamp")) or "") <= cutoff_timestamp
    ]
    return _sort_trace_records(before_or_equal or matched)


def _extract_trace_last_upstream_event(record: Mapping[str, Any]) -> str | None:
    message = _record_message(record)
    return (
        _first_text_field(record, "last_upstream_event", "last_upstream_event_type", "provider_event_type")
        or _regex_value(_LAST_UPSTREAM_EVENT_RE, message)
    )


def _extract_trace_terminal_event_type(record: Mapping[str, Any]) -> str | None:
    event_type = _first_text_field(record, "terminal_event_type") or _regex_value(
        _TERMINAL_EVENT_TYPE_RE, _record_message(record)
    )
    if event_type:
        return event_type
    upstream_event = _extract_trace_last_upstream_event(record)
    if upstream_event in _TERMINAL_RESPONSE_EVENT_TYPES:
        return upstream_event
    return None


def _extract_trace_websocket_close(record: Mapping[str, Any]) -> tuple[str | None, str | None]:
    message = _record_message(record)
    code = (
        _first_text_field(record, "websocket_close_code", "codex_websocket_close_code")
        or _regex_value(_WEBSOCKET_CLOSE_CODE_RE, message)
    )
    reason = (
        _first_text_field(record, "websocket_close_reason", "codex_websocket_close_reason")
        or _regex_value(_WEBSOCKET_CLOSE_REASON_RE, message)
    )
    return code, reason


def _enrich_stream_cutoff_row_from_trace_context(
    row: Mapping[str, Any],
    trace_records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    enriched = dict(row)
    related_records = _records_not_after_cutoff(trace_records, row)
    if not related_records:
        return enriched

    if not coerce_optional_text(enriched.get("last_upstream_event")):
        for record in reversed(related_records):
            upstream_event = _extract_trace_last_upstream_event(record)
            if upstream_event:
                enriched["last_upstream_event"] = upstream_event
                enriched["last_upstream_event_timestamp"] = coerce_optional_text(record.get("timestamp"))
                break

    if enriched.get("terminal_event_observed") is None:
        for record in reversed(related_records):
            terminal_type = _extract_trace_terminal_event_type(record)
            if terminal_type:
                enriched["terminal_event_observed"] = True
                enriched["terminal_event_type"] = terminal_type
                break
        if enriched.get("terminal_event_observed") is None:
            enriched["terminal_event_observed"] = False
    if not coerce_optional_text(enriched.get("terminal_event_type")):
        for record in reversed(related_records):
            terminal_type = _extract_trace_terminal_event_type(record)
            if terminal_type:
                enriched["terminal_event_type"] = terminal_type
                break

    if not coerce_optional_text(enriched.get("websocket_close_code")) and not coerce_optional_text(
        enriched.get("websocket_close_reason")
    ):
        for record in reversed(related_records):
            code, reason = _extract_trace_websocket_close(record)
            if code or reason:
                enriched["websocket_close_code"] = code
                enriched["websocket_close_reason"] = reason
                break

    if not coerce_optional_text(enriched.get("canonical_turn_transcript_status")):
        for record in reversed(related_records):
            status = _canonical_turn_transcript_status(record, _record_message(record))
            if status:
                enriched["canonical_turn_transcript_status"] = status
                break

    if not coerce_optional_text(enriched.get("studio_display_status")):
        for record in reversed(related_records):
            status = _studio_display_status(record, _record_message(record))
            if status:
                enriched["studio_display_status"] = status
                break

    return enriched


def _format_receipt_value(value: Any) -> str:
    text = coerce_optional_text(value)
    if not text:
        return "unknown"
    return text.replace("\n", " ").replace("\r", " ").strip()


def _format_terminal_event(row: Mapping[str, Any]) -> str:
    observed = _coerce_bool(row.get("terminal_event_observed"))
    event_type = coerce_optional_text(row.get("terminal_event_type"))
    if observed is True:
        return f"observed:{event_type or 'unknown'}"
    if observed is False:
        return f"missing:{event_type or 'none'}"
    if event_type:
        return f"observed:{event_type}"
    return "unknown"


def _format_socket_close(row: Mapping[str, Any]) -> str:
    code = coerce_optional_text(row.get("websocket_close_code"))
    reason = coerce_optional_text(row.get("websocket_close_reason"))
    if code and reason:
        return f"code:{code},reason:{reason}"
    if code:
        return f"code:{code}"
    if reason:
        return f"reason:{reason}"
    return "unknown"


def build_stream_cutoff_one_line_receipt(row: Mapping[str, Any] | None) -> str:
    """Render one compact diagnostic receipt for the latest cutoff case."""

    if row is None:
        return "STREAM_CUTOFF_RECEIPT status=no_cutoff_evidence"
    return " ".join(
        [
            "STREAM_CUTOFF_RECEIPT",
            f"time={_format_receipt_value(row.get('timestamp'))}",
            f"fault={_format_receipt_value(row.get('fault_domain'))}",
            f"kind={_format_receipt_value(row.get('cutoff_kind'))}",
            f"provider={_format_receipt_value(row.get('provider'))}",
            f"transport={_format_receipt_value(row.get('provider_transport') or row.get('active_transport'))}",
            f"model={_format_receipt_value(row.get('model'))}",
            f"response_id={_format_receipt_value(row.get('response_id'))}",
            f"execution_id={_format_receipt_value(row.get('execution_id'))}",
            f"response_status={_format_receipt_value(row.get('response_status'))}",
            f"last_upstream_event={_format_receipt_value(row.get('last_upstream_event'))}",
            f"socket_close={_format_socket_close(row)}",
            f"terminal_event={_format_terminal_event(row)}",
            f"canonical_turn_transcript={_format_receipt_value(row.get('canonical_turn_transcript_status'))}",
            f"studio_display={_format_receipt_value(row.get('studio_display_status'))}",
            f"emitted_payloads={_format_receipt_value(row.get('emitted_payload_count'))}",
            f"retry={_format_receipt_value(row.get('retry_decision'))}",
            f"source={_format_receipt_value(row.get('source_path'))}",
        ]
    )


def _load_trace_records_with_sources(
    trace_paths: Sequence[str | Path],
    *,
    read_stats: TraceReadStats | None = None,
    target_date: date | None = None,
    receipt_timezone: tzinfo | None = None,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in trace_paths:
        path_obj = Path(path)
        for record in iter_jsonl_trace_records([path_obj], stats=read_stats):
            if target_date is not None:
                record_day = _record_date(record.get("timestamp"), receipt_timezone=receipt_timezone)
                if record_day != target_date:
                    continue
            next_record = dict(record)
            next_record.setdefault("source_path", str(path_obj))
            records.append(next_record)
    return records


def diagnose_latest_stream_cutoff_receipt(
    *,
    trace_paths: Sequence[str | Path] | None = None,
    root: str | Path | None = None,
    target_date: date | None = None,
    timezone_name: str | None = None,
    include_fixtures: bool = False,
) -> dict[str, Any]:
    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    runtime_root = resolve_warning_trace_runtime_root(root)
    resolved_paths = list(trace_paths or resolve_default_warning_trace_files(root=runtime_root, receipt_date=target_date, timezone_name=timezone_name))
    read_stats = TraceReadStats()
    trace_records = _load_trace_records_with_sources(
        resolved_paths,
        read_stats=read_stats,
        target_date=target_date,
        receipt_timezone=receipt_tz,
    )
    rows = iter_stream_cutoff_records(trace_records, include_fixtures=include_fixtures)
    latest = _enrich_stream_cutoff_row_from_trace_context(rows[0], trace_records) if rows else None
    return {
        "trace_paths": [str(path) for path in resolved_paths],
        "row": latest,
        "receipt": build_stream_cutoff_one_line_receipt(latest) + " | " + source_integrity_summary(read_stats.as_dict()),
        "source_integrity": read_stats.as_dict(),
    }


def _format_counter(counter: Mapping[str, Any] | None) -> str:
    if not counter:
        return "-"
    return ", ".join(f"`{key}`×{value}" for key, value in sorted(counter.items()))


def _escape_table_text(value: Any, *, max_chars: int | None = None) -> str:
    text = coerce_optional_text(value) or "-"
    if max_chars is not None and len(text) > max_chars:
        text = text[: max(0, max_chars - 1)].rstrip() + "…"
    return text.replace("|", "\\|")


def build_stream_cutoff_report(
    rows: Sequence[Mapping[str, Any]],
    *,
    trace_paths: Sequence[str | Path] = (),
    limit: int = 20,
) -> str:
    summary = summarize_stream_cutoffs(rows)
    lines = [
        "# Stream Cutoff Diagnostic Report",
        "",
        "## Scope",
        "- Inputs: existing engine problem/observability JSONL traces only.",
        "- Purpose: classify whether a stream cutoff is provider/network transport, provider API, KAIT internal, or unknown.",
        "- Storage authority: none; this is a derived read model.",
        "",
        "## Summary",
        f"- Matched cutoff rows: {summary['count']}",
        f"- Fault domains: {_format_counter(summary['fault_domains'])}",
        f"- Cutoff kinds: {_format_counter(summary['cutoff_kinds'])}",
        f"- Providers: {_format_counter(summary['providers'])}",
        f"- Provider transports: {_format_counter(summary['provider_transports'])}",
    ]
    if trace_paths:
        lines.append("- Sources:")
        for path in trace_paths:
            lines.append(f"  - `{Path(path)}`")
    lines.extend(["", "## Recent cutoffs", ""])
    if not rows:
        lines.append("No stream cutoff evidence found in the selected traces.")
        return "\n".join(lines).rstrip() + "\n"

    lines.append(
        "| Time | Fault domain | Kind | Provider | Transport | Model | Response | Status | Emitted | Recovery | Evidence |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---:|---|---|")
    for row in rows[: max(0, int(limit))]:
        evidence = row.get("evidence")
        evidence_text = "; ".join(str(item) for item in evidence[:3]) if isinstance(evidence, list) else "-"
        recovery = row.get("same_response_recovery_result") or row.get("terminal_recovery_skip_reason") or row.get("retry_decision")
        lines.append(
            "| {time} | `{fault}` | `{kind}` | `{provider}` | `{transport}` | `{model}` | `{response}` | `{status}` | {emitted} | `{recovery}` | {evidence} |".format(
                time=_escape_table_text(row.get("timestamp")),
                fault=_escape_table_text(row.get("fault_domain")),
                kind=_escape_table_text(row.get("cutoff_kind")),
                provider=_escape_table_text(row.get("provider")),
                transport=_escape_table_text(row.get("provider_transport")),
                model=_escape_table_text(row.get("model")),
                response=_escape_table_text(row.get("response_id")),
                status=_escape_table_text(row.get("response_status")),
                emitted=row.get("emitted_payload_count") if row.get("emitted_payload_count") is not None else "-",
                recovery=_escape_table_text(recovery),
                evidence=_escape_table_text(evidence_text, max_chars=240),
            )
        )
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def diagnose_stream_cutoff_trace_files(
    *,
    trace_paths: Sequence[str | Path] | None = None,
    root: str | Path | None = None,
    target_date: date | None = None,
    timezone_name: str | None = None,
    limit: int = 20,
    include_fixtures: bool = False,
) -> dict[str, Any]:
    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    runtime_root = resolve_warning_trace_runtime_root(root)
    resolved_paths = list(trace_paths or resolve_default_warning_trace_files(root=runtime_root, receipt_date=target_date, timezone_name=timezone_name))
    rows = iter_stream_cutoff_trace_files(
        resolved_paths,
        target_date=target_date,
        receipt_timezone=receipt_tz,
        include_fixtures=include_fixtures,
    )
    markdown = build_stream_cutoff_report(rows, trace_paths=resolved_paths, limit=limit)
    return {
        "trace_paths": [str(path) for path in resolved_paths],
        "summary": summarize_stream_cutoffs(rows),
        "rows": rows[: max(0, int(limit))],
        "markdown": markdown,
    }


def write_stream_cutoff_report(
    *,
    output_path: str | Path,
    trace_paths: Sequence[str | Path] | None = None,
    root: str | Path | None = None,
    target_date: date | None = None,
    timezone_name: str | None = None,
    limit: int = 20,
    include_fixtures: bool = False,
) -> dict[str, Any]:
    result = diagnose_stream_cutoff_trace_files(
        trace_paths=trace_paths,
        root=root,
        target_date=target_date,
        timezone_name=timezone_name,
        limit=limit,
        include_fixtures=include_fixtures,
    )
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(str(result["markdown"]), encoding="utf-8")
    return {**result, "output_path": str(destination)}


__all__ = [
    "build_stream_cutoff_one_line_receipt",
    "build_stream_cutoff_report",
    "diagnose_latest_stream_cutoff_receipt",
    "diagnose_stream_cutoff_trace_files",
    "iter_stream_cutoff_records",
    "iter_stream_cutoff_trace_files",
    "normalize_stream_cutoff_record",
    "summarize_stream_cutoffs",
    "write_stream_cutoff_report",
]
