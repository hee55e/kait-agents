"""Runtime helpers for LLM node execution."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.core.common.enums import ContentPartType, NodeType, ProcessorType
from kait_os_main.core.common.events import EventType
from kait_os_main.core.common.interrupts import InterruptInfo
from kait_os_main.core.common.events import InternalEventType

logger = logging.getLogger(__name__)


@dataclass
class TempProcessor:
    processor_id: UUID
    name: str
    description: str
    processor_type: str
    config: dict[str, Any]
    user_id: str | UUID | None = None
    metadata: dict[str, Any] | None = None
    allowed_tools: list[Any] | None = None
    perception_pipeline: list[Any] | None = None
    exclude_from_final_context: bool = False
    perception_config: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.allowed_tools is None:
            self.allowed_tools = []
        if self.perception_pipeline is None:
            self.perception_pipeline = []
        if self.perception_config is None:
            self.perception_config = {}
        if self.metadata is None and self.user_id is not None:
            self.metadata = {"user_id": self.user_id}


@dataclass
class LLMStreamState:
    final_output: Any = ""
    full_output: Any = ""
    result_metadata: dict[str, Any] | None = None
    has_streamed: bool = False
    interrupted: bool = False


def build_enforced_llm_config(llm_config: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Apply inline LLM node recursion policy defaults."""
    enable_tool_recursion = bool(llm_config.get("enable_tool_recursion", False))
    max_iterations = llm_config.get("max_iterations")
    if max_iterations is None:
        max_iterations = 200 if enable_tool_recursion else 1
    enforced_config = {
        **llm_config,
        "enable_tool_recursion": enable_tool_recursion,
        "max_iterations": max_iterations,
    }
    return enforced_config, enable_tool_recursion


def build_temp_processor(
    *,
    node_name: str,
    llm_config: dict[str, Any],
    user: Any,
    ctx_user_id: str | None,
) -> TempProcessor:
    """Build transient processor payload for ProcessorRouter."""
    enforced_config, enable_tool_recursion = build_enforced_llm_config(llm_config)

    temp_user_id = None
    if user is not None and getattr(user, "user_id", None):
        temp_user_id = user.user_id
    elif ctx_user_id:
        temp_user_id = ctx_user_id

    allowed_tools = llm_config.get("tools", []) if enable_tool_recursion else []
    return TempProcessor(
        processor_id=uuid4(),
        name=node_name,
        description=llm_config.get("system_prompt", "")[:100],
        processor_type=ProcessorType.LLM.value,
        config=enforced_config,
        user_id=temp_user_id,
        allowed_tools=allowed_tools,
    )


def build_pipeline_state(
    *,
    ctx: Any,
    node_id: str,
    step: int,
    user: Any,
) -> dict[str, Any]:
    pipeline_state = {
        "session_id": str(ctx.session_id),
        "ai_instance_id": str(ctx.ai_instance_id),
        "user_id": str(user.user_id) if user else None,
        "execution_logs": ctx.accumulated_logs,
        "current_step": step,
        "total_steps": ctx.total_steps,
        "current_node_id": node_id,
        "node_id": node_id,
    }
    execution_id = str(getattr(ctx, "execution_id", "") or "").strip()
    if execution_id:
        pipeline_state["execution_id"] = execution_id
    turn_id = str(getattr(ctx, "turn_id", "") or "").strip()
    if turn_id:
        pipeline_state["turn_id"] = turn_id
    request_input_data = getattr(ctx, "request_input_data", None)
    if isinstance(request_input_data, dict):
        pipeline_state["execution_input_data"] = request_input_data
        pipeline_state["input_data"] = request_input_data
        current_turn_user_message_id = request_input_data.get("current_turn_user_message_id")
        if current_turn_user_message_id not in (None, ""):
            pipeline_state["current_turn_user_message_id"] = str(current_turn_user_message_id)
        request_metadata = request_input_data.get("metadata")
        if isinstance(request_metadata, dict):
            pipeline_state["request_metadata"] = request_metadata

    if ctx.parallel_group_id:
        pipeline_state["parallel_group_id"] = ctx.parallel_group_id
    return pipeline_state


def create_processor_router(*, ctx: Any, user: Any, db: Any):
    from kait_os_main.core.execution import ProcessorRouter

    return ProcessorRouter(
        db=db,
        user=user,
        session_id=ctx.session_id,
        ai_instance_id=ctx.ai_instance_id,
        execution_log_service=ctx.execution_log_service,
    )


def _decorate_stream_event(
    *,
    event_data: dict[str, Any],
    node_id: str,
    parallel_group_id: str | None,
) -> str:
    data = event_data.get("data", {})
    if not isinstance(data, dict):
        data = {}
    if "node_id" not in data:
        data["node_id"] = node_id
    if "group_id" not in data and parallel_group_id:
        data["group_id"] = parallel_group_id
    event_data["data"] = data
    return json.dumps(event_data, ensure_ascii=False)


def _capture_result_event(state: LLMStreamState, event_data: dict[str, Any]) -> None:
    data = event_data.get("data", {})
    output = data.get("output", "")
    if isinstance(output, dict):
        state.final_output = output.get(ContentPartType.TEXT.value, "")
        state.full_output = output.get("content") or state.final_output
    else:
        state.final_output = output
        state.full_output = output
    metadata = data.get("metadata")
    if isinstance(metadata, dict):
        state.result_metadata = metadata


def process_stream_event(
    *,
    event: Any,
    state: LLMStreamState,
    node_id: str,
    parallel_group_id: str | None,
) -> tuple[Any, InterruptInfo | None]:
    """Parse/process router stream event and update stream state."""
    if not isinstance(event, str):
        return event, None

    try:
        event_data = json.loads(event)
    except json.JSONDecodeError:
        if f"event: {EventType.LLM_TOKEN.value}" in event:
            state.has_streamed = True
        logger.debug("Failed to parse LLM event JSON")
        return event, None
    except Exception as exc:  # pragma: no cover
        logger.warning("Unexpected error processing LLM event: %s", exc)
        return event, None

    event_name = event_data.get("event")
    if event_name == InternalEventType.INTERRUPT.value:
        interrupt_info: InterruptInfo = event_data.get("data", {})
        return None, interrupt_info

    if event_name in (EventType.LLM_TOKEN.value, EventType.FINAL_CHUNK.value):
        if event_name == EventType.LLM_TOKEN.value:
            state.has_streamed = True
        return _decorate_stream_event(
            event_data=event_data,
            node_id=node_id,
            parallel_group_id=parallel_group_id,
        ), None

    if event_name == InternalEventType.RESULT.value:
        _capture_result_event(state, event_data)
    return event, None


def build_merged_metadata(
    *,
    llm_config: dict[str, Any],
    node_id: str,
    input_type: str,
    result_metadata: dict[str, Any] | None,
) -> dict[str, Any]:
    merged = {
        "model": llm_config.get("model"),
        "provider": llm_config.get("provider"),
        "node_type": NodeType.LLM.value,
        "node_id": node_id,
        "input_type": input_type,
    }
    if result_metadata:
        merged.update(result_metadata)
        logger.debug("[LLMNodeExecutor] Merged result_metadata keys: %s", list(result_metadata.keys()))
    return merged
