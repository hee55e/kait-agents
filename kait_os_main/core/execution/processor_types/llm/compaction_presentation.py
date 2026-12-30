"""Shared compaction boundary, status and terminal event representation."""
from __future__ import annotations
import json
import logging
from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.core.common.events import COMPACTION_BOUNDARY_RESTART_EVENT
from kait_os_main.core.common.history_compaction import (
    extract_session_compaction_snapshot_id,
)
from kait_os_main.core.common.processor_termination import (
    ProcessorTerminationClass,
    build_processor_termination_payload,
)
from kait_os_main.core.common.session_compaction_summary import CompactionSummaryGenerationError
from kait_os_main.core.common.session_compaction_summary_prompt import (
    has_compaction_summary_boundary,
)
from kait_os_main.core.execution.processor_types.llm.compaction import CompactionAdoptionError, build_compaction_summary_event_payload
from kait_os_main.core.execution.processor_types.llm import compaction_runtime_adoption as runtime_adoption
from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.sse_helper import sse

logger = logging.getLogger(f"{__package__}.execution_pipeline")

def _emit_turn_stage(
    turn_stage_emitter: object | None,
    *,
    stage: str,
    transition_reason: str,
    details: dict[str, object] | None = None,
) -> str | None:
    if not callable(turn_stage_emitter):
        return None
    return turn_stage_emitter(stage, transition_reason=transition_reason, details=details)


def _reset_streaming_handler_compaction_boundary(streaming_handler: object) -> None:
    if streaming_handler is None:
        return
    reset_boundary = getattr(streaming_handler, "start_new_assistant_boundary", None)
    if callable(reset_boundary):
        reset_boundary()
        return

    preserved_segment_context = getattr(streaming_handler, "segment_context", None)
    if hasattr(streaming_handler, "cognitive_segments"):
        streaming_handler.cognitive_segments = []
    if hasattr(streaming_handler, "response_metadata"):
        streaming_handler.response_metadata = {}
    if hasattr(streaming_handler, "_tool_segment_index"):
        streaming_handler._tool_segment_index = {}
    if hasattr(streaming_handler, "segment_context"):
        group_id = None
        node_id = None
        if isinstance(preserved_segment_context, dict):
            group_id = preserved_segment_context.get("group_id")
            node_id = preserved_segment_context.get("node_id")
        streaming_handler.segment_context = {
            "group_id": group_id,
            "node_id": node_id,
        }


def _build_compaction_boundary_signature(messages: list[Message]) -> tuple[str, int] | None:
    latest_signature: tuple[str, int] | None = None
    for index, message in enumerate(messages):
        if not has_compaction_summary_boundary(
            metadata=getattr(message, "metadata", None),
            content=getattr(message, "content", None),
        ):
            continue
        metadata = getattr(message, "metadata", None)
        snapshot_id = str(extract_session_compaction_snapshot_id(metadata) or "").strip()
        signature = snapshot_id or f"index:{index}"
        latest_signature = (signature, index)
    return latest_signature


def _build_compaction_boundary_restart_event(
    *,
    reason: str,
    signature: tuple[str, int] | None,
    tool_result_budget_chars: int | None = None,
    recovery_phase: str | None = None,
    recovery_cycle: int | None = None,
) -> dict[str, object]:
    data: dict[str, object] = {
        "reason": reason,
        "transition_reason": RuntimeTransitionReason.COMPACTION_BOUNDARY_RESTART.value,
    }
    normalized_recovery_phase = str(recovery_phase or "").strip()
    if normalized_recovery_phase:
        data["recovery_phase"] = normalized_recovery_phase
    if isinstance(recovery_cycle, int) and recovery_cycle >= 0:
        data["recovery_cycle"] = recovery_cycle
    if signature is not None:
        data["snapshot_id"] = signature[0]
        data["boundary_index"] = signature[1]
    if isinstance(tool_result_budget_chars, int) and tool_result_budget_chars > 0:
        data["tool_result_budget_chars"] = tool_result_budget_chars
    return {
        "event": COMPACTION_BOUNDARY_RESTART_EVENT,
        "data": data,
    }


