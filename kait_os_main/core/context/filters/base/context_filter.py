"""Common context filter runtime contracts and compatibility base classes."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from kait_os_main.schemas.context import ContextPart, PipelineState


@dataclass(slots=True)
class FilterExecutionContext:
    """Normalized runtime input contract passed into manifest-based filter dispatch."""

    db_session: Any | None = None
    processor: Any | None = None
    pipeline_state: PipelineState | dict[str, Any] | None = None
    session_id: Any | None = None
    perception_config: Any | None = None
    perception_config_dict: dict[str, Any] | None = None
    user_id: Any | None = None
    ai_instance_id: Any | None = None
    config: dict[str, Any] | None = None
    config_source: str | None = None

    @classmethod
    def from_runtime(
        cls,
        *,
        db_session: Any | None,
        processor: Any | None,
        pipeline_state: dict[str, Any] | None,
        session_id: Any | None,
        perception_config: Any | None,
        perception_config_dict: dict[str, Any] | None,
        user_id: Any | None,
        ai_instance_id: Any | None,
        config: dict[str, Any] | None,
        config_source: str | None,
    ) -> "FilterExecutionContext":
        return cls(
            db_session=db_session,
            processor=processor,
            pipeline_state=pipeline_state or {},
            session_id=session_id,
            perception_config=perception_config,
            perception_config_dict=perception_config_dict,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            config=config or {},
            config_source=config_source,
        )

    def to_param_context(self) -> dict[str, Any]:
        return {
            "db_session": self.db_session,
            "processor": self.processor,
            "pipeline_state": self.pipeline_state or {},
            "session_id": self.session_id,
            "perception_config": self.perception_config,
            "perception_config_dict": self.perception_config_dict,
            "user_id": self.user_id,
            "ai_instance_id": self.ai_instance_id,
            "config": self.config or {},
            "_config_source": self.config_source,
        }


FilterApplyResult = ContextPart | list[ContextPart] | None


@runtime_checkable
class ContextFilterProtocol(Protocol):
    """Explicit structural runtime protocol for manifest-dispatched context filters."""

    filter_type: str
    requires_database: bool
    db: Any | None

    def __init__(self, db_connection: Any | None = None) -> None: ...

    async def apply(self, *args: Any, **kwargs: Any) -> FilterApplyResult: ...


class BaseContextFilter(ABC):
    """Compatibility-first base class for context filters.

    Existing filters are not required to subclass this immediately. The runtime
    contract is standardized structurally via ``ContextFilterProtocol`` and the
    manifest-dispatch validation layer.
    """

    #: Optional canonical filter type identifier. Subclasses typically override
    #: this with their own ``filter_type`` string.
    filter_type: str = "unknown"

    #: Filters remain database-backed by default. Proven pure filters may opt out
    #: so the dispatcher does not allocate and close an unused child session.
    requires_database: bool = True

    def __init__(self, db_connection: Any | None = None) -> None:
        self.db = db_connection

    @abstractmethod
    async def apply(  # pragma: no cover - interface contract
        self,
        *args: Any,
        **kwargs: Any,
    ) -> FilterApplyResult:
        """Produce one or more context parts."""

    def get_visibility_config(self) -> dict[str, Any]:
        """Optional visibility configuration for UI consumers."""

        return {}


ContextFilter = BaseContextFilter


__all__ = [
    "BaseContextFilter",
    "ContextFilter",
    "ContextFilterProtocol",
    "FilterApplyResult",
    "FilterExecutionContext",
]
