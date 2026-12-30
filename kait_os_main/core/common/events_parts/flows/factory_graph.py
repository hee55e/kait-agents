from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from kait_os_main.core.common.events_parts.contracts.types import EventType
from kait_os_main.core.common.events_parts.execution.model import ExecutionEvent


class EventFactoryGraphMixin:
    """Graph-flow and orchestration event factory methods."""

    @staticmethod
    def conditional_branch(
        from_node: str,
        to_node: str | None,
        processor_name: str | None = None,
        to_processor: str | None = None,
        condition_met: bool = True,
        new_total_steps: int | None = None,
        current_step: int | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {
            "from_node": from_node,
            "to_node": to_node,
            "condition_met": condition_met,
        }
        if processor_name:
            data["processor_name"] = processor_name
        if to_processor:
            data["to_processor"] = to_processor
        if new_total_steps is not None:
            data["new_total_steps"] = new_total_steps
        if current_step is not None:
            data["current_step"] = current_step
        return ExecutionEvent(
            event_type=EventType.CONDITIONAL_BRANCH,
            data=data,
            step=current_step,
        )

    @staticmethod
    def awaiting_input(
        node_id: str,
        node_name: str,
        prompt: str,
        input_type: str = "approval",
        choices: list[str] | None = None,
        timeout_seconds: int | None = None,
        pending_output: str | None = None,
        step: int | None = None,
        session_id: str | None = None,
        continue_node_id: str | None = None,
        reject_node_id: str | None = None,
        execution_id: str | None = None,
        turn_id: str | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {
            "node_id": node_id,
            "node_name": node_name,
            "prompt": prompt,
            "input_type": input_type,
        }
        if timeout_seconds is not None:
            data["timeout_seconds"] = timeout_seconds
        if choices:
            data["choices"] = choices
        if pending_output:
            data["pending_output"] = pending_output
        if session_id:
            data["session_id"] = session_id
        if continue_node_id:
            data["continue_node_id"] = continue_node_id
        if reject_node_id:
            data["reject_node_id"] = reject_node_id

        return ExecutionEvent(
            event_type=EventType.AWAITING_INPUT,
            data=data,
            step=step,
            node_id=node_id,
            execution_id=execution_id,
            turn_id=turn_id,
        )

    @staticmethod
    def interrupt_requested(
        checkpoint_id: str | None,
        source_node_id: str,
        continue_node_id: str | None = None,
        reject_node_id: str | None = None,
        interrupt_type: str = "approval",
        message: str = "계속 진행하시겠습니까?",
        timeout_seconds: int | None = None,
        pending_output: Any | None = None,
        tool_name: str | None = None,
        skeleton_args: dict[str, Any] | None = None,
        risk_level: str | None = None,
        resume_token: str | None = None,
        current_step: int | None = None,
        session_id: str | None = None,
        execution_id: str | None = None,
        turn_id: str | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {
            "checkpoint_id": checkpoint_id,
            "source_node_id": source_node_id,
            "continue_node_id": continue_node_id,
            "reject_node_id": reject_node_id,
            "interrupt_type": interrupt_type,
            "message": message,
        }
        if timeout_seconds:
            data["timeout_seconds"] = timeout_seconds
        if pending_output is not None:
            data["pending_output"] = pending_output
        if tool_name:
            data["tool_name"] = tool_name
        if skeleton_args is not None:
            data["skeleton_args"] = skeleton_args
        if risk_level:
            data["risk_level"] = risk_level
        if resume_token:
            data["resume_token"] = resume_token
        if current_step is not None:
            data["current_step"] = current_step
        if session_id:
            data["session_id"] = session_id

        return ExecutionEvent(
            event_type=EventType.INTERRUPT_REQUESTED,
            data=data,
            step=current_step,
            node_id=source_node_id,
            execution_id=execution_id,
            turn_id=turn_id,
        )

    @staticmethod
    def node_error(
        node_id: str,
        error: str,
        processor_name: str | None = None,
        handled_by: str | None = None,
        error_type: str | None = None,
        traceback: str | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {"node_id": node_id, "error": str(error)}
        if processor_name:
            data["processor_name"] = processor_name
        if handled_by:
            data["handled_by"] = handled_by
        if error_type:
            data["error_type"] = error_type
        if traceback:
            data["traceback"] = traceback
        return ExecutionEvent(
            event_type=EventType.NODE_ERROR,
            data=data,
            node_id=node_id,
            processor_name=processor_name,
        )

    @staticmethod
    def selective_route_chosen(
        selected_options: list[str],
        targets: list[str],
        step: int | None = None,
        processor_name: str | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {
            "selected_options": selected_options,
            "targets": targets,
        }
        if processor_name:
            data["processor_name"] = processor_name
        return ExecutionEvent(
            event_type=EventType.SELECTIVE_ROUTE_CHOSEN,
            data=data,
            step=step,
            processor_name=processor_name,
        )

    @staticmethod
    def loop_iteration(
        iteration: int,
        max_iterations: int | None = None,
        targets: list[str] | None = None,
        step: int | None = None,
        processor_name: str | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {"iteration": iteration}
        if max_iterations is not None:
            data["max_iterations"] = max_iterations
        if targets:
            data["targets"] = targets
        if processor_name:
            data["processor_name"] = processor_name
        return ExecutionEvent(
            event_type=EventType.LOOP_ITERATION,
            data=data,
            step=step,
            processor_name=processor_name,
        )

    @staticmethod
    def parallel_execution_complete(
        nodes: list[str],
        results_count: int,
        merge_node: str | None = None,
        group_id: str | None = None,
        step: int | None = None,
        execution_id: str | None = None,
        turn_id: str | None = None,
        sequence: int | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {
            "nodes": nodes,
            "results_count": results_count,
        }
        if merge_node:
            data["merge_node"] = merge_node
        if group_id:
            data["group_id"] = group_id
        return ExecutionEvent(
            event_type=EventType.PARALLEL_EXECUTION_COMPLETE,
            data=data,
            step=step,
            execution_id=execution_id,
            turn_id=turn_id,
            sequence=sequence,
        )

    @staticmethod
    def parallel_group_start(
        group_id: str,
        expected_nodes: list[str],
        step: int | None = None,
        execution_id: str | None = None,
        turn_id: str | None = None,
        sequence: int | None = None,
    ) -> ExecutionEvent:
        return ExecutionEvent(
            event_type=EventType.PARALLEL_GROUP_START,
            data={"group_id": group_id, "expected_nodes": expected_nodes},
            step=step,
            execution_id=execution_id,
            turn_id=turn_id,
            sequence=sequence,
        )

    @staticmethod
    def graph_node_update(
        node_id: str,
        status: str,
        timestamp: str | None = None,
        step: int | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {
            "node_id": node_id,
            "status": status,
            "timestamp": timestamp or datetime.now(UTC).isoformat(),
        }
        if step is not None:
            data["step"] = step
        return ExecutionEvent(
            event_type=EventType.GRAPH_NODE_UPDATE,
            data=data,
            node_id=node_id,
            step=step,
        )

    @staticmethod
    def graph_edge_traversal(
        source: str,
        target: str,
        timestamp: str | None = None,
        step: int | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {
            "source": source,
            "target": target,
            "timestamp": timestamp or datetime.now(UTC).isoformat(),
        }
        if step is not None:
            data["step"] = step
        return ExecutionEvent(event_type=EventType.GRAPH_EDGE_TRAVERSAL, data=data, step=step)

    @staticmethod
    def execution_resumed(
        checkpoint_id: str,
        user_decision: str,
        continue_node_id: str,
        current_step: int | None = None,
    ) -> ExecutionEvent:
        data: dict[str, Any] = {
            "checkpoint_id": checkpoint_id,
            "user_decision": user_decision,
            "continue_node_id": continue_node_id,
        }
        if current_step is not None:
            data["current_step"] = current_step
        return ExecutionEvent(event_type=EventType.EXECUTION_RESUMED, data=data, step=current_step)

    @staticmethod
    def execution_rejected(
        checkpoint_id: str,
        message: str = "Execution rejected by user",
    ) -> ExecutionEvent:
        return ExecutionEvent(
            event_type=EventType.EXECUTION_REJECTED,
            data={"checkpoint_id": checkpoint_id, "message": message},
        )

    @staticmethod
    def branches_received(
        node_id: str,
        branch_count: int,
        branches: list[str],
    ) -> ExecutionEvent:
        return ExecutionEvent(
            event_type=EventType.BRANCHES_RECEIVED,
            data={
                "node_id": node_id,
                "branch_count": branch_count,
                "branches": branches,
            },
            node_id=node_id,
        )

    @staticmethod
    def await_source_received(
        waiting_node_id: str,
        completed_source_id: str,
        received_count: int,
        total_count: int,
        pending_sources: list[str],
    ) -> ExecutionEvent:
        return ExecutionEvent(
            event_type=EventType.AWAIT_SOURCE_RECEIVED,
            data={
                "waiting_node_id": waiting_node_id,
                "completed_source_id": completed_source_id,
                "received_count": received_count,
                "total_count": total_count,
                "pending_sources": pending_sources,
                "progress": f"{received_count}/{total_count}",
            },
            node_id=waiting_node_id,
        )

    @staticmethod
    def await_all_ready(
        node_id: str,
        source_count: int,
        sources: list[str],
    ) -> ExecutionEvent:
        return ExecutionEvent(
            event_type=EventType.AWAIT_ALL_READY,
            data={"node_id": node_id, "source_count": source_count, "sources": sources},
            node_id=node_id,
        )
