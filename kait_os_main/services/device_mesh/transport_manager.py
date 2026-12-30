"""Device Mesh transport manager skeleton.

The manager delegates envelope sends to registered transports and fans inbound
envelopes into callbacks. It does not own persistence, routing APIs, concrete
transport implementations, background loops, or capability execution.
"""

from __future__ import annotations

from collections.abc import Iterable

from kait_os_main.schemas.device_mesh import DeviceTaskEnvelope
from kait_os_main.services.device_mesh.transport_contract import (
    DeviceMeshReceiveCallback,
    DeviceMeshReceiveContext,
    DeviceMeshSendContext,
    DeviceMeshSendResult,
    DeviceMeshTransport,
    DeviceMeshTransportCapability,
)
from kait_os_main.services.device_mesh.transport_directory import DeviceMeshTransportDirectory


class DeviceMeshTransportManager:
    """Coordinates registered transport adapters without implementing I/O."""

    def __init__(self, directory: DeviceMeshTransportDirectory | None = None) -> None:
        self.directory = directory or DeviceMeshTransportDirectory()
        self._receive_callbacks: list[DeviceMeshReceiveCallback] = []

    def register_transport(self, transport: DeviceMeshTransport, *, replace: bool = False) -> DeviceMeshTransport:
        registered = self.directory.register(transport, replace=replace)
        registered.set_receive_callback(self._handle_received_envelope)
        return registered

    def unregister_transport(self, transport_name: str) -> DeviceMeshTransport | None:
        transport = self.directory.unregister(transport_name)
        if transport is not None:
            transport.set_receive_callback(None)
        return transport

    def list_transports(self) -> list[DeviceMeshTransport]:
        return self.directory.list_transports()

    def add_receive_callback(self, callback: DeviceMeshReceiveCallback) -> None:
        if callback not in self._receive_callbacks:
            self._receive_callbacks.append(callback)

    def remove_receive_callback(self, callback: DeviceMeshReceiveCallback) -> None:
        self._receive_callbacks = [candidate for candidate in self._receive_callbacks if candidate is not callback]

    def clear_receive_callbacks(self) -> None:
        self._receive_callbacks.clear()

    def find_transports(
        self,
        capability: DeviceMeshTransportCapability,
        *,
        require_ready: bool = False,
    ) -> list[DeviceMeshTransport]:
        return self.directory.find_by_capability(capability, require_ready=require_ready)

    async def send_envelope(
        self,
        envelope: DeviceTaskEnvelope,
        context: DeviceMeshSendContext | None = None,
        *,
        required_capability: DeviceMeshTransportCapability = DeviceMeshTransportCapability.ENVELOPE_SEND,
    ) -> DeviceMeshSendResult:
        transport = self.directory.select_for_capability(required_capability, require_ready=True)
        return await transport.send_envelope(envelope, context)

    async def start_all(self) -> None:
        for transport in self.list_transports():
            await transport.start()

    async def stop_all(self) -> None:
        for transport in self.list_transports():
            await transport.stop()

    async def _handle_received_envelope(
        self,
        envelope: DeviceTaskEnvelope,
        context: DeviceMeshReceiveContext,
    ) -> None:
        callbacks: Iterable[DeviceMeshReceiveCallback] = tuple(self._receive_callbacks)
        for callback in callbacks:
            await callback(envelope, context)
