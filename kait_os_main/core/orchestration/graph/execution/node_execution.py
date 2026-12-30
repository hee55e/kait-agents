import asyncio
import copy
import logging
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass, field
from typing import Any

from kait_os_main.core.common.enums import ExecutionStatus
from kait_os_main.core.common.interrupts import InterruptInfo

from ..events import event as evt
from ..execution_context import ExecutionContext
from ..internal_events import InternalEventType, consume_internal_event
from .errors import NodeErrorInfo, build_node_error_event
from .node_router import NodeRouter

logger = logging.getLogger(__name__)

EventTransform = Callable[[Any], Any | None]


@dataclass(frozen=True)
class NodeExecutionRequest:
    """Normalized inputs required to execute a node."""

    node_id: str
    node_data: dict[str, Any]
    ctx: ExecutionContext
    step: int


@dataclass
class NodeExecutionState:
    """Execution flags surfaced by node runners."""

    interrupt_requested: bool = False
    deferred_failed_attempt_events: list[dict[str, Any]] = field(default_factory=list)

    active_attempt: int = 0
    visible_error_emitted_attempt: int | None = None
    externally_emitted_event_count: int = 0

    def begin_attempt(self) -> None:
        """Start a causal node attempt and clear prior-attempt publication receipts."""
        self.active_attempt += 1
        self.visible_error_emitted_attempt = None
        self.externally_emitted_event_count = 0

    def record_external_event(self) -> None:
        """Record one event actually delivered beyond the node-attempt boundary."""
        self.externally_emitted_event_count += 1

    def has_external_events_for_active_attempt(self) -> bool:
        return self.externally_emitted_event_count > 0

    def record_visible_error(self) -> None:
        """Record that this exact node attempt already published a visible error."""
        self.visible_error_emitted_attempt = self.active_attempt

    def has_visible_error_for_active_attempt(self) -> bool:
        return self.visible_error_emitted_attempt == self.active_attempt


@dataclass
class NodeExecutionOptions:
    """Optional behaviors applied while streaming node events."""

    state: NodeExecutionState
    event_transform: EventTransform | None = None


@dataclass(frozen=True)
class NodeExecutionRetrySnapshot:
    """Minimal execution-context snapshot used to decide if a retry is still safe."""

    current_input: Any
    current_metadata: dict[str, Any] | None
    executed_processors_len: int
    executed_processors_tail: dict[str, Any] | None
    accumulated_logs_len: int
    accumulated_logs_tail: dict[str, Any] | None
    output_segments_len: int
    output_segments_tail: Any
    selected_route_command: dict[str, Any] | None


def _snapshot_list_tail(values: Any) -> Any:
    if not isinstance(values, list) or not values:
        return None
    return copy.deepcopy(values[-1])


def capture_retry_snapshot(ctx: ExecutionContext) -> NodeExecutionRetrySnapshot:
    """Capture node-local context state that must remain stable across safe retries."""
    executed_processors = getattr(ctx, "executed_processors", []) or []
    accumulated_logs = getattr(ctx, "accumulated_logs", []) or []
    output_segments = getattr(ctx, "output_segments", []) or []
    return NodeExecutionRetrySnapshot(
        current_input=copy.deepcopy(getattr(ctx, "current_input", None)),
        current_metadata=copy.deepcopy(getattr(ctx, "current_metadata", None)),
        executed_processors_len=len(executed_processors),
        executed_processors_tail=_snapshot_list_tail(executed_processors),
        accumulated_logs_len=len(accumulated_logs),
        accumulated_logs_tail=_snapshot_list_tail(accumulated_logs),
        output_segments_len=len(output_segments),
        output_segments_tail=_snapshot_list_tail(output_segments),
        selected_route_command=copy.deepcopy(getattr(ctx, "_selected_route_command", None)),
    )


