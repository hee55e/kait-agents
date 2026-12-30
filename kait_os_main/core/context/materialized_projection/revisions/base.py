from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from kait_os_main.core.context.materialized_projection.contracts import RevisionDependency


@dataclass(frozen=True, slots=True)
class RevisionProviderContext:
    """Runtime context passed to revision dependency providers."""

    filter_type: str
    processor: Any = None
    pipeline_state: dict[str, Any] = field(default_factory=dict)
    user_id: Any = None
    session_id: Any = None
    ai_instance_id: Any = None
    db_session: Any = None


@dataclass(frozen=True, slots=True)
class RevisionProviderResult:
    dependency: RevisionDependency


class RevisionDependencyProvider(Protocol):
    """Protocol for source-owned revision resolvers consumed by ContextBuilder."""

    name: str

    async def resolve(self, context: RevisionProviderContext) -> RevisionProviderResult:
        """Return a compact revision dependency for the current runtime context."""


__all__ = ["RevisionDependencyProvider", "RevisionProviderContext", "RevisionProviderResult"]
