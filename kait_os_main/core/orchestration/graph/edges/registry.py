"""EdgeRegistry public facade."""

from __future__ import annotations

from typing import ClassVar

from .base import EdgeBase
from .registry_core import EdgeRegistryCore


class EdgeRegistry(EdgeRegistryCore):
    """Public edge registry facade over the strict manifest-driven core."""

    _instance: ClassVar["EdgeRegistry | None"] = None

    @classmethod
    def get_class(cls, edge_type: str) -> type[EdgeBase] | None:
        instance = cls.get_instance()
        with instance._registry_lock:
            return instance._registry.get(edge_type)