def _normalize_compaction_restart_marker(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    snapshot_id = str(value.get("snapshot_id") or "").strip()
    try:
        boundary_index = int(value.get("boundary_index"))
    except (TypeError, ValueError):
        boundary_index = None
    if not snapshot_id or boundary_index is None or boundary_index < 0:
        return None
    normalized = dict(value)
    normalized["snapshot_id"] = snapshot_id
    normalized["boundary_index"] = boundary_index
    try:
        tool_result_budget_chars = int(value.get("tool_result_budget_chars"))
    except (TypeError, ValueError):
        tool_result_budget_chars = None
    if isinstance(tool_result_budget_chars, int) and tool_result_budget_chars > 0:
        normalized["tool_result_budget_chars"] = tool_result_budget_chars
    else:
        normalized.pop("tool_result_budget_chars", None)
    return normalized


def _compaction_restart_marker_matches_signature(
    marker: dict[str, object] | None,
    signature: tuple[str, int] | None,
) -> bool:
    normalized = _normalize_compaction_restart_marker(marker)
    if normalized is None or signature is None:
        return False
    if normalized["snapshot_id"] != signature[0]:
        return False
    if str(signature[0]).startswith("index:"):
        return normalized["boundary_index"] == signature[1]
    return True


def _compaction_restart_requested(events: list[object]) -> bool:
    for event in events:
        if not isinstance(event, dict):
            continue
        if str(event.get("event") or "").strip() == COMPACTION_BOUNDARY_RESTART_EVENT:
            return True
    return False


def _build_session_compaction_status_event(
    *,
    status: str,
    phase: str,
    iteration: int,
    processor_name: str | None,
    trigger_reason: str | None = None,
    prompt_tokens: int | None = None,
    prompt_budget: int | None = None,
    mode: str = "auto",
    error: str | None = None,
    summary_stage: str | None = None,
    summary_chars: int = 0,
    progress_seq: int = 0,
) -> str:
    payload: dict[str, object] = {
        "status": str(status or "").strip().lower() or "running",
        "phase": str(phase or "").strip().lower() or "compaction",
        "iteration": iteration,
        "processor_name": processor_name,
        "mode": str(mode or "auto").strip().lower() or "auto",
    }
    if trigger_reason:
        payload["trigger_reason"] = str(trigger_reason)
    if isinstance(prompt_tokens, int) and prompt_tokens >= 0:
        payload["prompt_tokens"] = prompt_tokens
    if isinstance(prompt_budget, int) and prompt_budget > 0:
        payload["prompt_budget"] = prompt_budget
    if error:
        payload["error"] = str(error)
    if status == "running" and summary_stage in {"preparing", "awaiting_summary", "receiving", "validating"}:
        payload["summary_stage"] = summary_stage
        payload["progress_seq"] = progress_seq
        if summary_stage == "receiving" and summary_chars > 0:
            payload["summary_chars"] = summary_chars
    return sse.create_event("session_compaction_status", payload)


def _build_compaction_summary_terminal_receipt(
    *,
    error: CompactionSummaryGenerationError,
    iteration: int,
    processor_name: str | None,
    provider: str,
    model_name: str,
    prompt_budget: int | None,
) -> dict[str, object]:
    diagnostic = error.as_diagnostic()
    termination_details = {
        "reason": error.reason,
        "iteration": iteration,
        "processor_name": processor_name,
        "provider": provider,
        "model_name": model_name,
        "prompt_budget": prompt_budget,
        "diagnostic": diagnostic,
    }
    processor_termination = build_processor_termination_payload(
        ProcessorTerminationClass.COMPACTION_SUMMARY_FAILED,
        details=termination_details,
    )
    receipt: dict[str, object] = {
        "type": "stream_error",
        "error": str(error),
        "reason": error.reason,
        "compaction_summary_failure": True,
        "compaction_summary_failure_reason": error.reason,
        "iteration": iteration,
        "processor_name": processor_name,
        "provider": provider,
        "model_name": model_name,
        "partial_output_preserved": False,
        "emitted_payload_count": 0,
        "safe_to_non_stream_recreate": False,
        "execution_pipeline_retry_exhausted": True,
        "processor_termination": processor_termination,
    }
    if isinstance(prompt_budget, int) and prompt_budget > 0:
        receipt["prompt_budget"] = prompt_budget
    for key, value in diagnostic.items():
        if key not in receipt and value is not None:
            receipt[key] = clone_json_value(value)
    return receipt


def _build_compaction_adoption_terminal_receipt(
    *,
    error: CompactionAdoptionError,
    iteration: int,
    processor_name: str | None,
    provider: str,
    model_name: str,
    prompt_budget: int | None,
) -> dict[str, object]:
    diagnostic = error.as_diagnostic()
    termination_details = {
        "reason": error.reason,
        "iteration": iteration,
        "processor_name": processor_name,
        "provider": provider,
        "model_name": model_name,
        "prompt_budget": prompt_budget,
        "diagnostic": diagnostic,
    }
    processor_termination = build_processor_termination_payload(
        ProcessorTerminationClass.COMPACTION_ADOPTION_FAILED,
        details=termination_details,
    )
    receipt: dict[str, object] = {
        "type": "stream_error",
        "error": str(error),
        "reason": error.reason,
        "compaction_adoption_failure": True,
        "compaction_adoption_failure_reason": error.reason,
        "iteration": iteration,
        "processor_name": processor_name,
        "provider": provider,
        "model_name": model_name,
        "partial_output_preserved": False,
        "emitted_payload_count": 0,
        "safe_to_non_stream_recreate": False,
        "execution_pipeline_retry_exhausted": True,
        "processor_termination": processor_termination,
    }
    if isinstance(prompt_budget, int) and prompt_budget > 0:
        receipt["prompt_budget"] = prompt_budget
    for key, value in diagnostic.items():
        if key not in receipt and value is not None:
            receipt[key] = clone_json_value(value)
    return receipt


def _has_compaction_summary_event(events: list[object]) -> bool:
    for event in events:
        if isinstance(event, dict):
            if event.get("event") == "session_compaction_summary":
                return True
            continue
        if not isinstance(event, str):
            continue
        if "event: session_compaction_summary" in event:
            return True
        try:
            payload = json.loads(event)
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict) and payload.get("event") == "session_compaction_summary":
            return True
    return False


