"""Response-mode control exceptions and output-presence predicates."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.content import ensure_ucf, extract_text, to_content_parts
from kait_os_main.core.common.enums import SegmentType

_REASONING_ONLY_PART_TYPES = frozenset({"thinking", "reasoning", "tool_use"})
_NON_OUTPUT_SEGMENT_TYPES = frozenset(
    {
        SegmentType.THINKING.value,
        SegmentType.PERCEPTION_LOG.value,
        SegmentType.PROCESSOR_START.value,
        SegmentType.STREAM_INVALIDATION.value,
        SegmentType.TOOL_CALL.value,
        SegmentType.TOOL_OUTPUT.value,
        SegmentType.NATIVE_TOOL_CALL.value,
        SegmentType.NATIVE_TOOL_RESULT.value,
    }
)


class NoFinalResponseTokenError(RuntimeError):
    """Raised when a model call ends without any final assistant output token.

    This is a Layer 1 control exception.  It is intentionally not provider-
    specific: response modes detect the missing final output boundary, and the
    LLM processor pipeline decides whether to append a continuation request and
    retry the same turn.
    """

    def __init__(self, message: str | None = None, *, diagnostics: dict[str, Any] | None = None) -> None:
        super().__init__(message or "LLM response ended without a final assistant output token")
        self.diagnostics = dict(diagnostics or {})

    def to_details(self) -> dict[str, Any]:
        return dict(self.diagnostics)


class MaterializedProviderStreamError(RuntimeError):
    """Typed terminal outcome for a provider failure emitted as ``stream_error``.

    Some streaming transports materialize failure metadata instead of raising.
    The execution pipeline must still record a failed OAuth attempt and must not
    treat normal iterator exhaustion as provider success.
    """

    def __init__(self, receipt: dict[str, Any]) -> None:
        self.receipt = dict(receipt or {})
        provider_error_code = str(
            self.receipt.get("provider_error_code") or self.receipt.get("code") or ""
        ).strip().lower()
        self.provider_error_code = provider_error_code or None
        self.code = self.provider_error_code
        status_code = self.receipt.get("status_code")
        self.status_code = status_code if type(status_code) is int and status_code > 0 else None
        super().__init__(
            str(self.receipt.get("error") or "Provider stream ended with a materialized error")
        )


class ProviderStreamErrorBeforePayloadError(MaterializedProviderStreamError):
    """Replay-safe materialized stream failure before user-visible payload."""

    @classmethod
    def matches_receipt(cls, receipt: Any) -> bool:
        if not isinstance(receipt, dict):
            return False
        emitted_payload_count = receipt.get("emitted_payload_count")
        return bool(
            str(receipt.get("type") or "stream_error").strip().lower() == "stream_error"
            and type(emitted_payload_count) is int
            and emitted_payload_count == 0
            and receipt.get("partial_output_preserved") is False
            and receipt.get("safe_to_non_stream_recreate") is True
        )

    def to_terminal_receipt(self, *, retry_state: dict[str, int] | None = None) -> dict[str, Any]:
        receipt = dict(self.receipt)
        state = {
            str(key): int(value)
            for key, value in (retry_state or {}).items()
            if isinstance(value, int) and value >= 0
        }
        receipt.update(
            {
                "type": "stream_error",
                "execution_pipeline_retry_exhausted": True,
                "execution_pipeline_retry_state": state,
            }
        )
        return receipt


def is_complete_openai_overload_retry_exhaustion_receipt(receipt: Any) -> bool:
    """Validate the complete provider-owned pre-payload overload receipt."""

    if not isinstance(receipt, dict):
        return False

    attempt_count = receipt.get("provider_retry_attempt_count")
    reason_attempt_count = receipt.get("provider_retry_reason_attempt_count")
    retry_limit = receipt.get("provider_retry_limit")
    if not all(
        type(value) is int and value >= 0
        for value in (attempt_count, reason_attempt_count, retry_limit)
    ):
        return False
    if attempt_count < reason_attempt_count:
        return False

    attempt_budget_exhausted = receipt.get("provider_retry_attempt_budget_exhausted")
    wall_clock_budget_exhausted = receipt.get("provider_retry_wall_clock_budget_exhausted")
    if type(attempt_budget_exhausted) is not bool or type(wall_clock_budget_exhausted) is not bool:
        return False
    expected_exhaustion_reason = {
        (True, False): "attempt_budget",
        (False, True): "wall_clock_budget",
        (True, True): "attempt_and_wall_clock_budget",
    }.get((attempt_budget_exhausted, wall_clock_budget_exhausted))
    if expected_exhaustion_reason is None:
        return False
    if (
        str(receipt.get("provider_retry_budget_exhaustion_reason") or "").strip().lower()
        != expected_exhaustion_reason
    ):
        return False
    if attempt_budget_exhausted != (reason_attempt_count >= retry_limit):
        return False

    emitted_payload_count = receipt.get("emitted_payload_count")
    return bool(
        str(receipt.get("type") or "").strip().lower() == "stream_error"
        and str(receipt.get("reason") or "").strip().lower() == "provider_api_retry_exhausted"
        and str(receipt.get("provider") or "").strip().lower() == "openai"
        and str(receipt.get("provider_error_code") or "").strip().lower()
        == "server_is_overloaded"
        and str(receipt.get("provider_retry_reason") or "").strip().lower() == "overload"
        and receipt.get("provider_retry_exhausted") is True
        and str(receipt.get("stream_cutoff_fault_domain") or "").strip().lower()
        == "provider_api"
        and str(receipt.get("stream_cutoff_kind") or "").strip().lower()
        == "provider_api_retry_exhausted_before_payload"
        and type(emitted_payload_count) is int
        and emitted_payload_count == 0
        and receipt.get("partial_output_preserved") is False
        and receipt.get("safe_to_non_stream_recreate") is True
    )


class ProviderRetryExhaustedBeforePayloadError(RuntimeError):
    """Carry a provider-owned retry receipt to the execution retry owner.

    The provider has exhausted only its internal pre-payload budget.  No
    assistant output or tool side effect has crossed the replay cliff, so the
    execution pipeline may still apply fallback-model and outer overload retry
    policy.  The receipt is terminalized only after that outer policy declines.
    """

    def __init__(self, receipt: dict[str, Any]) -> None:
        self.receipt = dict(receipt or {})
        provider_error_code = str(self.receipt.get("provider_error_code") or "").strip().lower()
        self.provider_error_code = provider_error_code or None
        self.code = self.provider_error_code
        status_code = self.receipt.get("status_code")
        self.status_code = status_code if isinstance(status_code, int) else None
        super().__init__(
            str(self.receipt.get("error") or "Provider retry exhausted before payload")
        )

    @classmethod
    def matches_receipt(cls, receipt: Any) -> bool:
        return is_complete_openai_overload_retry_exhaustion_receipt(receipt)

    def to_terminal_receipt(self, *, retry_state: dict[str, int] | None = None) -> dict[str, Any]:
        receipt = dict(self.receipt)
        state = {
            str(key): int(value)
            for key, value in (retry_state or {}).items()
            if isinstance(value, int) and value >= 0
        }
        receipt.update(
            {
                "type": "stream_error",
                "execution_pipeline_retry_exhausted": True,
                "execution_pipeline_retry_state": state,
                "execution_pipeline_fallback_model_attempt_count": int(
                    state.get("fallback_model", 0)
                ),
                "execution_pipeline_overload_retry_attempt_count": int(
                    state.get("overload_retry", 0)
                ),
            }
        )
        return receipt


def has_final_assistant_output_segments(segments: Any) -> bool:
    """Return True when live cognitive segments contain user-visible output."""

    if not isinstance(segments, list):
        return False
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        segment_type = str(segment.get("type") or "").strip().lower()
        if not segment_type or segment_type in _NON_OUTPUT_SEGMENT_TYPES:
            continue
        if segment_type == SegmentType.CONTENT.value:
            if extract_text(segment.get("text") or segment.get("content")).strip():
                return True
            continue
        return True
    return False


def has_final_assistant_output_content(value: Any) -> bool:
    """Return True when content contains non-reasoning final assistant output.

    Reasoning/thinking/tool_use blocks are important continuity artifacts, but
    they are not final user-facing answer tokens.  Media or other non-text
    payloads count as output so media-generation turns are not retried merely
    because they do not carry text tokens.
    """

    normalized = ensure_ucf(value)
    if isinstance(normalized, str):
        return bool(extract_text(normalized).strip())

    for part in to_content_parts(normalized):
        if not isinstance(part, dict):
            if extract_text(part).strip():
                return True
            continue

        part_type = str(part.get("type") or "").strip().lower()
        if part_type in _REASONING_ONLY_PART_TYPES:
            continue
        if part_type == "text":
            if extract_text(part.get("text")).strip():
                return True
            continue
        if part_type:
            return True

    return False
