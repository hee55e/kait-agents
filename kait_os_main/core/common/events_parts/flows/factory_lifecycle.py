from __future__ import annotations

from typing import Any

from kait_os_main.core.common.error_payload import normalize_error_payload
from kait_os_main.core.common.persistable_processors import (
    resolve_persistable_processors,
    set_persistable_processors,
)
from kait_os_main.core.common.events_parts.contracts.types import EventType
from kait_os_main.core.common.events_parts.execution.model import ExecutionEvent


class EventFactoryLifecycleMixin:
    """Lifecycle-oriented event factory methods."""

    @staticmethod
    def create(
        event_type: EventType | str,
        data: dict[str, Any],
        step: int | None = None,
        node_id: str | None = None,
        processor_name: str | None = None,
        execution_id: str | None = None,
        turn_id: str | None = None,
        sequence: int | None = None,
    ) -> ExecutionEvent:
        return ExecutionEvent(
            event_type=event_type,
            data=data,
            step=step,
            node_id=node_id,
            processor_name=processor_name,
            execution_id=execution_id,
            turn_id=turn_id,
            sequence=sequence,
        )

    @staticmethod
    def error(message: str, details: dict[str, Any] | None = None) -> ExecutionEvent:
        data = {"message": message}
        if details:
            data.update(details)
        return ExecutionEvent(event_type=EventType.ERROR, data=data)

    @staticmethod
    def processor_start(
        step: int,
        name: str,
        description: str | None = None,
        is_terminal: bool = False,
        node_id: str | None = None,
        processor_type: str = "unknown",
        sequence: int | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {
            "step": step,
            "name": name,
            "is_terminal": is_terminal,
            "is_graph_terminal": is_terminal,
            "processor_name": name,
            "processor_type": processor_type,
        }
        if description:
            data["description"] = description
        if node_id:
            data["node_id"] = node_id

        return ExecutionEvent(
            event_type=EventType.PROCESSOR_START,
            data=data,
            step=step,
            node_id=node_id,
            processor_name=name,
            sequence=sequence,
        )

    @staticmethod
    def processor_output(
        step: int,
        output: Any,
        processor_name: str | None = None,
        node_id: str | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {"step": step, "output": output}
        if processor_name:
            data["processor_name"] = processor_name
        if node_id:
            data["node_id"] = node_id
        return ExecutionEvent(
            event_type=EventType.PROCESSOR_OUTPUT,
            data=data,
            step=step,
            node_id=node_id,
            processor_name=processor_name,
        )

    @staticmethod
    def processor_complete(
        step: int,
        processor_name: str,
        execution_time_ms: float,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        total_tokens: int | None = None,
        thinking_time_ms: float | None = None,
        node_id: str | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {
            "step": step,
            "processor_name": processor_name,
            "execution_time_ms": execution_time_ms,
            "execution_time_s": execution_time_ms / 1000,
        }
        if input_tokens is not None:
            data["input_tokens"] = input_tokens
        if output_tokens is not None:
            data["output_tokens"] = output_tokens
        if total_tokens is not None:
            data["total_tokens"] = total_tokens
            if execution_time_ms > 0:
                data["tokens_per_second"] = total_tokens / (execution_time_ms / 1000)
        if thinking_time_ms is not None:
            data["thinking_time_ms"] = thinking_time_ms
        if node_id is not None:
            data["node_id"] = node_id

        return ExecutionEvent(
            event_type=EventType.PROCESSOR_COMPLETE,
            data=data,
            step=step,
            node_id=node_id,
            processor_name=processor_name,
        )

    @staticmethod
    def processor_error(
        step: int,
        error: Any,
        processor_name: str | None = None,
        node_id: str | None = None,
        error_type: str | None = None,
        traceback: str | None = None,
        processor_type: str | None = None,
    ) -> ExecutionEvent:
        error_payload = normalize_error_payload(error, default_code=error_type or "processor_error")
        data: dict[str, Any] = {
            "step": step,
            "error": error_payload.get("message", "Unknown error"),
            "error_payload": error_payload,
        }
        if isinstance(error_payload.get("code"), str):
            data["error_code"] = error_payload["code"]
        if processor_name:
            data["processor_name"] = processor_name
        if node_id:
            data["node_id"] = node_id
        if error_type:
            data["error_type"] = error_type
        if traceback:
            data["traceback"] = traceback
        if processor_type:
            data["processor_type"] = processor_type

        return ExecutionEvent(
            event_type=EventType.PROCESSOR_ERROR,
            data=data,
            step=step,
            node_id=node_id,
            processor_name=processor_name,
        )

    @staticmethod
    def pipeline_start(
        pipeline_id: str,
        total_steps: int,
        ai_instance_name: str | None = None,
        execution_id: str | None = None,
        turn_id: str | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {"pipeline_id": pipeline_id, "total_steps": total_steps}
        if ai_instance_name:
            data["ai_instance_name"] = ai_instance_name
        return ExecutionEvent(
            event_type=EventType.PIPELINE_START,
            data=data,
            execution_id=execution_id,
            turn_id=turn_id,
        )

    @staticmethod
    def pipeline_end(
        final_response: Any,
        terminal_processors: list[dict] | None = None,
        persistable_processors: list[dict] | None = None,
        pipeline_state: dict | None = None,
        metadata: dict | None = None,
        execution_id: str | None = None,
        turn_id: str | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {"final_response": final_response}
        resolved_processors = resolve_persistable_processors(
            {
                "persistable_processors": persistable_processors,
                "terminal_processors": terminal_processors,
            }
        )
        if persistable_processors is not None or terminal_processors is not None:
            set_persistable_processors(data, resolved_processors)
        if pipeline_state is not None:
            data["pipeline_state"] = pipeline_state
        if metadata is not None:
            data["metadata"] = metadata
        return ExecutionEvent(
            event_type=EventType.PIPELINE_END,
            data=data,
            execution_id=execution_id,
            turn_id=turn_id,
        )

    @staticmethod
    def pipeline_interrupted(
        final_response: Any,
        terminal_processors: list[dict] | None = None,
        persistable_processors: list[dict] | None = None,
        pipeline_state: dict | None = None,
        metadata: dict | None = None,
        reason: str = "cancelled",
        execution_id: str | None = None,
        turn_id: str | None = None,
        error_info: dict | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {
            "final_response": final_response,
            "interrupted": True,
            "reason": reason,
        }
        if error_info:
            data["error_info"] = error_info
        resolved_processors = resolve_persistable_processors(
            {
                "persistable_processors": persistable_processors,
                "terminal_processors": terminal_processors,
            }
        )
        if persistable_processors is not None or terminal_processors is not None:
            set_persistable_processors(data, resolved_processors)
        if pipeline_state is not None:
            data["pipeline_state"] = pipeline_state
        if metadata is not None:
            data["metadata"] = metadata
        return ExecutionEvent(
            event_type=EventType.PIPELINE_INTERRUPTED,
            data=data,
            execution_id=execution_id,
            turn_id=turn_id,
        )

    @staticmethod
    def llm_token(content: str, step: int | None = None, sequence: int | None = None) -> ExecutionEvent:
        return ExecutionEvent(
            event_type=EventType.LLM_TOKEN,
            data={"content": content},
            step=step,
            sequence=sequence,
        )

    @staticmethod
    def thinking(content: str, step: int | None = None) -> ExecutionEvent:
        return ExecutionEvent(
            event_type=EventType.THINKING,
            data={"content": content},
            step=step,
        )

    @staticmethod
    def session_initialized(session_id: str) -> ExecutionEvent:
        return ExecutionEvent(
            event_type=EventType.SESSION_INITIALIZED,
            data={"session_id": str(session_id)},
        )

    @staticmethod
    def warning(message: str, details: dict[str, Any] | None = None) -> ExecutionEvent:
        data = {"message": message}
        if details:
            data.update(details)
        return ExecutionEvent(event_type=EventType.WARNING, data=data)

    @staticmethod
    def info(message: str, details: dict[str, Any] | None = None) -> ExecutionEvent:
        data = {"message": message}
        if details:
            data.update(details)
        return ExecutionEvent(event_type=EventType.INFO, data=data)