def describe_retry_unsafe_mutations(
    snapshot: NodeExecutionRetrySnapshot,
    ctx: ExecutionContext,
) -> list[str]:
    """Return context fields that changed during a failed attempt."""
    changed_fields: list[str] = []
    executed_processors = getattr(ctx, "executed_processors", []) or []
    accumulated_logs = getattr(ctx, "accumulated_logs", []) or []
    output_segments = getattr(ctx, "output_segments", []) or []

    if getattr(ctx, "current_input", None) != snapshot.current_input:
        changed_fields.append("current_input")
    if getattr(ctx, "current_metadata", None) != snapshot.current_metadata:
        changed_fields.append("current_metadata")
    if len(executed_processors) != snapshot.executed_processors_len:
        changed_fields.append("executed_processors")
    elif _snapshot_list_tail(executed_processors) != snapshot.executed_processors_tail:
        changed_fields.append("executed_processors")
    if len(accumulated_logs) != snapshot.accumulated_logs_len:
        changed_fields.append("accumulated_logs")
    elif _snapshot_list_tail(accumulated_logs) != snapshot.accumulated_logs_tail:
        changed_fields.append("accumulated_logs")
    if len(output_segments) != snapshot.output_segments_len:
        changed_fields.append("output_segments")
    elif _snapshot_list_tail(output_segments) != snapshot.output_segments_tail:
        changed_fields.append("output_segments")
    if getattr(ctx, "_selected_route_command", None) != snapshot.selected_route_command:
        changed_fields.append("selected_route")

    return changed_fields


_VISIBLE_NODE_ERROR_EVENT_TYPES = {
    "error",
    "node_error",
    "processor_error",
}


def _event_type_value(event: Any) -> str:
    event_type = getattr(event, "event_type", None)
    if event_type is None and isinstance(event, dict):
        event_type = event.get("event")
    return str(getattr(event_type, "value", event_type) or "")


def _record_visible_error_event(*, options: NodeExecutionOptions, event: Any) -> None:
    if _event_type_value(event) in _VISIBLE_NODE_ERROR_EVENT_TYPES:
        options.state.record_visible_error()


def _collect_deferred_failed_attempt_event(
    *,
    options: NodeExecutionOptions,
    event: Any,
) -> bool:
    if not isinstance(event, dict):
        return False
    if str(event.get("type") or "") != InternalEventType.FAILED_ATTEMPT_STATE.value:
        return False
    options.state.deferred_failed_attempt_events.append(copy.deepcopy(event))
    return True


def _flush_deferred_failed_attempt_events(
    *,
    snapshot: NodeExecutionRetrySnapshot,
    ctx: ExecutionContext,
    options: NodeExecutionOptions,
) -> list[Any]:
    deferred_events = options.state.deferred_failed_attempt_events
    if not deferred_events:
        return []

    flushed_visible_events: list[Any] = []
    baseline_len = snapshot.executed_processors_len
    if len(getattr(ctx, "executed_processors", []) or []) > baseline_len:
        del ctx.executed_processors[baseline_len:]

    for event in deferred_events:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        output = payload.get("output")
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else None
        executed_processor = payload.get("executed_processor") if isinstance(payload.get("executed_processor"), dict) else None
        visible_events = payload.get("visible_events") if isinstance(payload.get("visible_events"), list) else []

        if output is not None or metadata is not None:
            ctx.update_current_input(output if output is not None else ctx.current_input, metadata=metadata)

        if executed_processor is not None:
            copied_processor = copy.deepcopy(executed_processor)
            if ctx.executed_processors and ctx.executed_processors[-1].get("step") == copied_processor.get("step"):
                ctx.executed_processors[-1] = copied_processor
            else:
                ctx.executed_processors.append(copied_processor)

        for visible_event in visible_events:
            _record_visible_error_event(options=options, event=visible_event)
            flushed_visible_events.append(copy.deepcopy(visible_event))

    deferred_events.clear()
    return flushed_visible_events


async def stream_node_events(
    *,
    node_router: NodeRouter,
    request: NodeExecutionRequest,
    options: NodeExecutionOptions,
    **kwargs: Any,
) -> AsyncGenerator[Any, None]:
    """Stream node events while applying internal control events."""
    async for event in node_router.execute_node(
        node_id=request.node_id,
        node_data=request.node_data,
        ctx=request.ctx,
        step=request.step,
        **kwargs,
    ):
        if _collect_deferred_failed_attempt_event(options=options, event=event):
            continue

        interrupt_info: InterruptInfo | None
        skip_event, interrupt_info = consume_internal_event(request.ctx, event)
        if skip_event:
            if interrupt_info:
                options.state.interrupt_requested = True
            continue

        if options.event_transform:
            event = options.event_transform(event)
            if event is None:
                continue

        _record_visible_error_event(options=options, event=event)
        options.state.record_external_event()
        yield event


