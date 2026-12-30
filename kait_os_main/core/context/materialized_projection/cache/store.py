from __future__ import annotations

from typing import Protocol

from kait_os_main.core.context.materialized_projection.contracts import MaterializedProjection


class ProjectionCacheStore(Protocol):
    """Minimal cache-store protocol for materialized projections."""

    def get(self, key: tuple[str, ...]) -> MaterializedProjection | None:
        ...

    def set(self, key: tuple[str, ...], projection: MaterializedProjection) -> None:
        ...

    def delete(self, key: tuple[str, ...]) -> None:
        ...


__all__ = ["ProjectionCacheStore"]
