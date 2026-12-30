"""Recursion-side post-tool provider stream recovery policy and orchestration.

Owner sentence: this module owns only the recursion lifecycle that requests, validates,
and settles a fresh tools-disabled final answer after a provider stream fails following
fully resolved tool results; Direct provider modules remain transport owners.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import Any
import logging

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.cognitive_segment import COGNITIVE_SEGMENTS_KEY, COGNITIVE_SEGMENTS_LOG_KEY
from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import clone_json_value
from .state import RecursionState


logger = logging.getLogger(f"{__package__}.loop_iteration_executor")

_POST_TOOL_PROVIDER_STREAM_RECOVERY_PROMPT = (
    "The previous provider response failed after the tool results were fully resolved. "
    "Produce the final answer now from the existing conversation and resolved tool results only. "
    "Do not call, repeat, or request any tool. Do not continue the failed provider response chain."
)

_VISIBLE_POST_TOOL_PROVIDER_STREAM_CONTINUATION_PROMPT = (
    "The previous provider response ended after already emitting a visible assistant answer prefix, "
    "and every tool or native action in that turn is fully resolved. Continue exactly from the end "
    "of that assistant prefix. Return only the missing suffix: do not repeat, quote, summarize, "
    "rephrase, or restart any part of the existing prefix. Do not call, repeat, or request any tool. "
    "Do not continue the failed provider response chain."
)

_POST_TOOL_PROVIDER_STREAM_RECOVERY_RETRY_CONFIG_KEYS = (
    "post_tool_provider_stream_recovery_retries",
    "max_post_tool_provider_stream_recovery_retries",
)

_DEFAULT_POST_TOOL_PROVIDER_STREAM_RECOVERY_RETRIES = 1

_REJECTED_GENERIC_FUNCTION_ACTIVITY_METADATA_KEYS = (
    "generic_function_call_activity_observed",
    "generic_function_call_ids",
    "generic_function_call_diagnostics",
)
_RECOVERY_PROVIDER_NAMES = frozenset({"openai", "openai-codex-oauth"})


@dataclass(frozen=True)
class RecoveryScheduleOutcome:
    scheduled: bool = False
    attempt: int = 0
    max_attempts: int = 0
    preserved_prefix: str = ""
    request_local_http_sse_requested: bool = False


@dataclass(frozen=True)
class RecoveryFailureOutcome:
    final_output_override: str | None = None


def message_is_post_tool_provider_stream_recovery(
    message: Any | None,
) -> bool:
    metadata = getattr(message, "metadata", None)
    return bool(
        isinstance(metadata, dict)
        and metadata.get("runtime_transition_reason")
        == RuntimeTransitionReason.POST_TOOL_PROVIDER_STREAM_RECOVERY.value
    )


def message_post_tool_provider_stream_recovery_attempt(message: Any | None) -> int | None:
    metadata = getattr(message, "metadata", None)
    if not isinstance(metadata, dict):
        return None
    raw_attempt = metadata.get("recovery_attempt")
    try:
        attempt = int(raw_attempt)
    except (TypeError, ValueError):
        return None
    return attempt if attempt > 0 else None


def build_post_tool_provider_stream_recovery_message(
    *,
    attempt: int,
    request_local_http_sse_requested: bool,
    preserved_prefix: str = "",
) -> Any:
    normalized_prefix = str(preserved_prefix or "")
    prompt = (
        _VISIBLE_POST_TOOL_PROVIDER_STREAM_CONTINUATION_PROMPT
        if normalized_prefix.strip()
        else _POST_TOOL_PROVIDER_STREAM_RECOVERY_PROMPT
    )
    recovery_mode = "visible_prefix_continuation" if normalized_prefix.strip() else "fresh_final_synthesis"
    metadata = {
        "kait_runtime_internal": True,
        "exclude_from_final_context": True,
        "exclude_from_canonical_turn_transcript": True,
        "exclude_from_compaction_original_user_prompt": True,
        "runtime_transition_reason": RuntimeTransitionReason.POST_TOOL_PROVIDER_STREAM_RECOVERY.value,
        "runtime_internal_kind": "post_tool_provider_stream_recovery",
        "recovery_attempt": attempt,
        "recovery_mode": recovery_mode,
        "disable_previous_response_id": True,
        "disable_tools_for_request": True,
    }
    if normalized_prefix.strip():
        metadata["preserved_prefix_length"] = len(normalized_prefix)
        metadata["preserved_prefix_sha256"] = sha256(normalized_prefix.encode("utf-8")).hexdigest()
    if request_local_http_sse_requested:
        metadata["disable_codex_websocket_for_request"] = True
    prompt_text = f"{prompt} Recovery attempt: {attempt}."
    if normalized_prefix.strip():
        prompt_text = (
            f"{prompt_text}\n\n<preserved_assistant_prefix>\n{normalized_prefix}\n</preserved_assistant_prefix>"
        )
    return Message(
        role="user",
        content=[{"type": "text", "text": prompt_text}],
        metadata=metadata,
    )


def recovery_segment_state_matches(
    segment_recorder: Any,
    *,
    expected_segments: tuple[Any, ...],
    expected_aliases: dict[Any, Any],
) -> bool:
    segments = getattr(segment_recorder, "cognitive_segments", None)
    aliases = getattr(segment_recorder, "_tool_segment_index", None)
    if not isinstance(segments, list) or len(segments) != len(expected_segments):
        return False
    if any(actual is not expected for actual, expected in zip(segments, expected_segments, strict=True)):
        return False
    if not isinstance(aliases, dict) or set(aliases) != set(expected_aliases):
        return False
    return all(aliases[key] is expected_aliases[key] for key in expected_aliases)


def pop_rejected_generic_function_activity_metadata(
    metadata: dict[str, Any],
) -> dict[str, Any]:
    observed = metadata.pop(_REJECTED_GENERIC_FUNCTION_ACTIVITY_METADATA_KEYS[0], None)
    raw_ids = metadata.pop(_REJECTED_GENERIC_FUNCTION_ACTIVITY_METADATA_KEYS[1], None)
    diagnostics = metadata.pop(_REJECTED_GENERIC_FUNCTION_ACTIVITY_METADATA_KEYS[2], None)
    normalized_ids = [str(item).strip() for item in raw_ids if str(item).strip()] if isinstance(raw_ids, list) else []
    diagnostic_count = 0
    if isinstance(diagnostics, dict):
        try:
            diagnostic_count = max(min(int(diagnostics.get("call_count") or 0), 1000000), 0)
        except (TypeError, ValueError):
            diagnostic_count = 0
    activity_observed = bool(observed or normalized_ids or isinstance(diagnostics, dict))
    if not activity_observed:
        return {}
    return {
        "activity_observed": True,
        "call_count": max(len(normalized_ids), diagnostic_count),
        "id_count": len(normalized_ids),
        "diagnostics_discarded": diagnostics is not None,
    }


def discard_rejected_generic_function_activity_metadata(
    message_metadata: dict[str, Any],
) -> dict[str, Any]:
    evidence_rows = [pop_rejected_generic_function_activity_metadata(message_metadata)]
    canonical_turn_transcript = message_metadata.get("canonical_turn_transcript")
    if isinstance(canonical_turn_transcript, list):
        for row in canonical_turn_transcript:
            if not isinstance(row, dict):
                continue
            evidence_rows.append(pop_rejected_generic_function_activity_metadata(row))
            row_metadata = row.get("metadata")
            if isinstance(row_metadata, dict):
                evidence_rows.append(pop_rejected_generic_function_activity_metadata(row_metadata))

    evidence_rows = [row for row in evidence_rows if row]
    if not evidence_rows:
        return {}
    return {
        "activity_observed": True,
        "call_count": max(int(row.get("call_count") or 0) for row in evidence_rows),
        "id_count": max(int(row.get("id_count") or 0) for row in evidence_rows),
        "diagnostics_discarded": any(row.get("diagnostics_discarded") is True for row in evidence_rows),
        "projection_count": len(evidence_rows),
    }


class PostToolProviderStreamRecovery:
    """Own the recursion policy lifecycle for post-tool provider stream recovery."""

    def __init__(self, *, messages: list[Message], recursion_state: RecursionState) -> None:
        self.messages = messages
        self.recursion_state = recursion_state
        self.retries = 0
        self.root_cause: dict[str, Any] | None = None
        self.history: list[dict[str, Any]] = []
        self.preserved_prefix = ""
        self.request_local_http_sse_requested = False

    def has_pending_call(self) -> bool:
        return bool(self.messages and message_is_post_tool_provider_stream_recovery(self.messages[-1]))

    def resolve_budget(self, processor_config: object) -> int:
        if not isinstance(processor_config, dict):
            return 0
        provider_name = str(processor_config.get("provider") or "").strip().lower()
        if provider_name not in _RECOVERY_PROVIDER_NAMES:
            return 0
        for key in _POST_TOOL_PROVIDER_STREAM_RECOVERY_RETRY_CONFIG_KEYS:
            if key not in processor_config:
                continue
            raw_value = processor_config.get(key)
            if isinstance(raw_value, bool):
                return _DEFAULT_POST_TOOL_PROVIDER_STREAM_RECOVERY_RETRIES if raw_value else 0
            try:
                return min(max(int(raw_value), 0), _DEFAULT_POST_TOOL_PROVIDER_STREAM_RECOVERY_RETRIES)
            except (TypeError, ValueError):
                return _DEFAULT_POST_TOOL_PROVIDER_STREAM_RECOVERY_RETRIES
        return _DEFAULT_POST_TOOL_PROVIDER_STREAM_RECOVERY_RETRIES

    def schedule(
        self, cycle: Any, *, max_attempts: int, stream_error: dict[str, Any] | None, codex_cutoff_verified: bool
    ) -> RecoveryScheduleOutcome:
        attempts = int(self.retries or 0)
        if attempts >= max_attempts or not isinstance(stream_error, dict):
            return RecoveryScheduleOutcome()
        attempt = attempts + 1
        preserved_prefix = extract_text(cycle.ai_text)
        if not preserved_prefix.strip() and cycle.ai_message is not None:
            preserved_prefix = extract_text(getattr(cycle.ai_message, "content", None))
        root_cause = clone_json_value(stream_error)
        root_cause.setdefault("partial_output_preserved", False)
        root_cause["final_output_preserved"] = bool(preserved_prefix.strip())
        self.retries = attempt
        self.root_cause = root_cause
        self.preserved_prefix = preserved_prefix
        self.request_local_http_sse_requested = codex_cutoff_verified
        self.history.append(
            {
                "stage": "scheduled",
                "attempt": attempt,
                "outcome": "visible_prefix_continuation_requested"
                if preserved_prefix.strip()
                else "fresh_final_synthesis_requested",
                "stream_cutoff_fault_domain": root_cause.get("stream_cutoff_fault_domain"),
                "stream_cutoff_kind": root_cause.get("stream_cutoff_kind"),
                "openai_response_id": root_cause.get("openai_response_id"),
                "request_local_http_sse_requested": codex_cutoff_verified,
                "preserved_prefix_length": len(preserved_prefix),
            }
        )
        return RecoveryScheduleOutcome(True, attempt, max_attempts, preserved_prefix, codex_cutoff_verified)

    def discard_rejected_output(self, cycle: Any, *, text_accumulator: object, segment_recorder: Any) -> dict[str, Any]:
        """Discard rejected recovery output and fail closed on segment cleanup."""
        rejected_text = extract_text(cycle.ai_text).strip()
        if (
            rejected_text
            and isinstance(text_accumulator, list)
            and text_accumulator
            and text_accumulator[-1] == rejected_text
        ):
            text_accumulator.pop()
        cycle.ai_text = ""
        cycle.ai_text_parts.clear()
        cycle.suppress_cognitive_segment_persistence = True
        message_tool_calls = getattr(cycle.ai_message, "tool_calls", None)
        cycle.post_tool_provider_stream_recovery_rejected_tool_call_count = max(
            len(cycle.tool_calls) if isinstance(cycle.tool_calls, list) else 0,
            len(message_tool_calls) if isinstance(message_tool_calls, list) else 0,
        )
        cycle.tool_calls = []
        cycle.post_tool_provider_stream_recovery_rejected_generic_activity = {}
        if cycle.ai_message is not None:
            cycle.ai_message.content = ""
            cycle.ai_message.tool_calls = []
            message_metadata = getattr(cycle.ai_message, "metadata", None)
            if isinstance(message_metadata, dict):
                message_metadata.pop(COGNITIVE_SEGMENTS_KEY, None)
                message_metadata.pop(COGNITIVE_SEGMENTS_LOG_KEY, None)
                cycle.post_tool_provider_stream_recovery_rejected_generic_activity = (
                    discard_rejected_generic_function_activity_metadata(message_metadata)
                )
                trusted_canonical = (
                    cycle.post_tool_provider_stream_recovery_trusted_canonical_turn_transcript
                    if cycle.post_tool_provider_stream_recovery_snapshot_captured
                    else None
                )
                if trusted_canonical is not None:
                    message_metadata["canonical_turn_transcript"] = clone_json_value(trusted_canonical)
                else:
                    message_metadata.pop("canonical_turn_transcript", None)

        cleanup: dict[str, Any] = {
            "segment_start_index": cycle.segment_start_index,
            "rollback_attempted": False,
            "rollback_succeeded": False,
            "fallback_clear_attempted": False,
            "fallback_clear_succeeded": False,
            "cleanup_succeeded": True,
        }
        if segment_recorder is None:
            cleanup["sequence_high_water_observed"] = False
            cleanup["cleanup_mode"] = "no_segment_recorder"
            cycle.post_tool_provider_stream_recovery_cleanup = cleanup
            return cleanup

        segments = getattr(segment_recorder, "cognitive_segments", None)
        aliases = getattr(segment_recorder, "_tool_segment_index", None)
        sequence_high_water_observed = hasattr(segment_recorder, "_turn_item_seq")
        sequence_high_water = getattr(segment_recorder, "_turn_item_seq", None)
        cleanup["sequence_high_water_observed"] = sequence_high_water_observed
        trusted_segments = cycle.post_tool_provider_stream_recovery_trusted_segments
        trusted_aliases = cycle.post_tool_provider_stream_recovery_trusted_aliases
        snapshot_state_available = bool(
            cycle.post_tool_provider_stream_recovery_snapshot_captured
            and isinstance(trusted_segments, tuple)
            and isinstance(trusted_aliases, dict)
        )
        cleanup["trusted_snapshot_captured"] = cycle.post_tool_provider_stream_recovery_snapshot_captured
        cleanup["trusted_snapshot_state_available"] = snapshot_state_available

        if snapshot_state_available:
            cleanup["rollback_attempted"] = True
            try:
                segment_recorder.cognitive_segments = list(trusted_segments)
                segment_recorder._tool_segment_index = dict(trusted_aliases)
                rollback_returned = True
            except Exception:
                logger.exception(
                    "[Recursion] Recovery trusted snapshot restore raised; attempting fail-closed full clear"
                )
                rollback_returned = False
            cleanup["rollback_returned"] = rollback_returned
            cleanup["rollback_sequence_preserved"] = bool(
                not sequence_high_water_observed
                or getattr(segment_recorder, "_turn_item_seq", None) == sequence_high_water
            )
            cleanup["rollback_postcondition_satisfied"] = bool(
                rollback_returned
                and cleanup["rollback_sequence_preserved"]
                and recovery_segment_state_matches(
                    segment_recorder,
                    expected_segments=trusted_segments,
                    expected_aliases=trusted_aliases,
                )
            )
            cleanup["rollback_succeeded"] = cleanup["rollback_postcondition_satisfied"]
            cleanup["trusted_segment_count"] = len(trusted_segments)
        else:
            expected_segments = (
                tuple(segments[: cycle.segment_start_index])
                if type(cycle.segment_start_index) is int
                and isinstance(segments, list)
                and 0 <= cycle.segment_start_index <= len(segments)
                else ()
            )
            expected_aliases = (
                {key: value for key, value in aliases.items() if any(value is segment for segment in expected_segments)}
                if isinstance(aliases, dict)
                else {}
            )
            boundary_valid = bool(
                type(cycle.segment_start_index) is int
                and isinstance(segments, list)
                and 0 <= cycle.segment_start_index <= len(segments)
            )
            rollback_segments = getattr(segment_recorder, "rollback_cognitive_segments", None)
            if callable(rollback_segments):
                cleanup["rollback_attempted"] = True
                try:
                    rollback_returned = rollback_segments(cycle.segment_start_index)
                except Exception:
                    logger.exception("[Recursion] Recovery segment rollback raised; attempting fail-closed full clear")
                    rollback_returned = False
                cleanup["rollback_returned"] = rollback_returned is True
                cleanup["rollback_sequence_preserved"] = bool(
                    not sequence_high_water_observed
                    or getattr(segment_recorder, "_turn_item_seq", None) == sequence_high_water
                )
                cleanup["rollback_postcondition_satisfied"] = bool(
                    boundary_valid
                    and rollback_returned is True
                    and cleanup["rollback_sequence_preserved"]
                    and recovery_segment_state_matches(
                        segment_recorder,
                        expected_segments=expected_segments,
                        expected_aliases=expected_aliases,
                    )
                )
                cleanup["rollback_succeeded"] = cleanup["rollback_postcondition_satisfied"]

        if cleanup["rollback_succeeded"]:
            cleanup["cleanup_mode"] = "trusted_snapshot_restore" if snapshot_state_available else "bounded_rollback"
        else:
            clear_segments = getattr(
                segment_recorder,
                "clear_cognitive_segments_preserving_sequence",
                None,
            )
            cleanup["fallback_clear_attempted"] = callable(clear_segments)
            clear_returned = False
            if callable(clear_segments):
                try:
                    clear_returned = clear_segments()
                except Exception:
                    logger.exception("[Recursion] Recovery segment full clear raised")
            cleanup["fallback_clear_returned"] = clear_returned is True
            cleanup["fallback_clear_sequence_preserved"] = bool(
                not sequence_high_water_observed
                or getattr(segment_recorder, "_turn_item_seq", None) == sequence_high_water
            )
            cleanup["fallback_clear_succeeded"] = bool(
                clear_returned is True
                and cleanup["fallback_clear_sequence_preserved"]
                and recovery_segment_state_matches(
                    segment_recorder,
                    expected_segments=(),
                    expected_aliases={},
                )
            )
            cleanup["cleanup_succeeded"] = cleanup["fallback_clear_succeeded"]
            cleanup["cleanup_mode"] = (
                "full_clear" if cleanup["fallback_clear_succeeded"] else "persistence_suppression_only"
            )

        cycle.post_tool_provider_stream_recovery_cleanup = cleanup
        return cleanup

    def attach_failure(
        self,
        cycle: Any,
        *,
        outcome: str,
        native_tool_activity_types: list[str] | None = None,
        stream_error: dict[str, Any] | None,
        text_accumulator: object,
    ) -> RecoveryFailureOutcome:
        preserved_prefix = str(self.preserved_prefix or "")
        if stream_error is None:
            message_metadata = getattr(cycle.ai_message, "metadata", None)
            if not isinstance(message_metadata, dict):
                message_metadata = {}
            stream_error = {
                "error": "Fresh post-tool final synthesis recovery did not produce an admissible final answer.",
                "reason": "post_tool_provider_stream_recovery_failed",
                "partial_output_preserved": False,
            }
            message_metadata["stream_error"] = stream_error
            if cycle.ai_message is None:
                cycle.ai_message = Message.assistant("", metadata=message_metadata)
            else:
                cycle.ai_message.metadata = message_metadata
        history = self.history
        rejected_generic_activity = clone_json_value(cycle.post_tool_provider_stream_recovery_rejected_generic_activity)
        blocked_tool_call_count = max(
            cycle.post_tool_provider_stream_recovery_rejected_tool_call_count,
            int(rejected_generic_activity.get("call_count") or 0) if isinstance(rejected_generic_activity, dict) else 0,
        )
        history.append(
            {
                "stage": "recovery_result",
                "attempt": cycle.post_tool_provider_stream_recovery_attempt,
                "outcome": outcome,
                "tool_call_count": blocked_tool_call_count,
            }
        )
        stream_error["root_cause"] = clone_json_value(self.root_cause or {})
        stream_error["recovery_history"] = clone_json_value(history)
        stream_error["recovery_attempt_count"] = int(self.retries or 0)
        stream_error["recovery_exhausted"] = True
        stream_error["recovery_tools_executed"] = False
        stream_error["final_output_preserved"] = False
        stream_error["partial_output_preserved"] = False
        if preserved_prefix.strip():
            cycle.ai_text = preserved_prefix
            cycle.ai_text_parts.clear()
            if cycle.ai_message is None:
                cycle.ai_message = Message.assistant("", metadata={})
            cycle.ai_message.content = preserved_prefix
            message_metadata = getattr(cycle.ai_message, "metadata", None)
            if not isinstance(message_metadata, dict):
                message_metadata = {}
                cycle.ai_message.metadata = message_metadata
            message_metadata["stream_error"] = stream_error
            if isinstance(text_accumulator, list):
                text_accumulator[:] = [preserved_prefix]
            stream_error["partial_output_preserved"] = True
            stream_error["final_output_preserved"] = True
            stream_error["preserved_prefix_length"] = len(preserved_prefix)
            stream_error["continuation_suffix_discarded"] = True
        stream_error["reason"] = str(stream_error.get("reason") or "post_tool_provider_stream_recovery_failed")
        cleanup = clone_json_value(cycle.post_tool_provider_stream_recovery_cleanup)
        if cleanup:
            stream_error["recovery_segment_cleanup"] = cleanup
            stream_error["recovery_segment_cleanup_failed"] = not bool(cleanup.get("cleanup_succeeded"))
        stream_error.setdefault(
            "original_failure_reason",
            str(self.root_cause.get("reason") if isinstance(self.root_cause, dict) else "") or None,
        )
        if outcome == "tool_call_blocked":
            stream_error["recovery_tool_call_blocked"] = True
            stream_error["recovery_tool_call_count"] = blocked_tool_call_count
            if rejected_generic_activity:
                stream_error["recovery_rejected_generic_function_activity"] = rejected_generic_activity
        elif outcome == "native_tool_activity_blocked":
            stream_error["recovery_native_tool_activity_blocked"] = True
            stream_error["recovery_native_tool_activity_types"] = list(native_tool_activity_types or [])
        elif outcome == "background_tool_handoff_blocked":
            stream_error["recovery_background_tool_handoff_blocked"] = True
        return RecoveryFailureOutcome(preserved_prefix if preserved_prefix.strip() else None)

    def attach_receipt(self, cycle: Any) -> None:
        self.history.append(
            {
                "stage": "recovery_result",
                "attempt": cycle.post_tool_provider_stream_recovery_attempt,
                "outcome": "final_synthesis_recovered",
                "tool_call_count": 0,
            }
        )
        message_metadata = getattr(cycle.ai_message, "metadata", None)
        if not isinstance(message_metadata, dict):
            message_metadata = {}
            cycle.ai_message.metadata = message_metadata
        root_cause = self.root_cause or {}
        message_metadata["provider_recovery"] = {
            "reason": RuntimeTransitionReason.POST_TOOL_PROVIDER_STREAM_RECOVERY.value,
            "attempt": cycle.post_tool_provider_stream_recovery_attempt,
            "mode": "visible_prefix_continuation"
            if str(self.preserved_prefix or "").strip()
            else "fresh_final_synthesis",
            "previous_response_id_disabled": True,
            "tools_disabled": True,
            "tool_results_reused": True,
            "tool_side_effects_reexecuted": False,
            "request_local_http_sse_requested": self.request_local_http_sse_requested,
            "root_cause": clone_json_value(root_cause),
            "recovery_history": clone_json_value(self.history),
            "preserved_prefix_length": len(str(self.preserved_prefix or "")),
        }

    def accept_result(self, cycle: Any, *, text_accumulator: object) -> None:
        preserved_prefix = str(self.preserved_prefix or "")
        if preserved_prefix.strip():
            suffix = extract_text(cycle.ai_text).strip()
            combined_text = f"{preserved_prefix.rstrip()}\n\n{suffix}" if suffix else preserved_prefix
            cycle.ai_text = combined_text
            cycle.ai_text_parts.clear()
            if cycle.ai_message is not None:
                cycle.ai_message.content = combined_text
            if isinstance(text_accumulator, list):
                text_accumulator[:] = [combined_text]
        self.attach_receipt(cycle)
