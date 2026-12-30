"""Device Mesh transport adapter directory.

The directory owns in-memory transport adapter registration/selection only.
It does not import database/router layers and does not instantiate concrete
transport implementations.
"""

from __future__ import annotations

from collections.abc import Iterable

from kait_os_main.services.device_mesh.transport_contract import (
    DeviceMeshTransport,
    DeviceMeshTransportCapability,
    DeviceMeshTransportStatus,
)


class DeviceMeshTransportDirectory:
    """In-memory directory for already-constructed transport adapters."""

    def __init__(self) -> None:
        self._transports: dict[str, DeviceMeshTransport] = {}

    def register(self, transport: DeviceMeshTransport, *, replace: bool = False) -> DeviceMeshTransport:
        name = transport.transport_name.strip()
        if not name:
            raise ValueError("transport_name must not be empty")
        if name in self._transports and not replace:
            raise ValueError(f"device mesh transport already registered: {name}")
        self._transports[name] = transport
        return transport

    def unregister(self, transport_name: str) -> DeviceMeshTransport | None:
        return self._transports.pop(transport_name, None)

    def get(self, transport_name: str) -> DeviceMeshTransport | None:
        return self._transports.get(transport_name)

    def list_transports(self) -> list[DeviceMeshTransport]:
        return [self._transports[name] for name in sorted(self._transports)]

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._transports))

    def find_by_capability(
        self,
        capability: DeviceMeshTransportCapability,
        *,
        require_ready: bool = False,
    ) -> list[DeviceMeshTransport]:
        transports: Iterable[DeviceMeshTransport] = self.list_transports()
        out: list[DeviceMeshTransport] = []
        for transport in transports:
            if capability not in transport.capabilities:
                continue
            if require_ready and transport.status != DeviceMeshTransportStatus.READY:
                continue
            out.append(transport)
        return out

    def select_for_capability(
        self,
        capability: DeviceMeshTransportCapability,
        *,
        require_ready: bool = True,
    ) -> DeviceMeshTransport:
        matches = self.find_by_capability(capability, require_ready=require_ready)
        if not matches:
            readiness = "ready " if require_ready else ""
            raise ValueError(f"No {readiness}device mesh transport supports capability: {capability.value}")
        return matches[0]

    def clear(self) -> None:
        self._transports.clear()
