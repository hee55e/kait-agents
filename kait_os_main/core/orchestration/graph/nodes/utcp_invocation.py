from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast
from uuid import UUID, uuid4

from kait_os_main.core.common.enums import ProcessorType
from kait_os_main.core.common.interrupts import InterruptInfo, apply_interrupt_defaults
from kait_os_main.core.orchestration.dependencies import OrchestrationUnitOfWorkPort

from ..internal_events import InternalEventType, build_interrupt_request

if TYPE_CHECKING:
    from ..execution_context import ExecutionContext


@dataclass
class TempUTCPProcessor:
    processor_id: UUID
    name: str
    description: str
    config: dict[str, object]
    processor_type: str = ProcessorType.UTCP.value
    allowed_tools: list[object] = field(default_factory=list)
    perception_pipeline: list[object] = field(default_factory=list)
    exclude_from_final_context: bool = False
    perception_config: dict[str, object] = field(default_factory=dict)


@dataclass
class UTCPNodeInvocation:
    """Shared ProcessorRouter lifecycle for graph-only API and Tool nodes."""

    node_id: str
    node_name: str
    description: str
    config: dict[str, object]
    ctx: "ExecutionContext"
    step: int
    db: object | None = None
    user: object | None = None
    unit_of_work: OrchestrationUnitOfWorkPort | None = None
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger(__name__))
    final_output: object | None = field(default=None, init=False)
    result_metadata: dict[str, object] | None = field(default=None, init=False)
    interrupted: bool = field(default=False, init=False)

    async def stream(self) -> AsyncGenerator[object, None]:
        from kait_os_main.core.execution import ProcessorRouter

        processor = TempUTCPProcessor(
            processor_id=uuid4(),
            name=self.node_name,
            description=self.description,
            config=self.config,
        )
        router = ProcessorRouter(
            db=self.db,
            user=self.user,
            session_id=self.ctx.session_id,
            ai_instance_id=self.ctx.ai_instance_id,
            execution_log_service=self.ctx.execution_log_service,
        )
        pipeline_state = {
            "node_id": self.node_id,
            "parallel_group_id": self.ctx.parallel_group_id,
            "execution_logs": self.ctx.accumulated_logs,
            "current_step": self.step,
            "total_steps": self.ctx.total_steps,
            "current_node_id": self.node_id,
            "session_id": str(self.ctx.session_id),
            "ai_instance_id": str(self.ctx.ai_instance_id),
        }

        async for event in router.stream_with_context(
            processor=processor,
            input_text=str(self.ctx.current_input) if self.ctx.current_input else "",
            context={"context": None},
            execution_logs=self.ctx.accumulated_logs,
            step=self.step,
            total_steps=self.ctx.total_steps,
            pipeline_state=pipeline_state,
            unit_of_work=self.unit_of_work,
        ):
            if isinstance(event, str):
                try:
                    event_data = json.loads(event)
                    event_type = event_data.get("event")
                    if event_type == InternalEventType.INTERRUPT.value:
                        interrupt_data = event_data.get("data", {})
                        if isinstance(interrupt_data, dict):
                            interrupt_info = cast(InterruptInfo, interrupt_data)
                            apply_interrupt_defaults(
                                interrupt_info,
                                continue_node_id=self.node_id,
                                source_node_id=self.node_id,
                            )
                            self.interrupted = True
                            yield build_interrupt_request(interrupt_info)
                            return
                    if event_type == InternalEventType.RESULT.value:
                        result_data = event_data.get("data", {})
                        if isinstance(result_data, dict):
                            output = result_data.get("output", {})
                            self.final_output = output.get("result") if isinstance(output, dict) else output
                            metadata = result_data.get("metadata")
                            self.result_metadata = metadata if isinstance(metadata, dict) else None
                except json.JSONDecodeError:
                    self.logger.debug("[UTCPNodeInvocation] Failed to parse event JSON")
                except Exception as exc:
                    self.logger.warning("[UTCPNodeInvocation] Unexpected error processing event: %s", exc)

            yield event
