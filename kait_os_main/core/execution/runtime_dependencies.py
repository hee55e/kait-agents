from __future__ import annotations

from typing import Any, Callable, Protocol


class ToolExecutorFactoryPort(Protocol):
    def create(
        self,
        *,
        timeout_seconds: int | None = None,
        db: Any = None,
        user: Any = None,
        session_id: Any = None,
        ai_instance_id: Any = None,
        unit_of_work: Any = None,
        trusted_authorization_document: Any = None,
        trusted_session_authorization_document: Any = None,
    ) -> Any: ...


_tool_executor_provider: Callable[[], ToolExecutorFactoryPort] | None = None


def set_tool_executor_factory_provider(provider: Callable[[], ToolExecutorFactoryPort] | None) -> None:
    """Register service-layer provider for tool executor factory."""
    global _tool_executor_provider
    _tool_executor_provider = provider


def _build_default_tool_executor_factory() -> ToolExecutorFactoryPort:
    class _DefaultToolExecutorFactory:
        def create(
            self,
            *,
            timeout_seconds: int | None = None,
            db: Any = None,
            user: Any = None,
            session_id: Any = None,
            ai_instance_id: Any = None,
            unit_of_work: Any = None,
            trusted_authorization_document: Any = None,
            trusted_session_authorization_document: Any = None,
        ) -> Any:
            from kait_os_main.tools.tool_executor import ToolExecutorService

            kwargs = {
                "db": db,
                "user": user,
                "session_id": session_id,
                "ai_instance_id": ai_instance_id,
                "unit_of_work": unit_of_work,
                "trusted_authorization_document": trusted_authorization_document,
                "trusted_session_authorization_document": trusted_session_authorization_document,
            }
            if timeout_seconds is not None:
                kwargs["timeout_seconds"] = timeout_seconds
            return ToolExecutorService(**kwargs)

    return _DefaultToolExecutorFactory()


def get_tool_executor_factory() -> ToolExecutorFactoryPort:
    if _tool_executor_provider is not None:
        return _tool_executor_provider()
    return _build_default_tool_executor_factory()
