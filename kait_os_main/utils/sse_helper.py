"""
SSE (Server-Sent Events) Helper Module

Provides a centralized, type-safe way to create SSE events.
Eliminates JSON formatting duplication across the codebase.
"""

import json
import os
import time
from collections.abc import Callable
from enum import Enum
from itertools import count
from typing import Any
from uuid import uuid4

from kait_os_main.core.common.error_payload import normalize_error_payload
from kait_os_main.core.common.events import ensure_event_trace_payload as _ensure_event_trace_payload
from kait_os_main.core.common.events import extract_event_payload as _extract_event_payload
from kait_os_main.core.common.events import get_event_trace_context as _get_event_trace_context
from kait_os_main.core.common.events import normalize_event_envelope as _normalize_event_envelope
from kait_os_main.utils.json_utils import JSONValue, safe_json_dumps
from kait_os_main.utils.sse_event_types import SSEEventType
from kait_os_main.utils.sse_helper_parts.core.graph_events import SSEGraphEventsMixin
from kait_os_main.utils.sse_helper_parts.core.terminal_events import SSETerminalEventsMixin
from kait_os_main.utils.sse_helper_parts.core.viewport_events import SSEViewportEventsMixin

_LLM_TOKEN_FASTPATH_PROFILE_OBSERVER: Callable[[str, float], None] | None = None
_LLM_TOKEN_E2E_DIAGNOSTIC_SEQUENCE = count(1)
_E2E_DIAGNOSTIC_TRUE_VALUES = {"1", "true", "yes", "on"}


def _streaming_e2e_diagnostics_enabled() -> bool:
    return os.getenv("KAIT_STREAMING_E2E_DIAGNOSTICS", "").strip().lower() in _E2E_DIAGNOSTIC_TRUE_VALUES


def _build_llm_token_e2e_diagnostic_fields() -> dict[str, int | float] | None:
    if not _streaming_e2e_diagnostics_enabled():
        return None
    return {
        "server_emit_seq": next(_LLM_TOKEN_E2E_DIAGNOSTIC_SEQUENCE),
        "server_emit_monotonic_ms": round(time.perf_counter() * 1000, 3),
        "server_emit_unix_ms": int(time.time() * 1000),
    }


