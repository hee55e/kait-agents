from __future__ import annotations

from typing import Any

from kait_os_main.core.orchestration.dependencies import OrchestrationDependencies
from kait_os_main.services.execution_logs.request_scoped_service import ExecutionLogFactory
from kait_os_main.services.execution.orchestration_uow import SQLAlchemyOrchestrationUnitOfWork
from kait_os_main.services.processor_runner.main import ProcessorRunnerService


class _ExecutionLogFactoryAdapter:
    def __init__(self) -> None:
        self._factory = ExecutionLogFactory()

    def create_for_request(self, session_id: str, user_id: str | None = None) -> Any:
        return self._factory.create_for_request(session_id, user_id)


class _ProcessorRunnerFactoryAdapter:
    def create(
        self,
        db: Any,
        user: Any,
        execution_log_service: Any | None = None,
        unit_of_work: Any | None = None,
    ) -> ProcessorRunnerService:
        return ProcessorRunnerService(
            db,
            user,
            execution_log_service,
            unit_of_work=unit_of_work,
        )


_DEPENDENCIES = OrchestrationDependencies(
    execution_log_factory=_ExecutionLogFactoryAdapter(),
    processor_runner_factory=_ProcessorRunnerFactoryAdapter(),
    unit_of_work=SQLAlchemyOrchestrationUnitOfWork(),
)


def get_orchestration_dependencies() -> OrchestrationDependencies:
    return _DEPENDENCIES
