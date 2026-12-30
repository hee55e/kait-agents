from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Any, AsyncContextManager, Callable, Protocol


class ExecutionLogFactoryPort(Protocol):
    def create_for_request(self, session_id: str, user_id: str | None = None) -> Any: ...


class ProcessorRunnerFactoryPort(Protocol):
    def create(
        self,
        db: Any,
        user: Any,
        execution_log_service: Any | None = None,
        unit_of_work: "OrchestrationUnitOfWorkPort | None" = None,
    ) -> Any: ...


class OrchestrationUnitOfWorkPort(Protocol):
    def open(self, purpose: str) -> AsyncContextManager[Any]: ...


@dataclass
class OrchestrationDependencies:
    execution_log_factory: ExecutionLogFactoryPort
    processor_runner_factory: ProcessorRunnerFactoryPort
    unit_of_work: OrchestrationUnitOfWorkPort | None = None


_provider: Callable[[], OrchestrationDependencies] | None = None


def set_orchestration_dependencies_provider(
    provider: Callable[[], OrchestrationDependencies] | None,
) -> None:
    """Register service-layer provider for orchestration runtime dependencies."""
    global _provider
    _provider = provider


def _try_bootstrap_service_provider() -> None:
    """Try wiring canonical service dependencies."""
    module = importlib.import_module("kait_os_main.services.execution.orchestration_dependencies")

    provider = getattr(module, "get_orchestration_dependencies", None)
    if not callable(provider):
        raise RuntimeError(
            "get_orchestration_dependencies callable not found in services.execution.orchestration_dependencies"
        )

    set_orchestration_dependencies_provider(provider)


def get_orchestration_dependencies() -> OrchestrationDependencies:
    if _provider is None:
        try:
            _try_bootstrap_service_provider()
        except Exception as exc:
            raise RuntimeError(
                "Orchestration dependencies bootstrap failed. "
                "Resolve the underlying service provider error first."
            ) from exc
    if _provider is None:
        raise RuntimeError(
            "Orchestration dependencies provider is not registered. "
            "Ensure services.execution.orchestration_dependencies.get_orchestration_dependencies is importable."
        )
    return _provider()
