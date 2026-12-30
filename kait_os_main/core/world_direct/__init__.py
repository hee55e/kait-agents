"""KAIT-native World direct surface.

Keep this package initializer light: schema/CRUD modules import
``core.world_direct.contracts`` as the route/action SSOT, so importing this
package must not eagerly import service modules that depend back on schemas.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .contracts import WORLD_ACTIONS, WORLD_ROUTES

if TYPE_CHECKING:  # pragma: no cover - typing-only export
    from .service import WorldService


def get_world_service() -> "WorldService":
    from .service import get_world_service as _get_world_service

    return _get_world_service()


def __getattr__(name: str) -> Any:
    if name == "WorldService":
        from .service import WorldService

        return WorldService
    raise AttributeError(name)


__all__ = ["WORLD_ACTIONS", "WORLD_ROUTES", "WorldService", "get_world_service"]
