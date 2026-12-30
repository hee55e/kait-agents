from __future__ import annotations

import asyncio
import contextvars
from typing import Any
from uuid import UUID

from sqlalchemy import select

from kait_os_main.core.common.events import EventType, normalize_event_envelope
from kait_os_main.schemas.conversation import ConversationTurnRequest

from .direct_personal_ingress_support import (
    DIRECT_EXECUTION_TERMINALS,
    DIRECT_PERSONAL_PROCESS_IDENTITY,
    DIRECT_PIPELINE_TERMINALS,
    DIRECT_PRETERMINAL_ERRORS,
    DirectPersonalIngressAuthorityError,
    clear_direct_personal_ephemeral_payload,
    resolve_direct_personal_pipeline_terminal_kind,
    stream_event_from_envelope,
)


class DirectPersonalIngressRuntimeMixin:
    async def _verify_direct_personal_terminal_state(
        self,
        *,
        execution_id: UUID,
        request: ConversationTurnRequest,
        terminal_event_type: str,
    ) -> None:
        async def _verify() -> None:
            from kait_os_main.crud.execution import crud_execution_state
            from kait_os_main.db_models.execution_state import ExecutionStatus
            from kait_os_main.db_models.session_runnable_slot import SessionRunnableSlot

            state = await crud_execution_state.get_execution_state(self.db, execution_id)
            if state is None:
                raise RuntimeError("direct personal execution state disappeared before terminal delivery")
            terminal_statuses = {
                ExecutionStatus.COMPLETED,
                ExecutionStatus.FAILED,
                ExecutionStatus.TIMEOUT,
                ExecutionStatus.INTERRUPTED,
            }
            if state.status not in terminal_statuses:
                raise RuntimeError(
                    f"direct personal execution is not durable-terminal: status={state.status}"
                )
            expected_scope = (
                UUID(str(self._user_uuid)),
                UUID(str(request.session_id)),
                UUID(str(request.ai_instance_id)),
                execution_id,
            )
            observed_scope = (
                UUID(str(state.user_id)),
                UUID(str(state.session_id)),
                UUID(str(state.ai_instance_id)),
                UUID(str(state.execution_id)),
            )
            if observed_scope != expected_scope:
                raise RuntimeError("direct personal terminal execution scope changed")
            if any(
                value is not None
                for value in (
                    state.lease_owner,
                    state.process_generation,
                    state.lease_expires_at,
                )
            ):
                raise RuntimeError("direct personal terminal execution retained a lease")
            if terminal_event_type in {
                EventType.PIPELINE_END.value,
                EventType.PIPELINE_COMPLETE.value,
                "pipeline_complete",
            } and state.status != ExecutionStatus.COMPLETED:
                raise RuntimeError(
                    "direct personal success event does not match the durable execution status"
                )
            if (
                terminal_event_type == EventType.PIPELINE_INTERRUPTED.value
                and state.status == ExecutionStatus.COMPLETED
            ):
                raise RuntimeError(
                    "direct personal interruption event conflicts with completed durable state"
                )
            slot_result = await self.db.execute(
                select(SessionRunnableSlot).where(
                    SessionRunnableSlot.user_id == UUID(str(self._user_uuid)),
                    SessionRunnableSlot.session_id == UUID(str(request.session_id)),
                    SessionRunnableSlot.ai_instance_id == UUID(str(request.ai_instance_id)),
                )
            )
            slot = slot_result.scalar_one_or_none()
            if (
                slot is not None
                and slot.owner_execution_id is not None
                and UUID(str(slot.owner_execution_id)) == execution_id
            ):
                raise RuntimeError("direct personal terminal delivery found an owned runnable slot")

        await self._run_in_phase_db_scope(
            "conversation.direct_personal.terminal_verify",
            _verify,
        )

    async def _cancel_direct_personal_runner(
        self,
        *,
        execution_id: UUID,
        task: asyncio.Task[Any],
        event_queue: asyncio.Queue[Any],
        reason: str,
        message: str,
    ) -> None:
        if not task.done():
            task.cancel()
        while not task.done():
            next_event_task = asyncio.create_task(
                event_queue.get(),
                name=f"kait_direct_personal_cancel_drain_{execution_id}",
            )
            try:
                done, _pending = await asyncio.wait(
                    {next_event_task, task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if next_event_task in done:
                    # The client has closed, so these events are intentionally
                    # discarded. Draining is still required: run_execution may
                    # publish its durable pipeline_interrupted terminal while
                    # settling the slot, and a full queue must not deadlock it.
                    _ = next_event_task.result()
            finally:
                if not next_event_task.done():
                    next_event_task.cancel()
                    try:
                        await next_event_task
                    except asyncio.CancelledError:
                        pass
        try:
            try:
                await task
            except asyncio.CancelledError:
                pass
        finally:
            await self._settle_direct_personal_pending_execution(
                execution_id=execution_id,
                reason=reason,
                message=message,
            )

    async def _start_direct_personal_runner(
        self,
        *,
        execution_id: UUID,
    ) -> tuple[asyncio.Task[dict[str, Any]], asyncio.Queue[Any]]:
        from kait_os_main.services.execution.execution_runner import run_execution

        event_queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=256)

        async def _publish_event(
            published_execution_id: str,
            envelope: dict[str, Any],
        ) -> None:
            if str(published_execution_id) != str(execution_id):
                raise DirectPersonalIngressAuthorityError(
                    "direct personal runner published an event for another execution"
                )
            await event_queue.put(envelope)

        async def _drive_runner() -> dict[str, Any]:
            return await run_execution(
                str(execution_id),
                publish_event=_publish_event,
                process_identity=DIRECT_PERSONAL_PROCESS_IDENTITY,
            )

        runner_task = asyncio.create_task(
            _drive_runner(),
            name=f"kait_direct_personal_runner_{execution_id}",
            context=contextvars.Context(),
        )
        return runner_task, event_queue

    async def _next_direct_personal_envelope(
        self,
        *,
        execution_id: UUID,
        runner_task: asyncio.Task[Any],
        event_queue: asyncio.Queue[Any],
    ) -> tuple[bool, Any]:
        if runner_task.done():
            try:
                return True, event_queue.get_nowait()
            except asyncio.QueueEmpty:
                return False, None

        next_event_task = asyncio.create_task(
            event_queue.get(),
            name=f"kait_direct_personal_event_{execution_id}",
        )
        try:
            done, _pending = await asyncio.wait(
                {next_event_task, runner_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if next_event_task not in done:
                return True, None
            return True, next_event_task.result()
        finally:
            if not next_event_task.done():
                next_event_task.cancel()
                try:
                    await next_event_task
                except asyncio.CancelledError:
                    pass

    @staticmethod
    def _classify_direct_personal_envelope(
        envelope: Any,
        held_terminal: dict[str, Any] | None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        if not isinstance(envelope, dict):
            return held_terminal, None
        normalized = normalize_event_envelope(envelope)
        if not isinstance(normalized, dict):
            return held_terminal, None
        event_type = str(normalized.get("event") or "").strip()
        event_data = normalized.get("data")
        if resolve_direct_personal_pipeline_terminal_kind(event_type, event_data) is not None:
            if held_terminal is None:
                return normalized, None
            if held_terminal != normalized:
                raise RuntimeError(
                    "direct personal execution produced competing pipeline terminal events"
                )
            return held_terminal, None
        # The orchestrator broadcasts a bare idle status after the real terminal.
        # Forwarding it would reach the client before the held terminal and end
        # the turn with no assistant response.
        from kait_os_main.services.events.event_types import is_pipeline_idle_status_heartbeat

        if is_pipeline_idle_status_heartbeat(event_type, event_data):
            return held_terminal, None
        if event_type in DIRECT_PRETERMINAL_ERRORS or event_type in DIRECT_EXECUTION_TERMINALS:
            return held_terminal, None
        return held_terminal, stream_event_from_envelope(normalized)

    async def _resolve_direct_personal_terminal(
        self,
        *,
        execution_id: UUID,
        request: ConversationTurnRequest,
        interrupt_mode: str,
        runner_task: asyncio.Task[Any],
        held_terminal: dict[str, Any] | None,
    ) -> str:
        from kait_os_main.db_models.execution_state import ExecutionStatus
        from kait_os_main.services.execution.pipeline_interrupted_contract import (
            build_pipeline_interrupted_payload,
        )

        runner_result = await runner_task
        if not isinstance(runner_result, dict):
            raise RuntimeError("direct personal execution runner returned an invalid result")
        if held_terminal is None:
            error_message = str(
                runner_result.get("error")
                or runner_result.get("reason")
                or "direct personal execution ended without a pipeline terminal event"
            )
            await self._settle_direct_personal_pending_execution(
                execution_id=execution_id,
                reason="direct_personal_runner_admission_failed",
                message=error_message,
            )
            held_terminal = {
                "event": EventType.PIPELINE_INTERRUPTED.value,
                "data": build_pipeline_interrupted_payload(
                    status=ExecutionStatus.INTERRUPTED,
                    execution_id=str(execution_id),
                    error_info={
                        "reason": "direct_personal_runner_admission_failed",
                        "reason_category": "conflict",
                        "message": error_message,
                    },
                    metadata={"source": "direct_personal_runner_bridge"},
                    interrupt_mode=interrupt_mode,
                    reason="direct_personal_runner_admission_failed",
                ),
            }

        terminal_type = resolve_direct_personal_pipeline_terminal_kind(
            held_terminal.get("event"),
            held_terminal.get("data"),
        ) or str(held_terminal.get("event") or "")
        await self._verify_direct_personal_terminal_state(
            execution_id=execution_id,
            request=request,
            terminal_event_type=terminal_type,
        )
        rendered_terminal = stream_event_from_envelope(held_terminal)
        if rendered_terminal is None:
            raise RuntimeError("direct personal terminal event could not be serialized")
        return rendered_terminal

    async def _stream_direct_personal_outer_execution(
        self,
        *,
        request: ConversationTurnRequest,
        interrupt_mode: str,
        turn_id: str,
    ):
        execution_id = await self._admit_direct_personal_execution(
            request=request,
            interrupt_mode=interrupt_mode,
            turn_id=turn_id,
        )
        runner_task, event_queue = await self._start_direct_personal_runner(
            execution_id=execution_id
        )
        held_terminal: dict[str, Any] | None = None
        try:
            while True:
                should_continue, envelope = await self._next_direct_personal_envelope(
                    execution_id=execution_id,
                    runner_task=runner_task,
                    event_queue=event_queue,
                )
                if not should_continue:
                    break
                held_terminal, rendered = self._classify_direct_personal_envelope(
                    envelope,
                    held_terminal,
                )
                if rendered is not None:
                    yield rendered
            yield await self._resolve_direct_personal_terminal(
                execution_id=execution_id,
                request=request,
                interrupt_mode=interrupt_mode,
                runner_task=runner_task,
                held_terminal=held_terminal,
            )
        except (asyncio.CancelledError, GeneratorExit):
            await self._cancel_direct_personal_runner(
                execution_id=execution_id,
                task=runner_task,
                event_queue=event_queue,
                reason="direct_personal_client_closed",
                message="Direct personal conversation transport closed before terminal delivery.",
            )
            raise
        except BaseException:
            await self._cancel_direct_personal_runner(
                execution_id=execution_id,
                task=runner_task,
                event_queue=event_queue,
                reason="direct_personal_bridge_failed",
                message="Direct personal conversation bridge failed before terminal delivery.",
            )
            raise
        finally:
            clear_direct_personal_ephemeral_payload(execution_id)


__all__ = ["DirectPersonalIngressRuntimeMixin"]

