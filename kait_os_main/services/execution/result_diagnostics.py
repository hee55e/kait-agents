"""Execution result identity and bounded failure diagnostics.

Own first-error accumulation, secondary diagnostic limits, nested provider
receipt projection and canonical interruption error merging. Runner/terminal
owners control publication, state transitions and transactions. JSON payload
identity is diagnostic/worker-result identity, not a durable transition receipt.
"""
from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass

from kait_os_main.core.common.error_taxonomy import classify_error_value
from kait_os_main.utils.json_utils import safe_json_dumps


def stable_payload_digest(value: object) -> str:
    try:
        encoded = safe_json_dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except Exception:
        encoded = json.dumps({"_non_serializable_type": type(value).__name__}, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


_PIPELINE_INTERRUPTED_CANONICAL_ERROR_INFO_KEYS = {
    "reason",
    "reason_category",
    "source",
    "stream_error",
    "message",
}


_PROVIDER_RETRY_TERMINAL_FLATTEN_KEYS = (
    "provider",
    "provider_error_code",
    "provider_retry_reason",
    "provider_retry_attempt_count",
    "provider_retry_reason_attempt_count",
    "provider_retry_limit",
    "provider_retry_elapsed_seconds",
    "provider_retry_projected_elapsed_seconds",
    "provider_retry_wall_clock_seconds",
    "provider_retry_exhausted",
    "provider_retry_attempt_budget_exhausted",
    "provider_retry_wall_clock_budget_exhausted",
    "provider_retry_budget_exhaustion_reason",
    "stream_cutoff_fault_domain",
    "stream_cutoff_kind",
    "emitted_payload_count",
    "partial_output_preserved",
    "safe_to_non_stream_recreate",
)


def is_empty_error_info_value(value: object) -> bool:
    return value is None or value == "" or value == []


def augment_terminal_error_info(error_info: dict[str, object] | None) -> dict[str, object] | None:
    """Attach shared taxonomy fields and project an authoritative nested retry receipt."""
    if not isinstance(error_info, dict):
        return error_info

    augmented = dict(error_info)
    classification_source: dict[str, object] = augmented
    stream_error = augmented.get("stream_error")
    if isinstance(stream_error, dict):
        for key in _PROVIDER_RETRY_TERMINAL_FLATTEN_KEYS:
            value = stream_error.get(key)
            if not is_empty_error_info_value(value):
                # ``stream_error`` is the durable provider receipt.  object flat
                # copy is only a projection for consumers, so stale/conflicting
                # top-level values must not outrank the nested source of truth.
                augmented[key] = copy.deepcopy(value)
        receipt_reason = stream_error.get("reason")
        if str(receipt_reason or "").strip().lower() == "provider_api_retry_exhausted":
            augmented["provider_retry_receipt_reason"] = copy.deepcopy(receipt_reason)
        if not augmented.get("error_category"):
            classification_source = dict(stream_error)
            for key in (
                "message",
                "reason",
                "type",
                "code",
                "error_code",
                "provider_error_code",
                "error",
                "detail",
            ):
                if key in augmented and key not in classification_source:
                    classification_source[key] = augmented.get(key)

    classification = classify_error_value(classification_source)
    augmented.setdefault("error_category", classification.category.value)
    augmented.setdefault("error_type", classification.error_type)
    if "recoverable" not in augmented and classification.recoverable is not None:
        augmented["recoverable"] = classification.recoverable
    termination = stream_error.get("processor_termination") if isinstance(stream_error, dict) else None
    if (
        isinstance(termination, dict)
        and termination.get("termination_owner") == "execution_pipeline"
        and termination.get("current_runtime") is True
        and termination.get("recoverable") is False
    ):
        # Generic transport taxonomy cannot reopen an exhausted current runtime.
        # This flat field projects the nested termination, not a new retry policy.
        augmented["recoverable"] = False
    return augmented


def merge_pipeline_interrupted_error_info(
    canonical_error_info: dict[str, object],
    payload_error_info: dict[str, object] | None,
) -> dict[str, object]:
    """Merge payload diagnostics without allowing event payloads to hide the stop owner."""
    merged = dict(canonical_error_info)
    if not isinstance(payload_error_info, dict):
        return merged

    for key, value in payload_error_info.items():
        if is_empty_error_info_value(value):
            continue
        existing_value = merged.get(key)
        if key in _PIPELINE_INTERRUPTED_CANONICAL_ERROR_INFO_KEYS:
            if not is_empty_error_info_value(existing_value) and existing_value != value:
                raise ValueError(
                    "pipeline_interrupted error_info conflict: "
                    f"key={key} canonical={existing_value!r} payload={value!r}"
                )
            merged[key] = value
            continue
        merged[key] = value
    return merged


def build_pipeline_error_event_info(primary_error_payload: dict[str, object] | None) -> dict[str, object]:
    error_info: dict[str, object] = {"reason": "pipeline_error_event"}
    if not isinstance(primary_error_payload, dict):
        return error_info

    event_payload = copy.deepcopy(primary_error_payload)
    if event_payload:
        error_info["event_payload"] = event_payload

    for message_key in ("raw_error", "error_message", "error", "message"):
        value = primary_error_payload.get(message_key)
        if not is_empty_error_info_value(value):
            error_info["message"] = str(value)
            break

    for key, value in primary_error_payload.items():
        if key == "message" or is_empty_error_info_value(value):
            continue
        if key not in error_info:
            error_info[key] = copy.deepcopy(value)

    return error_info


_MAX_SECONDARY_EXECUTION_FAILURES = 8


_MAX_SECONDARY_EXECUTION_FAILURE_PAYLOAD_BYTES = 4096


_MAX_SECONDARY_EXECUTION_FAILURE_MESSAGE_CHARS = 1024


_SECONDARY_EXECUTION_FAILURE_SUMMARY_KEYS = (
    "raw_error",
    "error_message",
    "error",
    "message",
    "type",
    "error_type",
    "code",
    "error_code",
    "provider_error_code",
    "provider",
    "request_id",
    "param",
    "reason",
)


def bounded_secondary_failure_text(value: object, *, max_chars: int) -> str:
    text = str(value)
    if len(text) <= max_chars:
        return text
    return f"{text[:max_chars]}...[truncated {len(text) - max_chars} chars]"


def serialized_payload_size_bytes(value: object) -> int:
    try:
        serialized = safe_json_dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except Exception:
        serialized = repr(value)
    return len(serialized.encode("utf-8", errors="replace"))


def bounded_secondary_failure_event_payload(payload: dict[str, object]) -> dict[str, object]:
    captured = copy.deepcopy(payload)
    original_size_bytes = serialized_payload_size_bytes(captured)
    if original_size_bytes <= _MAX_SECONDARY_EXECUTION_FAILURE_PAYLOAD_BYTES:
        return captured

    summary: dict[str, object] = {
        "_truncated": True,
        "_original_size_bytes": original_size_bytes,
        "_sha256": stable_payload_digest(captured),
    }
    for key in _SECONDARY_EXECUTION_FAILURE_SUMMARY_KEYS:
        value = captured.get(key)
        if is_empty_error_info_value(value):
            continue
        if isinstance(value, (str, int, float, bool)):
            summary[key] = bounded_secondary_failure_text(value, max_chars=256)

    provider_raw_error = captured.get("provider_raw_error")
    if isinstance(provider_raw_error, dict):
        provider_summary: dict[str, object] = {}
        for key in ("type", "message", "code", "error_code", "request_id"):
            value = provider_raw_error.get(key)
            if not is_empty_error_info_value(value):
                provider_summary[key] = bounded_secondary_failure_text(value, max_chars=256)
        if provider_summary:
            summary["provider_raw_error"] = provider_summary
    return summary


@dataclass
class ExecutionFailureAccumulator:
    """Preserve the first stream failure and retain later failures as bounded diagnostics."""

    primary_error_payload: dict[str, object] | None = None
    secondary_failures: tuple[dict[str, object], ...] = ()
    secondary_failures_dropped_count: int = 0

    @property
    def has_primary_failure(self) -> bool:
        return self.primary_error_payload is not None

    def _append_secondary_failure(self, failure: dict[str, object], *, preserve: bool = False) -> None:
        captured_failure = copy.deepcopy(failure)
        if len(self.secondary_failures) >= _MAX_SECONDARY_EXECUTION_FAILURES:
            self.secondary_failures_dropped_count += 1
            if preserve:
                self.secondary_failures = (*self.secondary_failures[:-1], captured_failure)
            return
        self.secondary_failures = (*self.secondary_failures, captured_failure)

    def capture_error_event(self, payload: dict[str, object] | None) -> None:
        captured_payload = copy.deepcopy(payload) if isinstance(payload, dict) else {}
        if self.primary_error_payload is None:
            self.primary_error_payload = captured_payload
            return

        diagnostic: dict[str, object] = {
            "source": "pipeline_error_event",
            "event_payload": bounded_secondary_failure_event_payload(captured_payload),
        }
        for message_key in ("raw_error", "error_message", "error", "message"):
            value = captured_payload.get(message_key)
            if not is_empty_error_info_value(value):
                diagnostic["message"] = bounded_secondary_failure_text(
                    value,
                    max_chars=_MAX_SECONDARY_EXECUTION_FAILURE_MESSAGE_CHARS,
                )
                break
        for type_key in ("type", "error_type"):
            value = captured_payload.get(type_key)
            if not is_empty_error_info_value(value):
                diagnostic["type"] = bounded_secondary_failure_text(value, max_chars=256)
                break
        self._append_secondary_failure(diagnostic)

    def capture_runner_exception(self, error: Exception) -> None:
        self._append_secondary_failure(
            {
                "source": "execution_runner_exception",
                "message": bounded_secondary_failure_text(
                    error,
                    max_chars=_MAX_SECONDARY_EXECUTION_FAILURE_MESSAGE_CHARS,
                ),
                "type": type(error).__name__,
            },
            preserve=True,
        )

    def build_error_info(self) -> dict[str, object]:
        error_info = build_pipeline_error_event_info(self.primary_error_payload)
        if self.secondary_failures:
            error_info["secondary_failures"] = [
                copy.deepcopy(failure) for failure in self.secondary_failures
            ]
        if self.secondary_failures_dropped_count:
            error_info["secondary_failures_dropped_count"] = self.secondary_failures_dropped_count
        return error_info
