"""Event handlers used by process_tool_execution_events."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from kait_os_main.core.common.enums import SegmentType
from kait_os_main.core.common.error_payload import extract_error_message, normalize_error_payload
from kait_os_main.core.common.payload_text import coerce_payload_text
from kait_os_main.core.common.tool_activity import get_tool_result
from kait_os_main.core.common.tool_content_authority import with_tool_presentation_result
from kait_os_main.core.common.tool_events import (
    TOOL_EVENT_CALL,
    TOOL_EVENT_ERROR,
    TOOL_EVENT_EXECUTE_ON_CLIENT,
    TOOL_EVENT_RESULT,
)
from kait_os_main.core.common.tool_result_normalizer import normalize_tool_result_value, project_tool_result_for_summary
from kait_os_main.core.common.tool_result_presentation import (
    render_compact_tool_result_card,
    render_fast_scalar_compact_tool_result_card,
)
from kait_os_main.core.common.tool_result_summary import (
    summarize_projected_tool_result,
    summarize_tool_result,
)
from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import safe_json_dumps

from .tool_execution_messages import add_tool_result_to_messages
from .tool_execution_runtime import ToolExecutionRuntime
from .tool_execution_projection import (
    _TOOL_LIVE_PROJECTION_TEXT_MAX_LEN,
    _TOOL_RESULT_SUMMARY_MAX_LEN,
    _build_live_projection_tool_event_data,
    _preview_text,
    _project_result_message_content,
    _project_result_summary_and_message_content,
    _project_tool_specific_public_result,
    sanitize_live_tool_call_args,
    sanitize_live_tool_call_event_data,
)
from .tool_execution_result_state import (
    _build_tool_error_message_metadata,
    _is_interrupted_tool_result_event,
    normalize_tool_result_event_error_state,
    tool_result_event_indicates_error,
)
from .tool_execution_skill_runtime import (
    _apply_skill_runtime_overrides,
    _build_input_injection_tool_result_ack,
    _skill_input_injection_guard_error,
)

logger = logging.getLogger(__name__)










def _dump_event_payload(payload: dict[str, Any]) -> str:
    try:
        return json.dumps(payload)
    except (TypeError, ValueError):
        return safe_json_dumps(payload)


def _build_stream_event_data(runtime: "ToolExecutionRuntime", event_data: Mapping[str, Any]) -> dict[str, Any]:
    """Build live tool event data without leaking recursion group_id as parallel routing metadata."""
    data = dict(event_data)
    data["recursion_id"] = runtime.recursion_state.recursion_id
    return data


@dataclass
class HandlerOutcome:
    """이벤트 핸들러 결과 DTO."""

    events: list[str] = field(default_factory=list)
    should_stop: bool = False


def _update_runtime_message_count(runtime: ToolExecutionRuntime) -> None:
    update_message_count = getattr(runtime.recursion_state, "update_message_count", None)
    if callable(update_message_count):
        update_message_count(len(runtime.messages))






def _require_tool_call_id(
    runtime: ToolExecutionRuntime,
    event_data: dict[str, Any],
    *,
    event_type: str,
) -> str:
    """Return the canonical tool_call_id or fail before fabricating transcript state."""
    raw_tool_call_id = event_data.get("tool_call_id")
    if raw_tool_call_id is not None:
        tool_call_id = str(raw_tool_call_id).strip()
        if tool_call_id:
            event_data["tool_call_id"] = tool_call_id
            return tool_call_id

    tool_name = str(event_data.get("tool_name") or event_data.get("name") or "unknown").strip() or "unknown"
    processor_name = str(getattr(runtime.processor, "name", "unknown") or "unknown")
    raise ValueError(
        f"{event_type} event is missing tool_call_id after identity normalization. "
        f"tool_name={tool_name} iteration={runtime.iteration} processor={processor_name}. "
        "KAIT must preserve the canonical ordered transcript exactly; malformed tool events must be fixed upstream."
    )


def handle_tool_call_start(runtime: ToolExecutionRuntime, event_data: dict[str, Any]) -> HandlerOutcome:
    """tool_call_start 이벤트 처리."""
    logger.debug("[ToolExec] tool_call_start: %s", event_data.get("name"))
    outcome = HandlerOutcome()
    if not runtime.streaming_enabled:
        return outcome

    outcome.events.append(
        _dump_event_payload(
            {
                "event": "tool_call_start",
                "data": {
                    "tool_name": event_data.get("name"),
                    "tool_call_id": event_data.get("id"),
                    "recursion_id": runtime.recursion_state.recursion_id,
                },
            }
        )
    )
    return outcome


def handle_tool_call_event(runtime: ToolExecutionRuntime, event_data: dict[str, Any]) -> HandlerOutcome:
    """TOOL_EVENT_CALL 이벤트 처리."""
    event_data = sanitize_live_tool_call_event_data(event_data)
    logger.debug("[ToolExec] tool_call: %s", event_data.get("tool_name"))

    if runtime.segment_recorder:
        runtime.segment_recorder.record_tool_event_from_execution(
            TOOL_EVENT_CALL,
            {**event_data, "step": runtime.step},
            processor_name=runtime.processor.name,
            step=runtime.step,
            iteration=runtime.iteration,
            group_id=runtime.current_group_id,
        )
        runtime.mark_segment_updated()

    outcome = HandlerOutcome()
    if not runtime.streaming_enabled:
        return outcome

    outcome.events.append(
        _dump_event_payload(
            {
                "event": TOOL_EVENT_CALL,
                "data": _build_stream_event_data(runtime, event_data),
            }
        )
    )
    return outcome


def handle_visual_block_event(runtime: ToolExecutionRuntime, event_data: dict[str, Any]) -> HandlerOutcome:
    """visual_block 이벤트 처리."""
    visual_block = event_data.get("visual_block", {})
    logger.debug("[ToolExec] Visual block: %s", visual_block.get("component"))

    if runtime.segment_recorder:
        runtime.segment_recorder.record_visual_block(
            visual_block=visual_block,
            processor_name=runtime.processor.name,
            step=runtime.step,
            iteration=runtime.iteration,
            group_id=runtime.current_group_id,
        )
        runtime.mark_segment_updated()

    outcome = HandlerOutcome()
    if not runtime.streaming_enabled:
        return outcome

    outcome.events.append(
        _dump_event_payload(
            {
                "event": SegmentType.VISUAL_BLOCK.value,
                "data": _build_stream_event_data(runtime, event_data),
            }
        )
    )
    return outcome


async def handle_execute_on_client_event(
    runtime: ToolExecutionRuntime,
    event_data: dict[str, Any],
    tool_call_id: str | None,
    tool_name: str,
) -> HandlerOutcome:
    """TOOL_EVENT_EXECUTE_ON_CLIENT 이벤트 처리."""
    event_data = sanitize_live_tool_call_event_data(event_data)
    tool_call_id = tool_call_id or _require_tool_call_id(runtime, event_data, event_type=TOOL_EVENT_EXECUTE_ON_CLIENT)
    event_data["tool_call_id"] = tool_call_id
    logger.debug("[ToolExec] Client execution request: %s", event_data.get("tool_name"))

    outcome = HandlerOutcome()
    set_waiting_client_result = getattr(runtime.recursion_state, "set_waiting_client_tool_result", None)
    if callable(set_waiting_client_result):
        set_waiting_client_result(True)
    if runtime.streaming_enabled:
        outcome.events.append(
            _dump_event_payload(
                {
                    "event": TOOL_EVENT_EXECUTE_ON_CLIENT,
                    "data": {**event_data, "recursion_id": runtime.recursion_state.recursion_id},
                }
            )
        )

    request_id = event_data.get("request_id")
    try:
        client_event_data, tool_result_content, tool_result_summary = await _wait_and_build_client_result(
            runtime,
            event_data,
            request_id,
        )
        _record_client_result(runtime, client_event_data, tool_result_summary)
        if runtime.streaming_enabled:
            live_projection_event_data = _build_live_projection_tool_event_data(client_event_data)
            outcome.events.append(
                _dump_event_payload(
                    {
                        "event": TOOL_EVENT_RESULT,
                        "data": _build_stream_event_data(runtime, live_projection_event_data),
                    }
                )
            )

        add_tool_result_to_messages(
            messages=runtime.messages,
            tool_results_batch=runtime.tool_results_batch,
            tool_call_id=tool_call_id,
            content=tool_result_content,
            tool_name=tool_name,
            provider=runtime.provider,
            is_error=False,
            occurrence_group=runtime.current_group_id,
        )
    except TimeoutError as exc:
        logger.error("[ToolExec] Client execution timeout: %s", exc)
        _append_client_error_message(runtime, event_data, "Client tool execution timed out")
    except Exception as exc:
        error_message = extract_error_message(exc)
        logger.error("[ToolExec] Client execution error: %s", error_message)
        _append_client_error_message(runtime, event_data, f"Client tool execution error: {error_message}", raw=True)
    finally:
        if callable(set_waiting_client_result):
            set_waiting_client_result(False)

    return outcome


async def _wait_and_build_client_result(
    runtime: ToolExecutionRuntime,
    event_data: dict[str, Any],
    request_id: str | None,
) -> tuple[dict[str, Any], Any, str]:
    """클라이언트 실행 결과를 기다리고 표준 이벤트 데이터로 변환합니다."""
    from kait_os_main.core.execution.components.client_tool_manager import ClientToolExecutionManager

    client_result = await ClientToolExecutionManager.wait_for_result(
        request_id=request_id,
        timeout_seconds=300,
    )
    normalized_result = normalize_tool_result_value(client_result)
    tool_result_summary = summarize_tool_result(normalized_result, max_len=_TOOL_RESULT_SUMMARY_MAX_LEN)
    logger.debug("[ToolExec] Client result received: %s...", tool_result_summary[:100])

    safe_tool_args = sanitize_live_tool_call_args(event_data.get("tool_args"), event_data=event_data)
    client_event_data = {
        "tool_name": event_data.get("tool_name"),
        "tool_call_id": event_data.get("tool_call_id"),
        "tool_args": safe_tool_args,
        "result": normalized_result,
        "step": runtime.step,
        "processor_name": runtime.processor.name,
        "execution_location": "client",
    }
    return client_event_data, normalized_result, tool_result_summary


def _record_client_result(runtime: ToolExecutionRuntime, client_event_data: dict[str, Any], summary: str) -> None:
    """클라이언트 도구 결과를 상태/로그/segment에 기록합니다."""
    runtime.recursion_state.add_tool_call(
        tool_name=client_event_data.get("tool_name"),
        args=client_event_data.get("tool_args", {}),
        success=True,
        result_summary=_preview_text(summary, max_chars=200),
    )
    runtime.tool_logs.append(client_event_data)

    if runtime.segment_recorder:
        live_projection_event_data = _build_live_projection_tool_event_data(client_event_data)
        runtime.segment_recorder.record_tool_event_from_execution(
            TOOL_EVENT_RESULT,
            {**live_projection_event_data, "step": runtime.step},
            processor_name=runtime.processor.name,
            step=runtime.step,
            iteration=runtime.iteration,
            group_id=runtime.current_group_id,
        )
        runtime.mark_segment_updated()


def _append_client_error_message(
    runtime: ToolExecutionRuntime,
    event_data: dict[str, Any],
    prefix: str,
    *,
    raw: bool = False,
) -> None:
    """클라이언트 실행 오류를 tool message 형태로 history에 추가합니다."""
    tool_call_id = _require_tool_call_id(runtime, event_data, event_type=TOOL_EVENT_EXECUTE_ON_CLIENT)
    if raw:
        error_content = prefix
    else:
        error_content = f"{prefix}: {event_data.get('tool_name')}"

    add_tool_result_to_messages(
        messages=runtime.messages,
        tool_results_batch=runtime.tool_results_batch,
        tool_call_id=tool_call_id,
        content=error_content,
        tool_name=event_data.get("tool_name"),
        provider=runtime.provider,
        is_error=True,
        metadata=_build_tool_error_message_metadata(event_data, default_content=error_content),
        occurrence_group=runtime.current_group_id,
    )


_FAST_SCALAR_TOOL_RESULT_MAX_FIELDS = 16
_FAST_SCALAR_TOOL_RESULT_MAX_TEXT = 2048
_FAST_SCALAR_SUCCESS_STATUSES = frozenset({"", "ok", "success", "succeeded", "completed", "complete", "done"})
_FAST_SCALAR_SPECIALIZED_TOOL_NAME_PARTS = ("ai_network", "delegate", "network")


def _is_fast_scalar_success_tool_result(
    event_data: Mapping[str, Any],
    result: Any,
    *,
    config: Mapping[str, Any] | None = None,
) -> bool:
    """Return true for tiny successful result maps safe for the recursion hot path.

    This bypass is deliberately narrow: flat scalar-only payloads, no tool-owned
    public projection specialization, and no error/interruption contract. Rich
    rows, media, shell/file evidence, debug metadata, and ai_network delegation
    continue through the full projection pipeline.
    """

    tool_name = str(event_data.get("tool_name") or "").strip().lower()
    if any(part in tool_name for part in _FAST_SCALAR_SPECIALIZED_TOOL_NAME_PARTS):
        return False
    if event_data.get("is_error") is True or event_data.get("interrupted") is True:
        return False
    status = str(event_data.get("status") or "").strip().lower()
    if status not in _FAST_SCALAR_SUCCESS_STATUSES:
        return False
    if event_data.get("error") not in (None, "", False) or event_data.get("error_code") not in (None, ""):
        return False
    event_projection_config = event_data.get("projection_config")
    projection_config = event_projection_config if isinstance(event_projection_config, Mapping) else config
    if isinstance(projection_config, Mapping):
        tool_result_format = str(
            projection_config.get("tool_result_format") or projection_config.get("tool_result_projection_format") or ""
        ).strip().lower()
        if tool_result_format and tool_result_format not in {"compact_card", "compact", "text"}:
            return False
    if not isinstance(result, Mapping) or len(result) > _FAST_SCALAR_TOOL_RESULT_MAX_FIELDS:
        return False
    if result.get("success") is False or result.get("ok") is False:
        return False
    result_status = str(result.get("status") or "").strip().lower()
    if result_status not in _FAST_SCALAR_SUCCESS_STATUSES:
        return False
    if result.get("error") not in (None, "", False) or result.get("error_code") not in (None, ""):
        return False
    for value in result.values():
        if value in (None, ""):
            continue
        if isinstance(value, bool | int | float):
            continue
        if isinstance(value, str) and len(value) <= _FAST_SCALAR_TOOL_RESULT_MAX_TEXT and value.isprintable():
            continue
        return False
    return True


def _should_suppress_model_visible_tool_message(event_data: Mapping[str, Any]) -> bool:
    """Return true for explicit live-only tool-result events.

    Provider-authored tool calls still need a protocol-closing tool message.
    Therefore suppression is controlled only by top-level event metadata from
    an internal/background refresh path. A tool's public result may include
    ``model_visible_append=False`` as a downstream hint, but that nested payload
    must not suppress the immediate tool result required to close the turn.
    """
    return event_data.get("model_visible_append") is False


def _handle_fast_scalar_tool_result(
    runtime: ToolExecutionRuntime,
    event_data: dict[str, Any],
    tool_result_content: Mapping[str, Any],
) -> HandlerOutcome:
    """Record a tiny success result without generic rich-payload projection scans."""

    tool_call_id = _require_tool_call_id(runtime, event_data, event_type=TOOL_EVENT_RESULT)
    tool_name = event_data.get("tool_name")
    tool_result_summary = summarize_projected_tool_result(
        tool_result_content,
        max_len=_TOOL_RESULT_SUMMARY_MAX_LEN,
    )
    runtime.recursion_state.add_tool_call(
        tool_name=tool_name,
        args=event_data.get("tool_args", {}),
        success=True,
        result_summary=_preview_text(tool_result_summary, max_chars=200),
    )
    tool_log_event_data = dict(event_data)
    tool_log_event_data.pop("projection_config", None)
    runtime.tool_logs.append(tool_log_event_data)
    message_content = render_fast_scalar_compact_tool_result_card(
        tool_result_content,
        tool_name=tool_name,
        tool_args=event_data.get("tool_args"),
        is_error=False,
        trusted_scalar=True,
    )
    if message_content is None:
        message_content = render_compact_tool_result_card(
            tool_result_content,
            tool_name=tool_name,
            tool_args=event_data.get("tool_args"),
            is_error=False,
        )
    add_tool_result_to_messages(
        messages=runtime.messages,
        tool_results_batch=runtime.tool_results_batch,
        tool_call_id=tool_call_id,
        content=message_content,
        tool_name=tool_name,
        provider=runtime.provider,
        is_error=False,
        content_already_projected=True,
        occurrence_group=runtime.current_group_id,
    )

    outcome = HandlerOutcome()
    live_projection_event_data: dict[str, Any] | None = None
    if runtime.segment_recorder or runtime.streaming_enabled:
        live_projection_event_data = _build_live_projection_tool_event_data(event_data, already_live_safe=True)
        live_projection_event_data.pop("projection_config", None)
    if runtime.segment_recorder:
        runtime.segment_recorder.record_tool_event_from_execution(
            TOOL_EVENT_RESULT,
            {**live_projection_event_data, "step": runtime.step},
            processor_name=runtime.processor.name,
            step=runtime.step,
            iteration=runtime.iteration,
            group_id=runtime.current_group_id,
        )
        runtime.mark_segment_updated()

    if runtime.streaming_enabled:
        outcome.events.append(
            _dump_event_payload(
                {
                    "event": TOOL_EVENT_RESULT,
                    "data": _build_stream_event_data(runtime, live_projection_event_data),
                }
            )
        )
    return outcome


def handle_tool_result_event(runtime: ToolExecutionRuntime, event_data: dict[str, Any]) -> HandlerOutcome:
    """TOOL_EVENT_RESULT 이벤트 처리."""
    outcome = HandlerOutcome()
    _require_tool_call_id(runtime, event_data, event_type=TOOL_EVENT_RESULT)
    raw_result_candidate = event_data.get("result")
    if raw_result_candidate is None and "output" in event_data:
        raw_result_candidate = event_data.get("output")
    raw_result_original = normalize_tool_result_value(raw_result_candidate)
    if raw_result_candidate is not None:
        event_data["result"] = raw_result_original

    if isinstance(raw_result_original, dict) and raw_result_original.get("__type__") == "INPUT_INJECTION":
        logger.info(
            "[ToolExec] INPUT_INJECTION detected from tool '%s' - continuing in same execution",
            event_data.get("tool_name"),
        )
        guard_error = _skill_input_injection_guard_error(runtime, raw_result_original)
        if guard_error:
            event_data["is_error"] = True
            event_data["error"] = guard_error
            event_data["result"] = guard_error
            tool_result_summary = summarize_tool_result(guard_error, max_len=_TOOL_RESULT_SUMMARY_MAX_LEN)
            _record_server_tool_result(runtime, event_data, True, tool_result_summary, outcome)
            _append_result_message(runtime, event_data, guard_error, True)
            return outcome
        ack_event_data = dict(event_data)
        ack_event_data["result"] = _build_input_injection_tool_result_ack(raw_result_original)
        ack_event_data["input_injection_payload_suppressed"] = True
        tool_result_summary = summarize_tool_result(
            ack_event_data["result"],
            max_len=_TOOL_RESULT_SUMMARY_MAX_LEN,
        )
        _record_server_tool_result(runtime, ack_event_data, False, tool_result_summary, outcome)
        _append_input_injection_messages(runtime, ack_event_data, raw_result_original)
        return outcome

    if raw_result_candidate is not None:
        tool_result_content = raw_result_original
    else:
        tool_result_content = get_tool_result(event_data)
    is_error = normalize_tool_result_event_error_state(event_data, tool_result_content=tool_result_content)
    if is_error:
        # 일부 도구는 is_error=true로 반환하면서 result/output 대신 error/message만 채운다.
        # 이 경우 LLM 히스토리에 빈 tool_result가 들어가지 않도록 에러 텍스트를 승격한다.
        if tool_result_content in ("", None):
            fallback_error = event_data.get("error") or event_data.get("message")
            if fallback_error:
                tool_result_content = normalize_tool_result_value(fallback_error)
                event_data["result"] = tool_result_content
    elif _should_suppress_model_visible_tool_message(event_data):
        tool_result_summary = summarize_projected_tool_result(
            project_tool_result_for_summary(tool_result_content),
            max_len=_TOOL_RESULT_SUMMARY_MAX_LEN,
        )
        _record_server_tool_result(runtime, event_data, False, tool_result_summary, outcome)
        return outcome
    elif _is_fast_scalar_success_tool_result(
        event_data,
        tool_result_content,
        config=getattr(runtime.processor, "config", None),
    ):
        return _handle_fast_scalar_tool_result(runtime, event_data, tool_result_content)

    raw_public_event_data: dict[str, Any] | None = None
    if not is_error:
        projected_tool_result_content = _project_tool_specific_public_result(event_data, tool_result_content)
        if projected_tool_result_content != tool_result_content:
            raw_public_event_data = dict(event_data)
            raw_public_event_data["result"] = projected_tool_result_content
            tool_result_content = projected_tool_result_content
            event_data["result"] = projected_tool_result_content

    summary_content, message_content = _project_result_summary_and_message_content(
        tool_result_content,
        config=getattr(runtime.processor, "config", None),
        tool_name=event_data.get("tool_name"),
        tool_args=event_data.get("tool_args"),
        is_error=is_error,
        event_data=event_data,
    )
    tool_result_summary = summarize_projected_tool_result(
        summary_content,
        max_len=_TOOL_RESULT_SUMMARY_MAX_LEN,
    )
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug("[ToolExec] tool_result: %s", event_data.get("tool_name"))

    live_event_data = dict(raw_public_event_data or event_data)
    _record_server_tool_result(
        runtime,
        live_event_data,
        is_error,
        tool_result_summary,
        outcome,
    )
    _append_result_message(
        runtime,
        event_data,
        tool_result_content,
        is_error,
        message_content=message_content,
        presentation_source=(
            raw_result_original
            if raw_result_candidate is not None
            else tool_result_content
        ),
    )
    return outcome




def _append_input_injection_messages(
    runtime: ToolExecutionRuntime,
    event_data: dict[str, Any],
    raw_result_original: dict[str, Any],
) -> None:
    """Append the compact tool-closure ACK as the sole model-history owner.

    The full INPUT_INJECTION payload remains owned by the injected user message and
    tool/journal evidence. Marking the ACK prevents terminal reconciliation from
    losslessly concatenating the raw tool payload back into this tool occurrence.
    """
    _apply_skill_runtime_overrides(runtime, raw_result_original)
    tool_call_id = _require_tool_call_id(runtime, event_data, event_type="INPUT_INJECTION result")

    tool_result_content = normalize_tool_result_value(get_tool_result(event_data))
    if isinstance(tool_result_content, dict) and tool_result_content.get("__type__") == "INPUT_INJECTION":
        tool_result_content = _build_input_injection_tool_result_ack(tool_result_content)

    add_tool_result_to_messages(
        messages=runtime.messages,
        tool_results_batch=runtime.tool_results_batch,
        tool_call_id=tool_call_id,
        content=tool_result_content,
        tool_name=event_data.get("tool_name"),
        provider=runtime.provider,
        is_error=False,
        content_already_projected=True,
        occurrence_group=runtime.current_group_id,
    )

    injected_user_message = raw_result_original.get("user_message")
    if injected_user_message is None:
        injected_user_message = raw_result_original.get("text", "")
    runtime.pending_input_injections.append(
        {
            "user_message": injected_user_message,
            "text": raw_result_original.get("text", ""),
            "attachments": raw_result_original.get("attachments", []),
            "metadata": raw_result_original.get("metadata"),
            "source_tool": event_data.get("tool_name"),
        }
    )




def _record_server_tool_result(
    runtime: ToolExecutionRuntime,
    event_data: dict[str, Any],
    is_error: bool,
    tool_result_summary: str,
    outcome: HandlerOutcome,
    *,
    model_visible_result_content: Any | None = None,
) -> None:
    """서버 side tool result를 상태/로그/segment에 반영합니다.

    model_visible_result_content is intentionally not projected into live
    stream/segment data. Model-visible compact cards belong to tool-message
    history, while event_data remains the structured live/public result owner.
    """
    del model_visible_result_content
    is_interrupted = _is_interrupted_tool_result_event(event_data)
    runtime.recursion_state.add_tool_call(
        tool_name=event_data.get("tool_name"),
        args=event_data.get("tool_args", {}),
        success=not is_error and not is_interrupted,
        result_summary=_preview_text(tool_result_summary, max_chars=200),
    )
    tool_log_event_data = dict(event_data)
    tool_log_event_data.pop("projection_config", None)
    runtime.tool_logs.append(tool_log_event_data)

    if runtime.segment_recorder:
        live_projection_event_data = _build_live_projection_tool_event_data(event_data)
        live_projection_event_data.pop("projection_config", None)
        runtime.segment_recorder.record_tool_event_from_execution(
            TOOL_EVENT_RESULT,
            {**live_projection_event_data, "step": runtime.step},
            processor_name=runtime.processor.name,
            step=runtime.step,
            iteration=runtime.iteration,
            group_id=runtime.current_group_id,
        )
        runtime.mark_segment_updated()

    if runtime.streaming_enabled:
        live_projection_event_data = _build_live_projection_tool_event_data(event_data)
        live_projection_event_data.pop("projection_config", None)
        outcome.events.append(
            _dump_event_payload(
                {
                    "event": TOOL_EVENT_RESULT,
                    "data": _build_stream_event_data(runtime, live_projection_event_data),
                }
            )
        )




def _append_result_message(
    runtime: ToolExecutionRuntime,
    event_data: dict[str, Any],
    tool_result_content: Any,
    is_error: bool,
    message_content: Any | None = None,
    presentation_source: Any | None = None,
) -> None:
    """tool_result 메시지를 canonical assistant tool-call 직후에 추가한다."""
    tool_name = event_data.get("tool_name")
    tool_call_id = _require_tool_call_id(runtime, event_data, event_type=TOOL_EVENT_RESULT)

    if message_content is None:
        message_content = _project_result_message_content(
            tool_result_content,
            config=getattr(runtime.processor, "config", None),
            tool_name=event_data.get("tool_name"),
            tool_args=event_data.get("tool_args"),
            is_error=is_error,
        )
    message_metadata = (
        _build_tool_error_message_metadata(event_data, default_content=message_content)
        if is_error
        else None
    )
    explicit_message_metadata = event_data.get("message_metadata")
    if (
        event_data.get("tool_fold_virtual_result") is True
        and isinstance(explicit_message_metadata, Mapping)
    ):
        allowed_tool_fold_metadata = {
            key: explicit_message_metadata[key]
            for key in (
                "tool_fold_activation",
                "tool_fold_protocol_rejection",
                "tool_fold_authority_rejection",
                "tool_fold_batch_aborted",
                "tool_fold_error_code",
                "tool_fold_retryable",
            )
            if key in explicit_message_metadata
        }
        message_metadata = {
            **(message_metadata or {}),
            **allowed_tool_fold_metadata,
        }
    if not is_error:
        message_metadata = with_tool_presentation_result(
            message_metadata,
            presentation_source,
        )

    add_tool_result_to_messages(
        messages=runtime.messages,
        tool_results_batch=runtime.tool_results_batch,
        tool_call_id=tool_call_id,
        content=message_content,
        tool_name=tool_name,
        provider=runtime.provider,
        is_error=is_error,
        metadata=message_metadata or None,
        content_already_projected=True,
        occurrence_group=runtime.current_group_id,
    )


def handle_tool_error_event(runtime: ToolExecutionRuntime, event_data: dict[str, Any]) -> HandlerOutcome:
    """TOOL_EVENT_ERROR 이벤트 처리."""
    event_data = sanitize_live_tool_call_event_data(event_data)
    tool_call_id = _require_tool_call_id(runtime, event_data, event_type=TOOL_EVENT_ERROR)
    tool_name = event_data.get("tool_name", "unknown")
    raw_error_code = coerce_payload_text(event_data.get("error_code"), default="").strip()
    error_payload = normalize_error_payload(
        event_data.get("error", "Unknown error"),
        default_code=raw_error_code or "tool_execution_error",
    )
    error_content = error_payload["message"]
    event_data["error"] = error_content
    event_data["error_payload"] = error_payload
    if "error_code" not in event_data and isinstance(error_payload.get("code"), str):
        event_data["error_code"] = error_payload["code"]

    runtime.recursion_state.add_tool_call(
        tool_name=tool_name,
        args=event_data.get("tool_args", {}),
        success=False,
        result_summary=error_content,
    )
    runtime.tool_logs.append(event_data)

    if runtime.segment_recorder:
        runtime.segment_recorder.record_tool_event_from_execution(
            TOOL_EVENT_ERROR,
            {**event_data, "step": runtime.step},
            processor_name=runtime.processor.name,
            step=runtime.step,
            iteration=runtime.iteration,
            group_id=runtime.current_group_id,
        )
        runtime.mark_segment_updated()

    add_tool_result_to_messages(
        messages=runtime.messages,
        tool_results_batch=runtime.tool_results_batch,
        tool_call_id=tool_call_id,
        content=error_content,
        tool_name=tool_name,
        provider=runtime.provider,
        is_error=True,
        metadata=_build_tool_error_message_metadata(event_data, default_content=error_content),
        occurrence_group=runtime.current_group_id,
    )

    outcome = HandlerOutcome()
    if runtime.streaming_enabled:
        outcome.events.append(_dump_event_payload({"event": TOOL_EVENT_ERROR, "data": event_data}))
    return outcome


__all__ = [
    "HandlerOutcome",
    "handle_tool_call_start",
    "handle_tool_call_event",
    "handle_visual_block_event",
    "handle_execute_on_client_event",
    "_build_live_projection_tool_event_data",
    "normalize_tool_result_event_error_state",
    "tool_result_event_indicates_error",
    "handle_tool_result_event",
    "handle_tool_error_event",
]
