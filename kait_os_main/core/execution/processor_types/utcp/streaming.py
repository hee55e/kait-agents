"""
UTCP processor streaming helpers.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any
from uuid import uuid4

from kait_os_main.core.common.cognitive_segment import with_materialized_cognitive_segments
from kait_os_main.core.common.events import InternalEventType
from kait_os_main.core.common.enums import SegmentType
from kait_os_main.core.common.timestamps import utc_now_iso
from kait_os_main.core.common.tool_events import TOOL_EVENT_CALL, TOOL_EVENT_ERROR, TOOL_EVENT_RESULT
from kait_os_main.core.common.tool_result_normalizer import normalize_tool_result_value
from kait_os_main.utils.json_utils import safe_json_dumps
from kait_os_main.utils.sse_helper import sse

def build_stream_context(context: dict[str, Any]) -> dict[str, Any]:
    processor = context.get("processor")
    pipeline_state = context.get("pipeline_state", {}) if isinstance(context, dict) else {}
    return {
        "step": context.get("step", 1),
        "total_steps": context.get("total_steps", 1),
        "processor_name": processor.name if processor else "UTCP Processor",
        "group_id": pipeline_state.get("parallel_group_id") if isinstance(pipeline_state, dict) else None,
        "node_id": pipeline_state.get("node_id") if isinstance(pipeline_state, dict) else None,
    }


def build_tool_event_payload(
    *,
    step: int,
    processor_name: str,
    tool_name: str,
    tool_args: dict[str, Any],
    tool_call_id: str,
    group_id: str | None,
    node_id: str | None,
) -> dict[str, Any]:
    payload = {
        "step": step,
        "processor_name": processor_name,
        "tool_name": tool_name,
        "tool_args": tool_args,
        "tool_call_id": tool_call_id,
    }
    if group_id:
        payload["group_id"] = group_id
    if node_id:
        payload["node_id"] = node_id
    return payload


def _append_common_segment_fields(segment: dict[str, Any], group_id: str | None, node_id: str | None) -> None:
    if group_id:
        segment["group_id"] = group_id
    if node_id:
        segment["node_id"] = node_id


def maybe_append_success_segments(
    *,
    capture_tool: bool,
    capture_tool_output: bool,
    capture_api_response: bool,
    is_tool: bool,
    is_api: bool,
    cognitive_segments: list[dict[str, Any]],
    tool_call_id: str,
    tool_name: str,
    tool_args: dict[str, Any],
    result_payload: Any,
    processor_name: str,
    step: int,
    group_id: str | None,
    node_id: str | None,
) -> None:
    timestamp = utc_now_iso()

    if capture_tool and is_tool:
        seg = {
            "type": "tool_call",
            "tool_call_id": tool_call_id,
            "tool_name": tool_name,
            "tool_args": tool_args,
            "processor_name": processor_name,
            "step": step,
            "timestamp": timestamp,
            "isExecuting": False,
            "isSuccess": True,
        }
        _append_common_segment_fields(seg, group_id, node_id)
        cognitive_segments.append(seg)

    if capture_tool_output and is_tool:
        seg = {
            "type": SegmentType.TOOL_OUTPUT,
            "tool_call_id": tool_call_id,
            "tool_name": tool_name,
            "result": result_payload,
            "processor_name": processor_name,
            "step": step,
            "timestamp": timestamp,
            "isSuccess": True,
        }
        _append_common_segment_fields(seg, group_id, node_id)
        cognitive_segments.append(seg)

    if capture_api_response and is_api:
        seg = {
            "type": SegmentType.API_RESPONSE,
            "tool_call_id": tool_call_id,
            "tool_name": tool_name,
            "result": result_payload,
            "processor_name": processor_name,
            "step": step,
            "timestamp": timestamp,
            "isSuccess": True,
        }
        _append_common_segment_fields(seg, group_id, node_id)
        cognitive_segments.append(seg)


def maybe_append_error_segment(
    *,
    capture_tool: bool,
    cognitive_segments: list[dict[str, Any]],
    tool_call_id: str,
    tool_name: str,
    tool_args: dict[str, Any],
    error_message: str | None,
    processor_name: str,
    step: int,
    group_id: str | None,
    node_id: str | None,
) -> None:
    if not capture_tool:
        return
    seg = {
        "type": SegmentType.TOOL_CALL,
        "tool_call_id": tool_call_id,
        "tool_name": tool_name,
        "tool_args": tool_args,
        "error": error_message,
        "processor_name": processor_name,
        "step": step,
        "timestamp": utc_now_iso(),
        "isExecuting": False,
        "isSuccess": False,
    }
    _append_common_segment_fields(seg, group_id, node_id)
    cognitive_segments.append(seg)


def build_internal_result_event(
    *, result: dict[str, Any], cognitive_segments: list[dict[str, Any]]
) -> str:
    metadata = with_materialized_cognitive_segments(
        {},
        fallback_segments=cognitive_segments,
    )
    return safe_json_dumps(
        {
            "event": InternalEventType.RESULT.value,
            "data": {
                "output": result,
                "metadata": metadata if metadata else None,
            },
        }
    )


def build_success_emissions(
    *,
    step: int,
    processor_name: str,
    tool_name: str,
    tool_args: dict[str, Any],
    tool_call_id: str,
    group_id: str | None,
    node_id: str | None,
    result_payload: Any,
    capture_tool: bool,
    capture_tool_output: bool,
    capture_api_response: bool,
    is_tool: bool,
    is_api: bool,
) -> tuple[list[str], list[dict[str, Any]]]:
    payload = build_tool_event_payload(
        step=step,
        processor_name=processor_name,
        tool_name=tool_name,
        tool_args=tool_args,
        tool_call_id=tool_call_id,
        group_id=group_id,
        node_id=node_id,
    )
    events = [
        safe_json_dumps({"event": TOOL_EVENT_CALL, "data": payload}),
        safe_json_dumps(
            {
                "event": TOOL_EVENT_RESULT,
                "data": {
                    **payload,
                    "result": result_payload,
                },
            }
        ),
    ]
    cognitive_segments: list[dict[str, Any]] = []

    maybe_append_success_segments(
        capture_tool=capture_tool,
        capture_tool_output=capture_tool_output,
        capture_api_response=capture_api_response,
        is_tool=is_tool,
        is_api=is_api,
        cognitive_segments=cognitive_segments,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        tool_args=tool_args,
        result_payload=result_payload,
        processor_name=processor_name,
        step=step,
        group_id=group_id,
        node_id=node_id,
    )
    return events, cognitive_segments


def build_error_emissions(
    *,
    step: int,
    processor_name: str,
    tool_name: str,
    tool_args: dict[str, Any],
    tool_call_id: str,
    group_id: str | None,
    node_id: str | None,
    error_message: str | None,
    capture_tool: bool,
) -> tuple[list[str], list[dict[str, Any]]]:
    events = [
        safe_json_dumps(
            {
                "event": TOOL_EVENT_ERROR,
                "data": {
                    "step": step,
                    "processor_name": processor_name,
                    "tool_name": tool_name,
                    "error": error_message,
                    "tool_call_id": tool_call_id,
                    **({"group_id": group_id} if group_id else {}),
                    **({"node_id": node_id} if node_id else {}),
                },
            }
        )
    ]
    cognitive_segments: list[dict[str, Any]] = []
    maybe_append_error_segment(
        capture_tool=capture_tool,
        cognitive_segments=cognitive_segments,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        tool_args=tool_args,
        error_message=error_message,
        processor_name=processor_name,
        step=step,
        group_id=group_id,
        node_id=node_id,
    )
    return events, cognitive_segments


async def stream_utcp_execution(
    *,
    execute_fn: Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]],
    resolver: Any,
    input_data: dict[str, Any],
    context: dict[str, Any],
    config: dict[str, Any],
) -> AsyncGenerator[str, None]:
    stream_ctx = build_stream_context(context)
    step = stream_ctx["step"]
    total_steps = stream_ctx["total_steps"]
    processor_name = stream_ctx["processor_name"]
    group_id = stream_ctx["group_id"]
    node_id = stream_ctx["node_id"]

    response_segments = resolver.resolve(config)
    capture_config = resolver.get_capture_config(response_segments, config, "tool")
    capture_tool = capture_config.get("tool", False)
    capture_tool_output = capture_config.get("tool_output", False)
    capture_api_response = capture_config.get("api_response", False)

    result = await execute_fn(input_data, context, config)

    tool_call_id = f"utcp_{uuid4().hex[:8]}"
    tool_name = result.get("tool") or config.get("tool_name") or "adhoc_http"
    tool_args = result.get("args") or {}
    result_payload = normalize_tool_result_value(result.get("result"))

    cognitive_segments: list[dict[str, Any]] = []

    is_api = result.get("type") == SegmentType.API_RESPONSE
    is_tool = result.get("type") == SegmentType.TOOL_OUTPUT

    if is_tool or is_api:
        emitted_events, cognitive_segments = build_success_emissions(
            step=step,
            processor_name=processor_name,
            tool_name=tool_name,
            tool_args=tool_args,
            tool_call_id=tool_call_id,
            group_id=group_id,
            node_id=node_id,
            result_payload=result_payload,
            capture_tool=capture_tool,
            capture_tool_output=capture_tool_output,
            capture_api_response=capture_api_response,
            is_tool=is_tool,
            is_api=is_api,
        )
    else:
        emitted_events, cognitive_segments = build_error_emissions(
            step=step,
            processor_name=processor_name,
            tool_name=tool_name,
            tool_args=tool_args,
            tool_call_id=tool_call_id,
            group_id=group_id,
            node_id=node_id,
            error_message=result.get("error"),
            capture_tool=capture_tool,
        )

    for event in emitted_events:
        yield event
    yield sse.create_event(
        "processor_end",
        {"step": step, "processor_name": processor_name, "total_steps": total_steps},
    )
    yield build_internal_result_event(result=result, cognitive_segments=cognitive_segments)
