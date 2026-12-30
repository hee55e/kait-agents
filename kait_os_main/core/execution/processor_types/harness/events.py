"""KAIT event shapes emitted by harness processors.

A harness owns its own agent loop, so these events are the only contract the
rest of KAIT sees: the same ``llm_token`` / ``thinking`` / ``tool_call`` /
``tool_output`` names the LLM processor streams, plus the terminal
``_internal_result`` envelope.
"""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.events import InternalEventType


def llm_token(content: str, *, step: int | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {"content": content}
    if step is not None:
        data["step"] = step
    return {"event": "llm_token", "data": data}


def thinking(content: str, *, step: int | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {"content": content}
    if step is not None:
        data["step"] = step
    return {"event": "thinking", "data": data}


def tool_call(
    tool_name: str,
    tool_arguments: dict[str, Any],
    tool_call_id: str,
    *,
    step: int | None = None,
    output_type: str = "default",
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "tool_name": tool_name,
        "original_name": tool_name,
        "arguments": tool_arguments,
        "tool_args": tool_arguments,
        "tool_call_id": tool_call_id,
        "output_type": output_type,
    }
    if step is not None:
        data["step"] = step
    return {"event": "tool_call", "data": data}


def tool_output(
    tool_name: str | None,
    content: Any,
    tool_call_id: str,
    *,
    is_success: bool = True,
    error: str | None = None,
    step: int | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "tool_name": tool_name or "tool",
        "content": content,
        "tool_call_id": tool_call_id,
        "is_success": is_success,
    }
    if error:
        data["error"] = error
    if step is not None:
        data["step"] = step
    return {"event": "tool_output", "data": data}


def result(output: Any, metadata: dict[str, Any]) -> dict[str, Any]:
    return {
        "event": InternalEventType.RESULT.value,
        "data": {"output": output, "metadata": metadata},
    }
