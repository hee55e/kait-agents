from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

from fastapi import HTTPException

from kait_os_main.core.common.events import (
    build_tool_lifecycle_state,
    normalize_stream_event_contract,
    to_sse_transport_event,
)
from kait_os_main.core.common.events import event as evt
from kait_os_main.schemas.conversation import ResumeFromCheckpointRequest
from kait_os_main.services.execution.graph_hitl_transition_barrier import (
    GraphHitlResumeAdmissionError,
    GraphHitlResumeLifecycle,
    admit_graph_hitl_checkpoint_resume,
    heartbeat_graph_hitl_resume_actor,
)
from kait_os_main.services.execution.orchestrator_manager import OrchestratorManager
from kait_os_main.services.execution.process_identity import (
    bind_execution_process_identity,
    reset_execution_process_identity,
)
from kait_os_main.services.execution.session_runnable_slot import (
    bind_session_runnable_slot_receipt,
    reset_session_runnable_slot_receipt,
)


class GraphHitlResumeEventStream:
    """Own one admitted Graph HITL resume stream and its terminal settlement."""

    def __init__(
        self,
        *,
        checkpoint_data: dict[str, Any],
        checkpoint_ai_instance_id: object,
        resume_request: ResumeFromCheckpointRequest,
        current_user: Any,
        unit_of_work: Any,
        logger: Any,
        orchestrator_manager: Any = OrchestratorManager,
        heartbeat_actor: Any = heartbeat_graph_hitl_resume_actor,
    ) -> None:
        self.checkpoint_data = checkpoint_data
        self.checkpoint_ai_instance_id = checkpoint_ai_instance_id
        self.resume_request = resume_request
        self.current_user = current_user
        self.unit_of_work = unit_of_work
        self.logger = logger
        self.orchestrator_manager = orchestrator_manager
        self.heartbeat_actor = heartbeat_actor
        self.admission: Any = None
        self.lifecycle: GraphHitlResumeLifecycle | None = None
        self.heartbeat_task: asyncio.Task[Any] | None = None
        self.resume_iterator: AsyncIterator[Any] | None = None
        self.pending_next: asyncio.Task[Any] | None = None
        self.stream_exhausted = False
        self.identity_token: Any = None
        self.slot_token: Any = None

    async def _admit(self) -> None:
        try:
            self.admission = await admit_graph_hitl_checkpoint_resume(
                checkpoint_data=self.checkpoint_data,
                checkpoint_id=self.resume_request.checkpoint_id,
                authenticated_user_id=self.current_user.user_id,
                requested_execution_id=self.resume_request.execution_id,
                user_response=self.resume_request.user_response,
                approved=self.resume_request.approved,
                unit_of_work=self.unit_of_work,
            )
        except GraphHitlResumeAdmissionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        self.lifecycle = GraphHitlResumeLifecycle(
            authority=self.admission,
            checkpoint_id=self.resume_request.checkpoint_id,
            unit_of_work=self.unit_of_work,
        )
        self.identity_token = bind_execution_process_identity(self.admission.process_identity)
        self.slot_token = bind_session_runnable_slot_receipt(
            self.admission.session_runnable_slot_receipt
        )
        self.heartbeat_task = asyncio.create_task(
            self.heartbeat_actor(
                authority=self.admission,
                unit_of_work=self.unit_of_work,
            ),
            name=f"graph-hitl-resume-heartbeat:{self.admission.execution_id}",
        )

    async def _open_resume_iterator(self) -> None:
        if self.admission.ai_instance_id != str(self.checkpoint_ai_instance_id):
            raise RuntimeError("Graph resume admission AI owner mismatch")
        orchestrator = await self.orchestrator_manager.get_orchestrator(
            ai_instance_id=UUID(self.admission.ai_instance_id),
            user=self.current_user,
        )
        self.resume_iterator = orchestrator.resume_from_checkpoint(
            db=None,
            unit_of_work=self.unit_of_work,
            checkpoint_id=self.resume_request.checkpoint_id,
            user_response=self.resume_request.user_response,
            approved=self.resume_request.approved,
            resume_authority=self.admission,
            resume_lifecycle=self.lifecycle,
        ).__aiter__()

    async def _stop_heartbeat(self) -> None:
        heartbeat_task = self.heartbeat_task
        if heartbeat_task is None:
            return
        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass
        except Exception:
            assert self.lifecycle is not None
            if not self.lifecycle.settled:
                raise
            self.logger.warning(
                "Ignoring Graph resume heartbeat failure after terminal settlement for execution %s",
                self.admission.execution_id,
                exc_info=True,
            )
        self.heartbeat_task = None

    async def _settle_router_fallback(self, event: Any) -> BaseException | None:
        assert self.lifecycle is not None
        if not self.lifecycle.needs_terminal_settlement:
            return self.lifecycle.settlement_error
        try:
            await self.lifecycle.settle(event)
        except BaseException as settlement_exc:
            self.logger.exception(
                "Graph resume fallback settlement failed for execution %s",
                self.admission.execution_id,
            )
            return settlement_exc
        return None

    async def _next_resume_event(self) -> Any:
        assert self.resume_iterator is not None
        return await anext(self.resume_iterator)

    async def _raise_if_heartbeat_failed(self, done: set[asyncio.Task[Any]]) -> None:
        heartbeat_task = self.heartbeat_task
        assert self.lifecycle is not None
        if heartbeat_task is None or heartbeat_task not in done or self.lifecycle.settled:
            return
        heartbeat_error = heartbeat_task.exception()
        if heartbeat_error is None:
            heartbeat_error = RuntimeError(
                "Graph resume heartbeat stopped before terminal settlement"
            )
        self.lifecycle.request_terminal(
            evt.error(
                str(heartbeat_error) or type(heartbeat_error).__name__,
                details={
                    "reason": "graph_hitl_resume_heartbeat_failed",
                    "error_info": {
                        "reason": "graph_hitl_resume_heartbeat_failed",
                        "message": str(heartbeat_error) or type(heartbeat_error).__name__,
                    },
                },
            )
        )
        assert self.pending_next is not None
        self.pending_next.cancel()
        try:
            await self.pending_next
        except (asyncio.CancelledError, StopAsyncIteration):
            pass
        self.pending_next = None
        raise heartbeat_error

    async def _consume_resume_events(self) -> AsyncIterator[object]:
        assert self.lifecycle is not None
        tool_lifecycle_state = build_tool_lifecycle_state()
        while True:
            self.pending_next = asyncio.create_task(
                self._next_resume_event(),
                name=f"graph-hitl-resume-next:{self.admission.execution_id}",
            )
            wait_set = {self.pending_next}
            if self.heartbeat_task is not None:
                wait_set.add(self.heartbeat_task)
            done, _ = await asyncio.wait(wait_set, return_when=asyncio.FIRST_COMPLETED)
            await self._raise_if_heartbeat_failed(done)
            try:
                event = self.pending_next.result()
            except StopAsyncIteration:
                self.pending_next = None
                self.stream_exhausted = True
                break
            self.pending_next = None
            if self.lifecycle.settled:
                await self._stop_heartbeat()
            for normalized_event in normalize_stream_event_contract(
                event,
                state=tool_lifecycle_state,
            ):
                yield to_sse_transport_event(normalized_event)

        if self.lifecycle.needs_terminal_settlement:
            async for missing_event in self._settle_missing_terminal():
                yield missing_event

    async def _settle_missing_terminal(self) -> AsyncIterator[object]:
        message = "Graph HITL resume stream ended without terminal settlement"
        settlement_error = await self._settle_router_fallback(
            evt.error(
                message,
                details={
                    "reason": "graph_hitl_resume_terminal_missing",
                    "error_info": {
                        "reason": "graph_hitl_resume_terminal_missing",
                        "checkpoint_id": self.resume_request.checkpoint_id,
                    },
                },
            )
        )
        await self._stop_heartbeat()
        yield to_sse_transport_event(
            evt.error(
                str(settlement_error) if settlement_error is not None else message,
                details={"reason": "graph_hitl_resume_terminal_missing"},
            )
        )

    async def _settle_cancelled(self, exc: BaseException) -> None:
        reason = (
            "graph_hitl_resume_consumer_closed"
            if isinstance(exc, GeneratorExit)
            else "graph_hitl_resume_cancelled"
        )
        await self._settle_router_fallback(
            evt.pipeline_interrupted(
                final_response="",
                terminal_processors=[],
                pipeline_state={},
                reason=reason,
                error_info={
                    "reason": reason,
                    "message": str(exc) or type(exc).__name__,
                },
            )
        )

    async def _build_exception_event(self, exc: BaseException) -> object:
        reason = (
            "graph_hitl_resume_heartbeat_failed"
            if self.heartbeat_task is not None and self.heartbeat_task.done()
            else "graph_hitl_resume_router_exception"
        )
        settlement_error = await self._settle_router_fallback(
            evt.error(
                str(exc) or type(exc).__name__,
                details={
                    "reason": reason,
                    "error_info": {
                        "reason": reason,
                        "message": str(exc) or type(exc).__name__,
                    },
                },
            )
        )
        await self._stop_heartbeat()
        details = {"reason": reason}
        if settlement_error is not None:
            details["settlement_error"] = str(settlement_error)
        return to_sse_transport_event(
            evt.error(str(exc) or type(exc).__name__, details=details)
        )

    async def _close_resume_iterator(self) -> None:
        if self.pending_next is not None:
            self.pending_next.cancel()
            try:
                await self.pending_next
            except (asyncio.CancelledError, StopAsyncIteration):
                pass
        if self.resume_iterator is None or not hasattr(self.resume_iterator, "aclose"):
            return
        try:
            await self.resume_iterator.aclose()
        except BaseException:
            self.logger.exception(
                "Graph resume iterator close failed for execution %s",
                self.admission.execution_id,
            )

    async def _cleanup(self) -> None:
        await self._close_resume_iterator()
        assert self.lifecycle is not None
        if self.lifecycle.needs_terminal_settlement:
            fallback_reason = (
                "graph_hitl_resume_terminal_missing"
                if self.stream_exhausted
                else "graph_hitl_resume_consumer_closed"
            )
            await self._settle_router_fallback(
                evt.pipeline_interrupted(
                    final_response="",
                    terminal_processors=[],
                    pipeline_state={},
                    reason=fallback_reason,
                    error_info={
                        "reason": fallback_reason,
                        "message": "Graph HITL resume ended before terminal settlement",
                    },
                )
            )
        await self._stop_heartbeat()
        reset_session_runnable_slot_receipt(self.slot_token)
        reset_execution_process_identity(self.identity_token)

    async def events(self) -> AsyncIterator[object]:
        await self._admit()
        try:
            await self._open_resume_iterator()
            async for event in self._consume_resume_events():
                yield event
        except (GeneratorExit, asyncio.CancelledError) as exc:
            await self._settle_cancelled(exc)
            raise
        except BaseException as exc:
            yield await self._build_exception_event(exc)
        finally:
            await self._cleanup()
