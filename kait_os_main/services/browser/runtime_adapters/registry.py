from __future__ import annotations

from collections.abc import Sequence

from kait_os_main.core.viewport.base import BaseViewportSession

from .base import BrowserRuntimeAdapter


class BrowserRuntimeAdapterRegistry:
    """Small explicit registry resolving the first runtime adapter that supports a session."""

    def __init__(self, adapters: Sequence[BrowserRuntimeAdapter]):
        self._adapters = tuple(adapters)
        adapters_by_slot_type: dict[str, tuple[BrowserRuntimeAdapter, ...]] = {}
        supported_slot_types: list[str] = []
        grouped: dict[str, list[BrowserRuntimeAdapter]] = {}
        for adapter in self._adapters:
            for slot_type in adapter.supported_slot_types():
                if slot_type not in grouped:
                    grouped[slot_type] = []
                    supported_slot_types.append(slot_type)
                grouped[slot_type].append(adapter)
        for slot_type, slot_adapters in grouped.items():
            adapters_by_slot_type[slot_type] = tuple(slot_adapters)
        self._adapters_by_slot_type = adapters_by_slot_type
        self._supported_slot_types = tuple(supported_slot_types)

    def resolve(self, session: BaseViewportSession) -> BrowserRuntimeAdapter:
        slot_type = getattr(session, "slot_type", None)
        for adapter in self._adapters_by_slot_type.get(slot_type, self._adapters):
            if adapter.supports(session):
                return adapter
        raise RuntimeError(f"No browser runtime adapter supports viewport slot '{session.slot_type}'")

    def list(self) -> tuple[BrowserRuntimeAdapter, ...]:
        return self._adapters

    def supported_slot_types(self) -> tuple[str, ...]:
        return self._supported_slot_types