async def _build_live_compaction_summary_event(
    *,
    db_session: object,
    session_uuid: object,
    ai_instance_uuid: object,
    auto_compaction: object,
) -> str | None:
    summary_user_id = await runtime_adoption._resolve_compaction_summary_user_id(
        db_session=db_session,
        session_uuid=session_uuid,
    )
    if summary_user_id is None:
        logger.warning(
            "[LLMExecutionPipelineService] Compaction summary live event skipped: user_id unresolved (session=%s)",
            session_uuid,
        )
        return None

    return sse.create_event(
        "session_compaction_summary",
        build_compaction_summary_event_payload(
            ai_instance_id=ai_instance_uuid,
            user_id=summary_user_id,
            summary_text=str(getattr(auto_compaction, "summary_text", "") or ""),
            original_user_prompt=(
                str(getattr(auto_compaction, "original_user_prompt", "") or "").strip() or None
            ),
            origin_request=getattr(auto_compaction, "origin_request", None),
            preserved_state=getattr(auto_compaction, "preserved_state", None),
            snapshot_id=str(getattr(auto_compaction, "snapshot_id", "") or ""),
            cutoff_message_order=int(getattr(auto_compaction, "cutoff_message_order", 0) or 0),
            mode=str(getattr(auto_compaction, "mode", "") or ""),
            trigger_reason=getattr(auto_compaction, "trigger_reason", None),
            created_at=getattr(auto_compaction, "created_at", None),
        ),
    )
