"""Base class for Device Mesh transport adapters.

This is an abstract helper only. It stores callback state and common health
metadata, but performs no concrete I/O and imports no database/router layer.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from kait_os_main.schemas.device_mesh import DeviceTaskEnvelope
from kait_os_main.services.device_mesh.transport_contract import (
    DeviceMeshReceiveCallback,
    DeviceMeshReceiveContext,
    DeviceMeshSendContext,
    DeviceMeshSendResult,
    DeviceMeshTransportCapability,
    DeviceMeshTransportHealth,
    DeviceMeshTransportStatus,
)


class BaseDeviceMeshTransport(ABC):
    """Abstract base for concrete device-mesh transport adapters."""

    def __init__(self, *, transport_name: str, capabilities: set[DeviceMeshTransportCapability] | None = None) -> None:
        if not transport_name.strip():
            raise ValueError("transport_name must not be empty")
        self._transport_name = transport_name
        self._capabilities = frozenset(capabilities or set())
        self._status = DeviceMeshTransportStatus.STOPPED
        self._receive_callback: DeviceMeshReceiveCallback | None = None

    @property
    def transport_name(self) -> str:
        return self._transport_name

    @property
    def status(self) -> DeviceMeshTransportStatus:
        return self._status

    @property
    def capabilities(self) -> frozenset[DeviceMeshTransportCapability]:
        return self._capabilities

    def supports(self, capability: DeviceMeshTransportCapability) -> bool:
        return capability in self._capabilities

    def set_receive_callback(self, callback: DeviceMeshReceiveCallback | None) -> None:
        self._receive_callback = callback

    async def _emit_received_envelope(
        self,
        envelope: DeviceTaskEnvelope,
        context: DeviceMeshReceiveContext | None = None,
    ) -> None:
        if self._receive_callback is None:
            return
        await self._receive_callback(envelope, context or DeviceMeshReceiveContext())

    async def start(self) -> None:
        self._status = DeviceMeshTransportStatus.READY

    async def stop(self) -> None:
        self._status = DeviceMeshTransportStatus.STOPPED

    async def health(self) -> DeviceMeshTransportHealth:
        return DeviceMeshTransportHealth(status=self._status)

    @abstractmethod
    async def send_envelope(
        self,
        envelope: DeviceTaskEnvelope,
        context: DeviceMeshSendContext | None = None,
    ) -> DeviceMeshSendResult:
        """Accept or reject a send request without owning persistence."""
        raise NotImplementedError