class SSEHelper(SSEGraphEventsMixin, SSETerminalEventsMixin, SSEViewportEventsMixin):
    """Helper class for creating consistent SSE events."""

    @staticmethod
    def _has_explicit_event_id(event: dict[str, object]) -> bool:
        if "id" in event or "event_id" in event:
            return True
        data = event.get("data")
        return isinstance(data, dict) and ("id" in data or "event_id" in data)

    @staticmethod
    def create_event(event_type: Enum | str, data: JSONValue, event_id: str | None = None) -> str:
        """
        Create a properly formatted SSE event.

        Args:
            event_type: Type of the event (SSEEventType or string)
            data: Event data (will be JSON serialized)
            event_id: Optional event ID for client-side tracking

        Returns:
            JSON string formatted for SSE transmission
        """
        event_name = event_type.value if isinstance(event_type, Enum) else event_type
        if isinstance(data, dict):
            payload = _ensure_event_trace_payload(data)
            envelope_input: dict[str, JSONValue | str] = {"event": event_name, "data": payload}
            if event_id:
                envelope_input["id"] = event_id
            normalized = _normalize_event_envelope(envelope_input)
            if isinstance(normalized, dict):
                return safe_json_dumps(normalized, ensure_ascii=False)

        resolved_event_id = str(event_id).strip() if isinstance(event_id, str) and event_id.strip() else str(uuid4())
        return safe_json_dumps(
            {"event": event_name, "data": data, "id": resolved_event_id},
            ensure_ascii=False,
        )

    @staticmethod
    def create_llm_token_text_delta_event(
        *,
        step: int,
        text: str,
        processor_name: str | None = None,
        group_id: str | None = None,
        node_id: str | None = None,
        event_id: str | None = None,
    ) -> str:
        """Create the hot-path llm_token text-delta event for known primitive fields."""
        observer = _LLM_TOKEN_FASTPATH_PROFILE_OBSERVER
        if observer is not None:
            return SSEHelper._create_llm_token_text_delta_event_profiled(
                step=step,
                text=text,
                processor_name=processor_name,
                group_id=group_id,
                node_id=node_id,
                event_id=event_id,
                observer=observer,
            )
        return SSEHelper._create_llm_token_text_delta_event_unprofiled(
            step=step,
            text=text,
            processor_name=processor_name,
            group_id=group_id,
            node_id=node_id,
            event_id=event_id,
        )

    @staticmethod
    def _llm_token_text_delta_requires_generic(
        *,
        step: object,
        text: object,
        processor_name: object,
        group_id: object,
        node_id: object,
        event_id: object,
    ) -> bool:
        return (
            type(step) is not int
            or not isinstance(text, str)
            or (processor_name is not None and (not isinstance(processor_name, str) or processor_name == ""))
            or (group_id is not None and (not isinstance(group_id, str) or group_id == ""))
            or (node_id is not None and (not isinstance(node_id, str) or node_id == ""))
            or (event_id is not None and not isinstance(event_id, str))
        )

    @staticmethod
    def _llm_token_text_delta_generic_event(
        *,
        step: object,
        text: object,
        processor_name: object,
        group_id: object,
        node_id: object,
        event_id: object,
    ) -> str:
        payload: dict[str, Any] = {"step": step, "delta": {"type": "text", "text": text}}
        if processor_name is not None:
            payload["processor_name"] = processor_name
        if group_id is not None:
            payload["group_id"] = group_id
        if node_id is not None:
            payload["node_id"] = node_id
        return SSEHelper.create_event(
            "llm_token",
            payload,
            event_id=event_id if isinstance(event_id, str) else event_id,
        )

    @staticmethod
    def _render_llm_token_text_delta_event(
        *,
        step: int,
        text: str,
        processor_name: str | None,
        group_id: str | None,
        node_id: str | None,
        normalized_event_id: str,
        trace_context: dict[str, str],
        diagnostic_fields: dict[str, int | float] | None = None,
        observer: Callable[[str, float], None] | None = None,
    ) -> str:
        if observer is None:
            event_id_json = json.dumps(normalized_event_id, ensure_ascii=False)
            data_fields = [
                f'"step":{step}',
                f'"delta":{{"type":"text","text":{json.dumps(text, ensure_ascii=False)}}}',
            ]
            if processor_name:
                data_fields.append(f'"processor_name":{json.dumps(processor_name, ensure_ascii=False)}')
            if group_id:
                data_fields.append(f'"group_id":{json.dumps(group_id, ensure_ascii=False)}')
            if node_id:
                data_fields.append(f'"node_id":{json.dumps(node_id, ensure_ascii=False)}')
            execution_id = trace_context.get("execution_id")
            turn_id = trace_context.get("turn_id")
            if execution_id:
                data_fields.append(f'"execution_id":{json.dumps(execution_id, ensure_ascii=False)}')
            if turn_id:
                data_fields.append(f'"turn_id":{json.dumps(turn_id, ensure_ascii=False)}')
            if diagnostic_fields:
                for key, value in diagnostic_fields.items():
                    data_fields.append(f'"{key}":{value}')
            data_fields.append(f'"event_id":{event_id_json}')
            return '{"event":"llm_token","data":{' + ",".join(data_fields) + '},"id":' + event_id_json + "}"

        started_at = time.perf_counter()
        field_values: list[tuple[str, str]] = [("text", text)]
        observer("data_envelope_dict_allocation", (time.perf_counter() - started_at) * 1000)

        started_at = time.perf_counter()
        if processor_name:
            field_values.append(("processor_name", processor_name))
        if group_id:
            field_values.append(("group_id", group_id))
        if node_id:
            field_values.append(("node_id", node_id))
        observer("optional_field_insertion", (time.perf_counter() - started_at) * 1000)

        execution_id = trace_context.get("execution_id")
        turn_id = trace_context.get("turn_id")
        if execution_id:
            field_values.append(("execution_id", execution_id))
        if turn_id:
            field_values.append(("turn_id", turn_id))
        field_values.append(("event_id", normalized_event_id))

        started_at = time.perf_counter()
        string_values = {key: json.dumps(value, ensure_ascii=False) for key, value in field_values}
        event_id_json = string_values["event_id"]
        data_fields = [
            f'"step":{step}',
            f'"delta":{{"type":"text","text":{string_values["text"]}}}',
        ]
        if "processor_name" in string_values:
            data_fields.append(f'"processor_name":{string_values["processor_name"]}')
        if "group_id" in string_values:
            data_fields.append(f'"group_id":{string_values["group_id"]}')
        if "node_id" in string_values:
            data_fields.append(f'"node_id":{string_values["node_id"]}')
        if "execution_id" in string_values:
            data_fields.append(f'"execution_id":{string_values["execution_id"]}')
        if "turn_id" in string_values:
            data_fields.append(f'"turn_id":{string_values["turn_id"]}')
        if diagnostic_fields:
            for key, value in diagnostic_fields.items():
                data_fields.append(f'"{key}":{value}')
        data_fields.append(f'"event_id":{event_id_json}')
        rendered = '{"event":"llm_token","data":{' + ",".join(data_fields) + '},"id":' + event_id_json + "}"
        observer("json_dumps_serialization", (time.perf_counter() - started_at) * 1000)
        return rendered

    @staticmethod
    def _create_llm_token_text_delta_event_unprofiled(
        *,
        step: object,
        text: object,
        processor_name: object = None,
        group_id: object = None,
        node_id: object = None,
        event_id: object = None,
    ) -> str:
        if (
            SSEHelper._llm_token_text_delta_requires_generic(
                step=step,
                text=text,
                processor_name=processor_name,
                group_id=group_id,
                node_id=node_id,
                event_id=event_id,
            )
        ):
            return SSEHelper._llm_token_text_delta_generic_event(
                step=step,
                text=text,
                processor_name=processor_name,
                group_id=group_id,
                node_id=node_id,
                event_id=event_id,
            )
        normalized_event_id = str(event_id).strip() if isinstance(event_id, str) and event_id.strip() else str(uuid4())
        trace_context = _get_event_trace_context()
        diagnostic_fields = _build_llm_token_e2e_diagnostic_fields()
        return SSEHelper._render_llm_token_text_delta_event(
            step=step,
            text=text,
            processor_name=processor_name if isinstance(processor_name, str) else None,
            group_id=group_id if isinstance(group_id, str) else None,
            node_id=node_id if isinstance(node_id, str) else None,
            normalized_event_id=normalized_event_id,
            trace_context=trace_context,
            diagnostic_fields=diagnostic_fields,
        )

    @staticmethod
    def _create_llm_token_text_delta_event_profiled(
        *,
        step: object,
        text: object,
        processor_name: object = None,
        group_id: object = None,
        node_id: object = None,
        event_id: object = None,
        observer: Callable[[str, float], None],
    ) -> str:
        started_at = time.perf_counter()
        requires_generic = SSEHelper._llm_token_text_delta_requires_generic(
            step=step,
            text=text,
            processor_name=processor_name,
            group_id=group_id,
            node_id=node_id,
            event_id=event_id,
        )
        observer("input_validation_fallback_decision", (time.perf_counter() - started_at) * 1000)
        if requires_generic:
            return SSEHelper._llm_token_text_delta_generic_event(
                step=step,
                text=text,
                processor_name=processor_name,
                group_id=group_id,
                node_id=node_id,
                event_id=event_id,
            )

        started_at = time.perf_counter()
        normalized_event_id = str(event_id).strip() if isinstance(event_id, str) and event_id.strip() else str(uuid4())
        observer("event_id_normalization_uuid4_generation", (time.perf_counter() - started_at) * 1000)

        started_at = time.perf_counter()
        trace_context = _get_event_trace_context()
        observer("trace_context_lookup", (time.perf_counter() - started_at) * 1000)

        diagnostic_fields = _build_llm_token_e2e_diagnostic_fields()
        return SSEHelper._render_llm_token_text_delta_event(
            step=step,
            text=text,
            processor_name=processor_name if isinstance(processor_name, str) else None,
            group_id=group_id if isinstance(group_id, str) else None,
            node_id=node_id if isinstance(node_id, str) else None,
            normalized_event_id=normalized_event_id,
            trace_context=trace_context,
            diagnostic_fields=diagnostic_fields,
            observer=observer,
        )

    @staticmethod
    def parse_event_data(event_data: object) -> dict[str, object] | None:
        """Parse and normalize SSE payloads into canonical event envelope."""
        parsed: dict[str, object] | None = None
        if isinstance(event_data, dict):
            parsed = event_data
        elif isinstance(event_data, str):
            payload = event_data.strip()
            if payload.startswith("data: "):
                payload = payload[6:].strip()
            if not payload:
                return None
            try:
                parsed = json.loads(payload)
            except json.JSONDecodeError:
                return None
            if not isinstance(parsed, dict):
                return None
        else:
            return None

        has_explicit_event_id = SSEHelper._has_explicit_event_id(parsed)
        normalized = _normalize_event_envelope(parsed)
        if not isinstance(normalized, dict):
            return None
        if not has_explicit_event_id:
            normalized.pop("id", None)
            normalized_data = normalized.get("data")
            if isinstance(normalized_data, dict):
                normalized_data.pop("event_id", None)
        return normalized

    @staticmethod
    def normalize_event(event_data: dict[str, object]) -> dict[str, object]:
        """Normalize mixed-shape event dict into canonical envelope."""
        normalized = _normalize_event_envelope(event_data)
        return normalized if isinstance(normalized, dict) else {}

    @staticmethod
    def extract_event_payload(event_data: dict[str, object]) -> dict[str, object]:
        """Extract merged payload dict from event envelope."""
        return _extract_event_payload(event_data)

    @staticmethod
    def error(message: str, details: dict[str, JSONValue] | None = None) -> str:
        """Create an error event."""
        data = {"message": message}
        if details:
            data.update(details)
        return SSEHelper.create_event(SSEEventType.ERROR, data)

    @staticmethod
    def session_initialized(session_id: str) -> str:
        """Create a session initialized event."""
        return SSEHelper.create_event(SSEEventType.SESSION_INITIALIZED, {"session_id": str(session_id)})

    @staticmethod
    def pipeline_start(pipeline_id: str, total_steps: int, ai_instance_name: str | None = None) -> str:
        """Create a pipeline start event."""
        data = {"pipeline_id": pipeline_id, "total_steps": total_steps}
        if ai_instance_name:
            data["ai_instance_name"] = ai_instance_name
        return SSEHelper.create_event(SSEEventType.PIPELINE_START, data)

    @staticmethod
    def pipeline_end(final_response: JSONValue) -> str:
        """Create a pipeline end event."""
        return SSEHelper.create_event(SSEEventType.PIPELINE_END, {"final_response": final_response})

    @staticmethod
    def processor_start(
        step: int,
        processor_name: str,
        processor_type: str,
        total_steps: int | None = None,
        show_reasoning: bool | None = None,
        reasoning_effort: str | None = None,
    ) -> str:
        """Create a processor start event."""
        data = {"step": step, "processor_name": processor_name, "processor_type": processor_type}
        if total_steps is not None:
            data["total_steps"] = total_steps
        if show_reasoning is not None:
            data["show_reasoning"] = show_reasoning
        if reasoning_effort is not None:
            data["reasoning_effort"] = reasoning_effort
        return SSEHelper.create_event(SSEEventType.PROCESSOR_START, data)

    @staticmethod
    def processor_output(step: int, output: JSONValue, processor_name: str | None = None, node_id: str | None = None) -> str:
        """Create a processor output event."""
        data = {"step": step, "output": output}
        if processor_name:
            data["processor_name"] = processor_name
        if node_id:
            data["node_id"] = node_id
        return SSEHelper.create_event(SSEEventType.PROCESSOR_OUTPUT, data)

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
    ) -> str:
        """
        Create a processor complete event with metadata (Kimi-style).

        Args:
            step: Processor step number
            processor_name: Name of the processor
            execution_time_ms: Total execution time in milliseconds
            input_tokens: Number of input tokens
            output_tokens: Number of output tokens
            total_tokens: Total tokens (input + output)
            thinking_time_ms: Time spent in reasoning/thinking mode
            node_id: Node ID in the graph
        """
        data = {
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

        return SSEHelper.create_event(SSEEventType.PROCESSOR_COMPLETE, data)

    @staticmethod
    def processor_error(step: int, error: object, processor_name: str | None = None) -> str:
        """Create a processor error event."""
        error_payload = normalize_error_payload(error, default_code="processor_error")
        data = {
            "step": step,
            "error": error_payload.get("message", "Unknown error"),
            "error_payload": error_payload,
        }
        if isinstance(error_payload.get("code"), str):
            data["error_code"] = error_payload["code"]
        if processor_name:
            data["processor_name"] = processor_name
        return SSEHelper.create_event(SSEEventType.PROCESSOR_ERROR, data)

    @staticmethod
    def intermediate_token(content: str, step: int | None = None, index: int | None = None) -> str:
        """Create an intermediate token event for streaming."""
        data = {"content": content}
        if step is not None:
            data["step"] = step
        if index is not None:
            data["index"] = index
        return SSEHelper.create_event(SSEEventType.INTERMEDIATE_TOKEN, data)

    @staticmethod
    def thinking(
        content: str,
        step: int | None = None,
        *,
        new_item: bool = False,
        snapshot: bool = False,
    ) -> str:
        """Create a standardized thinking event for reasoning streams.

        ``snapshot`` marks a complete reasoning block produced by one
        non-streaming call. Without it the consumer cannot tell a whole-round
        snapshot from a provider replay of the same stream, and it merges a
        later round's reasoning into the previous round's visible block.
        """
        data = {"content": content}
        if step is not None:
            data["step"] = step
        if snapshot:
            data["thinking_snapshot"] = True
        if new_item or snapshot:
            # A complete snapshot is always its own visible reasoning item.
            data["new_thinking_item"] = True
        return SSEHelper.create_event(SSEEventType.THINKING, data)

    @staticmethod
    def final_chunk(content: str, step: int | None = None, finish_reason: str | None = None) -> str:
        """Create a final chunk event."""
        data = {"content": content}
        if step is not None:
            data["step"] = step
        if finish_reason:
            data["finish_reason"] = finish_reason
        return SSEHelper.create_event(SSEEventType.FINAL_CHUNK, data)

    @staticmethod
    def tool_call(
        tool_name: str, arguments: dict[str, JSONValue], call_id: str | None = None, step: int | None = None
    ) -> str:
        """Create a tool call event."""
        data = {"tool_name": tool_name, "arguments": arguments}
        if call_id:
            data["call_id"] = call_id
        if step is not None:
            data["step"] = step
        return SSEHelper.create_event(SSEEventType.TOOL_CALL, data)

    @staticmethod
    def tool_result(tool_name: str, result: JSONValue, call_id: str | None = None, step: int | None = None) -> str:
        """Create a tool result event."""
        data = {"tool_name": tool_name, "result": result}
        if call_id:
            data["call_id"] = call_id
        if step is not None:
            data["step"] = step
        return SSEHelper.create_event(SSEEventType.TOOL_RESULT, data)

    @staticmethod
    def tool_delegation(from_processor: str, to_processor: str, context: dict[str, JSONValue]) -> str:
        """Create a tool delegation event."""
        return SSEHelper.create_event(
            SSEEventType.TOOL_DELEGATION,
            {"from_processor": from_processor, "to_processor": to_processor, "delegation_context": context},
        )

    @staticmethod
    def conditional_branch(from_node: str, to_node: str, condition: str | None = None) -> str:
        """Create a conditional branch event."""
        data = {"from_node": from_node, "to_node": to_node}
        if condition:
            data["condition"] = condition
        return SSEHelper.create_event(SSEEventType.CONDITIONAL_BRANCH, data)

    @staticmethod
    def reasoning_start(step: int) -> str:
        """Create a reasoning start event (for o1 models)."""
        return SSEHelper.create_event(SSEEventType.REASONING_START, {"step": step})

    @staticmethod
    def reasoning_end(step: int) -> str:
        """Create a reasoning end event (for o1 models)."""
        return SSEHelper.create_event(SSEEventType.REASONING_END, {"step": step})

    @staticmethod
    def ai_attachment(attachment_data: dict[str, JSONValue]) -> str:
        """Create an AI attachment event."""
        return SSEHelper.create_event(SSEEventType.AI_ATTACHMENT, attachment_data)

    @staticmethod
    def warning(message: str, details: dict[str, JSONValue] | None = None) -> str:
        """Create a warning event."""
        data = {"message": message}
        if details:
            data.update(details)
        return SSEHelper.create_event(SSEEventType.WARNING, data)

    @staticmethod
    def info(message: str, details: dict[str, JSONValue] | None = None) -> str:
        """Create an info event."""
        data = {"message": message}
        if details:
            data.update(details)
        return SSEHelper.create_event(SSEEventType.INFO, data)

    @staticmethod
    def file_changed(
        file_path: str, change_type: str, processor_id: str | None = None, timestamp: str | None = None
    ) -> str:
        """Create a file changed event."""
        data = {
            "file_path": file_path,
            "change_type": change_type,  # "modified", "created", "deleted"
        }
        if processor_id:
            data["processor_id"] = processor_id
        if timestamp:
            data["timestamp"] = timestamp
        return SSEHelper.create_event(SSEEventType.FILE_CHANGED, data)

    @staticmethod
    def file_watch_started(files: list, folders: list, processor_id: str | None = None) -> str:
        """Create a file watch started event."""
        data = {"watched_files": files, "watched_folders": folders}
        if processor_id:
            data["processor_id"] = processor_id
        return SSEHelper.create_event(SSEEventType.FILE_WATCH_STARTED, data)


# Convenience instance for direct imports
sse = SSEHelper()
