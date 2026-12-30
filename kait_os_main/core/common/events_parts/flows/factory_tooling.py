from __future__ import annotations

from typing import Any

from kait_os_main.core.common.events_parts.contracts.types import (
    EventType,
    TOOL_ARGS_KEY,
    TOOL_CALL_ID_KEY,
    TOOL_NAME_KEY,
    TOOL_RESULT_KEY,
)
from kait_os_main.core.common.events_parts.execution.model import ExecutionEvent


class EventFactoryToolingMixin:
    """Tool/script/subgraph-oriented event factory methods."""

    @staticmethod
    def tool_call(
        tool_name: str,
        tool_args: dict[str, Any],
        tool_call_id: str | None = None,
        step: int | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {TOOL_NAME_KEY: tool_name, TOOL_ARGS_KEY: tool_args}
        if tool_call_id:
            data[TOOL_CALL_ID_KEY] = tool_call_id
        return ExecutionEvent(event_type=EventType.TOOL_CALL, data=data, step=step)

    @staticmethod
    def tool_result(
        tool_name: str,
        result: Any,
        tool_call_id: str | None = None,
        step: int | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {TOOL_NAME_KEY: tool_name, TOOL_RESULT_KEY: result}
        if tool_call_id:
            data[TOOL_CALL_ID_KEY] = tool_call_id
        return ExecutionEvent(event_type=EventType.TOOL_RESULT, data=data, step=step)

    @staticmethod
    def input_injection(
        text: str,
        attachments: list[dict[str, Any]],
        source_node_id: str | None = None,
        step: int | None = None,
        session_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {
            "text": text,
            "attachments": attachments,
            "inject_as": "user",
            "end_current_turn": False,
        }
        if source_node_id:
            data["source_node_id"] = source_node_id
        if session_id:
            data["session_id"] = session_id
        if metadata:
            data["metadata"] = metadata
        return ExecutionEvent(
            event_type=EventType.INPUT_INJECTION,
            data=data,
            step=step,
            node_id=source_node_id,
        )

    @staticmethod
    def script_syntax_error(
        node_id: str,
        line: int | None = None,
        offset: int | None = None,
        message: str | None = None,
        text: str | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {"node_id": node_id}
        if line is not None:
            data["line"] = line
        if offset is not None:
            data["offset"] = offset
        if message:
            data["message"] = message
        if text:
            data["text"] = text
        return ExecutionEvent(event_type=EventType.SCRIPT_SYNTAX_ERROR, data=data, node_id=node_id)

    @staticmethod
    def script_execution_error(
        node_id: str,
        error_type: str,
        message: str,
        traceback: str | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {
            "node_id": node_id,
            "error_type": error_type,
            "message": message,
        }
        if traceback:
            data["traceback"] = traceback
        return ExecutionEvent(event_type=EventType.SCRIPT_EXECUTION_ERROR, data=data, node_id=node_id)

    @staticmethod
    def subgraph_start(
        node_id: str,
        target_pipeline_id: str,
        depth: int,
        input_preview: str | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {
            "node_id": node_id,
            "target_pipeline_id": target_pipeline_id,
            "depth": depth,
        }
        if input_preview:
            data["input_preview"] = input_preview
        return ExecutionEvent(event_type=EventType.SUBGRAPH_START, data=data, node_id=node_id)

    @staticmethod
    def subgraph_complete(
        node_id: str,
        target_pipeline_id: str,
        depth: int,
        execution_time_ms: float,
    ) -> ExecutionEvent:
        return ExecutionEvent(
            event_type=EventType.SUBGRAPH_COMPLETE,
            data={
                "node_id": node_id,
                "target_pipeline_id": target_pipeline_id,
                "depth": depth,
                "execution_time_ms": execution_time_ms,
            },
            node_id=node_id,
        )

    @staticmethod
    def subgraph_error(
        node_id: str,
        target_pipeline_id: str,
        error: str,
        traceback: str | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {
            "node_id": node_id,
            "target_pipeline_id": target_pipeline_id,
            "error": error,
        }
        if traceback:
            data["traceback"] = traceback
        return ExecutionEvent(event_type=EventType.SUBGRAPH_ERROR, data=data, node_id=node_id)