async def stream_node_with_recovery(
    *,
    node_router: NodeRouter,
    request: NodeExecutionRequest,
    options: NodeExecutionOptions,
    emit_visual_event: Callable[[Any], Any | None],
    checkpoint_fn: Callable[..., Any],
    record_completion_fn: Callable[..., Any],
    handle_node_error_fn: Callable[..., Any],
    recovery_engine: Any = None,
    # Additional node execution parameters
    processor: Any = None,
    selective_edge_info: Any = None,
    selective_options: Any = None,
    # Context
    db: Any = None,

    unit_of_work: Any = None,
    user: Any = None,
    context_builder: Any = None,
    processor_runner: Any = None,
    execution_log_service: Any = None,
) -> AsyncGenerator[Any, None]:
    """
    Unified node execution stream with built-in recovery and checkpointing.
    Used by both main GraphExecutor and Parallel BranchRunner.
    """
    from ..recovery.engine import RecoveryAction, get_default_engine

    engine = recovery_engine or get_default_engine()
    current_node_id = request.node_id
    node_data = request.node_data
    ctx = request.ctx
    step = request.step

    # Visual Update: Running
    visual_running = emit_visual_event(
        evt.graph_node_update(node_id=current_node_id, status=ExecutionStatus.RUNNING.value, step=step)
    )
    if visual_running:
        yield visual_running

    while True:  # Retry loop

        options.state.begin_attempt()
        options.state.deferred_failed_attempt_events.clear()
        retry_snapshot = capture_retry_snapshot(ctx)
        try:
            # 2. Stream events
            async for event in stream_node_events(
                node_router=node_router,
                request=request,
                options=options,
                user=user,
                db=db,

                unit_of_work=unit_of_work,
                context_builder=context_builder,
                processor_runner=processor_runner,
                execution_log_service=execution_log_service,
                processor=processor,
                selective_edge_info=selective_edge_info,
                selective_options=selective_options,
            ):
                yield event

            # 3. Checkpoint & Completion
            await checkpoint_fn(ctx, db, node_data=node_data)

            visual_completed = emit_visual_event(
                evt.graph_node_update(node_id=current_node_id, status=ExecutionStatus.COMPLETED.value, step=step)
            )
            if visual_completed:
                yield visual_completed

            # 4. Record Completion (Await triggers etc)
            newly_ready, await_events = await record_completion_fn(ctx, current_node_id, ctx.current_input)
            # Signal caller about newly ready nodes if needed (via Internal Event if desired, but caller handles state)
            # For now, yield events directly
            for await_event in await_events:
                yield await_event

            if newly_ready:
                # Signal caller about new nodes
                yield {"_internal_newly_ready": newly_ready}

            # Success - Exit Retry Loop
            break

        except asyncio.CancelledError:
            visual_failed = emit_visual_event(
                evt.graph_node_update(node_id=current_node_id, status=ExecutionStatus.FAILED.value, step=step)
            )
            if visual_failed:
                yield visual_failed
            logger.info(f"[NodeExecution] Node '{current_node_id}' execution cancelled")
            raise

        except Exception as e:
            # 5. Recovery & Error Handling
            logger.warning(f"[NodeExecution] Node '{current_node_id}' failed: {e}. Attempting recovery...")

            # 5.1 Ask Recovery Engine
            try:
                recovery_result = await engine.try_recover(
                    error=e, node_id=current_node_id, node_data=node_data, execution_context=ctx
                )

                if recovery_result.success:
                    logger.info(
                        "[NodeExecution] retry proposed: node='%s' action=%s",
                        current_node_id,
                        recovery_result.action.name,
                    )

                    if recovery_result.action in (
                        RecoveryAction.RETRY,
                        RecoveryAction.TRANSFORM,
                        RecoveryAction.WAIT,
                    ):
                        mutated_fields = describe_retry_unsafe_mutations(retry_snapshot, ctx)
                        external_events_emitted = (
                            options.state.has_external_events_for_active_attempt()
                        )
                        if mutated_fields or external_events_emitted:
                            for deferred_event in _flush_deferred_failed_attempt_events(
                                snapshot=retry_snapshot,
                                ctx=ctx,
                                options=options,
                            ):
                                yield deferred_event
                            mutated_fields = describe_retry_unsafe_mutations(retry_snapshot, ctx)
                            veto_reasons = list(mutated_fields)
                            if external_events_emitted:
                                veto_reasons.append(
                                    "external_events_emitted="
                                    f"{options.state.externally_emitted_event_count}"
                                )
                            logger.warning(
                                "[NodeExecution] retry vetoed: node='%s' reasons=%s",
                                current_node_id,
                                ", ".join(veto_reasons),
                            )
                        elif recovery_result.action == RecoveryAction.TRANSFORM and getattr(
                            recovery_result, "modified_input", None
                        ) is None:
                            logger.warning(
                                "[NodeExecution] recovery action 'transform' returned no modified_input for node '%s'; not retrying",
                                current_node_id,
                            )
                            yield evt.warning(
                                f"Recovery action 'transform' for node '{current_node_id}' produced no modified input; not retrying"
                            )
                        else:
                            if recovery_result.action == RecoveryAction.TRANSFORM:
                                ctx.update_current_input(recovery_result.modified_input)
                                logger.info(
                                    "[NodeExecution] recovery transform applied: node='%s'",
                                    current_node_id,
                                )
                            logger.info(
                                "[NodeExecution] retry executed: node='%s' attempt=%s action=%s",
                                current_node_id,
                                recovery_result.attempts,
                                recovery_result.action.name,
                            )
                            options.state.deferred_failed_attempt_events.clear()
                            yield evt.info(
                                f"♻️ Retrying node '{current_node_id}' (Attempt {recovery_result.attempts})..."
                            )
                            continue

                    elif recovery_result.action in (RecoveryAction.FALLBACK, RecoveryAction.SKIP):
                        logger.error(
                            "[NodeExecution] Rejecting recovery action '%s' for node '%s': "
                            "errored nodes must not be marked completed via fallback/skip",
                            recovery_result.action.name,
                            current_node_id,
                        )
                        yield evt.warning(
                            f"Recovery action '{recovery_result.action.name.lower()}' rejected for node "
                            f"'{current_node_id}': {recovery_result.message}"
                        )

                    elif recovery_result.action == RecoveryAction.FAIL:
                        pass

                    else:
                        logger.warning(
                            "[NodeExecution] recovery action '%s' for node '%s' is not handled by this executor; failing the node",
                            recovery_result.action.name,
                            current_node_id,
                        )
                        yield evt.warning(
                            f"Recovery action '{recovery_result.action.name.lower()}' is not supported for node "
                            f"'{current_node_id}': {recovery_result.message}"
                        )

            except Exception as recovery_error:
                logger.error(f"[NodeExecution] Recovery engine failed: {recovery_error}")

            for deferred_event in _flush_deferred_failed_attempt_events(
                snapshot=retry_snapshot,
                ctx=ctx,
                options=options,
            ):
                yield deferred_event

            # 5.2 Standard Error Handling (Visual Update & Error Edge)
            visual_error = emit_visual_event(
                evt.graph_node_update(node_id=current_node_id, status=ExecutionStatus.FAILED.value, step=step)
            )
            if visual_error:
                yield visual_error

            # ErrorEdge evaluation
            error_info = NodeErrorInfo.from_exception(current_node_id, step, e)
            error_handler_nodes = await handle_node_error_fn(error_info, ctx)

            # If no error handler, propagate error
            if not error_handler_nodes:
                if not options.state.has_visible_error_for_active_attempt():
                    node_type = node_data.get("type", "unknown")
                    yield evt.error(f"Node '{current_node_id}' (type={node_type}) failed: {e}")
                raise e

            # Error handled by edge
            newly_ready, await_events = await record_completion_fn(ctx, current_node_id, {"error": str(e)})
            for await_event in await_events:
                yield await_event
            if newly_ready:
                yield {"_internal_newly_ready": newly_ready}

            def _get_proc_name(p: Any) -> str | None:
                if not p:
                    return None
                return p.get("name") if isinstance(p, dict) else getattr(p, "name", None)

            yield build_node_error_event(
                error_info,
                processor_name=_get_proc_name(processor),
                handled_by=error_handler_nodes[0],
            )

            # Signal caller to redirect
            yield {"_internal_redirect": error_handler_nodes[0]}
            return

    # Check for interrupt requested in node state
    if options.state.interrupt_requested:
        yield {"_internal_interrupt": True}
