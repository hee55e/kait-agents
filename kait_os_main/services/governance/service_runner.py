from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import BackgroundTasks

from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.governance.synthetic_turn import consume_synthetic_turn_with_service


def default_governance_session_factory() -> Any:
    from kait_os_main.db_models.database import AsyncSessionLocal

    return AsyncSessionLocal()


def default_conversation_service_factory(*, db: Any, user: Any, unit_of_work: Any | None = None) -> Any:
    from kait_os_main.services.conversation.conversation_service import ConversationService

    return ConversationService(db=db, user=user, unit_of_work=unit_of_work)


async def run_synthetic_turn_with_service_factory(
    *,
    session_factory: Callable[[], Any] = default_governance_session_factory,
    service_factory: Callable[..., Any] = default_conversation_service_factory,
    user: Any,
    request: ConversationTurnRequest,
    background_tasks_factory: Callable[[], BackgroundTasks] = BackgroundTasks,
    interrupt_mode: str = "save",
    execution_id: str | None = None,
) -> list[Any]:
    """Run a synthetic supervisor turn through injected DB/session/service factories.

    This is the actual service-runner seam before runtime hook attachment. It
    intentionally avoids importing AsyncSessionLocal or ConversationService so
    tests and future runtime wiring can own those dependencies explicitly.
    """

    if (
        session_factory is default_governance_session_factory
        and service_factory is default_conversation_service_factory
    ):
        from kait_os_main.core.orchestration.dependencies import get_orchestration_dependencies

        unit_of_work = get_orchestration_dependencies().unit_of_work
        service = service_factory(db=None, user=user, unit_of_work=unit_of_work)
        return await consume_synthetic_turn_with_service(
            conversation_service=service,
            request=request,
            background_tasks_factory=background_tasks_factory,
            interrupt_mode=interrupt_mode,
            execution_id=execution_id,
        )

    # Explicitly injected factories retain the legacy test/extension seam.
    async with session_factory() as db:
        service = service_factory(db=db, user=user)
        return await consume_synthetic_turn_with_service(
            conversation_service=service,
            request=request,
            background_tasks_factory=background_tasks_factory,
            interrupt_mode=interrupt_mode,
            execution_id=execution_id,
        )
