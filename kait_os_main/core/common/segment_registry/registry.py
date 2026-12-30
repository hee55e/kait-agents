from __future__ import annotations

from typing import ClassVar

from .accessors import SegmentRegistryAccessorMixin
from .compat import SegmentRegistryCompatMixin
from .registry_core import SegmentRegistryCore


class SegmentRegistry(SegmentRegistryAccessorMixin, SegmentRegistryCompatMixin, SegmentRegistryCore):
    """Public SegmentRegistry facade (strict core + compatibility shim + accessors)."""

    _instance: ClassVar["SegmentRegistry | None"] = None

    def __init__(self) -> None:
        if hasattr(self, "_aliases"):
            return
        super().__init__()
        self._init_segment_registry_compat()
        self._complete_init()


segment_registry = SegmentRegistry.get_instance()


__all__ = ["SegmentRegistry", "segment_registry"]

