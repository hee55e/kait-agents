from __future__ import annotations

from collections.abc import AsyncIterable, Awaitable, Callable
from typing import Any
from uuid import UUID

from fastapi import BackgroundTasks

from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.governance.contracts import build_inject_turn_metadata


def build_supervisor_synthetic_turn_request(
    *,
    session_id: UUID,
    target_ai_id: UUID,
    message: Any,
    policy_id: UUID | str,
    decision_id: UUID | str,
    supervisor_ai_id: UUID | str,
    cycle_index: int,
    reviewed_turn_id: str | None = None,
    reviewed_execution_id: UUID | str | None = None,
    supervisor_name: str | None = None,
) -> ConversationTurnRequest:
    """Build same-session synthetic user-like turn for supervisor injection."""

    metadata = build_inject_turn_metadata(
        policy_id=policy_id,
        decision_id=decision_id,
        supervisor_ai_id=supervisor_ai_id,
        target_ai_id=target_ai_id,
        cycle_index=cycle_index,
        reviewed_turn_id=reviewed_turn_id,
        reviewed_execution_id=reviewed_execution_id,
        supervisor_name=supervisor_name,
    )
    return ConversationTurnRequest(
        ai_instance_id=target_ai_id,
        session_id=session_id,
        user_message=message,
        metadata=metadata,
    )


async def consume_synthetic_turn_stream(
    *,
    stream_turn: Callable[..., AsyncIterable[Any]],
    request: ConversationTurnRequest,
    background_tasks_factory: Callable[[], BackgroundTasks] = BackgroundTasks,
    interrupt_mode: str | None = None,
    execution_id: str | None = None,
) -> list[Any]:
    """Consume an injected synthetic turn stream through an injected callable.

    No runtime service is imported here. This protects Phase 2 from attaching to
    ConversationService before tests define the integration boundary.
    """

    events: list[Any] = []
    background_tasks = background_tasks_factory()
    kwargs: dict[str, Any] = {}
    if interrupt_mode is not None:
        kwargs["interrupt_mode"] = interrupt_mode
    if execution_id is not None:
        kwargs["execution_id"] = execution_id
    async for event in stream_turn(request, background_tasks, **kwargs):
        events.append(event)
    return events


async def consume_synthetic_turn_with_service(
    *,
    conversation_service: Any,
    request: ConversationTurnRequest,
    background_tasks_factory: Callable[[], BackgroundTasks] = BackgroundTasks,
    interrupt_mode: str = "save",
    execution_id: str | None = None,
) -> list[Any]:
    """Consume a synthetic turn via an injected ConversationService-like object."""

    stream_turn = getattr(conversation_service, "stream_turn", None)
    if not callable(stream_turn):
        raise TypeError("conversation_service must expose callable stream_turn")
    return await consume_synthetic_turn_stream(
        stream_turn=stream_turn,
        request=request,
        background_tasks_factory=background_tasks_factory,
        interrupt_mode=interrupt_mode,
        execution_id=execution_id,
    )
