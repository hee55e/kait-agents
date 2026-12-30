"""Relay runtime service skeleton for Device Mesh.

This module owns only the service-level seam that holds a transport manager and
wires one relay transport through the injected client factory. It does not own
DB access, router integration, background loops, or real network clients.
"""

from __future__ import annotations

from kait_os_main.schemas.device_mesh import DeviceTaskEnvelope
from kait_os_main.services.device_mesh.transport_contract import DeviceMeshReceiveCallback, DeviceMeshReceiveContext, DeviceMeshSendContext, DeviceMeshSendResult
from kait_os_main.services.device_mesh.transport_manager import DeviceMeshTransportManager
from kait_os_main.services.device_mesh.transports import RelayDeviceMeshTransport, RelaySendClientFactory, wire_relay_transport


class RelayRuntimeService:
    """Manual-invoke runtime holder for the relay transport stack."""

    def __init__(
        self,
        *,
        send_client_factory: RelaySendClientFactory,
        transport_name: str = "relay",
        manager: DeviceMeshTransportManager | None = None,
    ) -> None:
        self._send_client_factory = send_client_factory
        self._transport_name = transport_name
        self._manager = manager or DeviceMeshTransportManager()

    @property
    def manager(self) -> DeviceMeshTransportManager:
        return self._manager

    def is_wired(self) -> bool:
        return self._manager.directory.get(self._transport_name) is not None

    def get_transport(self) -> RelayDeviceMeshTransport | None:
        transport = self._manager.directory.get(self._transport_name)
        if transport is None:
            return None
        return transport

    def ensure_wired(self, *, replace: bool = False) -> RelayDeviceMeshTransport:
        existing = self.get_transport()
        if existing is not None and not replace:
            return existing
        return wire_relay_transport(
            self._manager,
            send_client_factory=self._send_client_factory,
            transport_name=self._transport_name,
            replace=replace,
        )

    async def start(self) -> RelayDeviceMeshTransport:
        transport = self.ensure_wired()
        await transport.start()
        return transport

    async def stop(self) -> None:
        transport = self.get_transport()
        if transport is None:
            return
        await transport.stop()

    def add_receive_callback(self, callback: DeviceMeshReceiveCallback) -> None:
        self._manager.add_receive_callback(callback)

    def remove_receive_callback(self, callback: DeviceMeshReceiveCallback) -> None:
        self._manager.remove_receive_callback(callback)

    def clear_receive_callbacks(self) -> None:
        self._manager.clear_receive_callbacks()

    async def send_envelope(
        self,
        envelope: DeviceTaskEnvelope,
        context: DeviceMeshSendContext | None = None,
    ) -> DeviceMeshSendResult:
        self.ensure_wired()
        return await self._manager.send_envelope(envelope, context)

    async def receive_envelope(
        self,
        envelope: DeviceTaskEnvelope,
        context: DeviceMeshReceiveContext | None = None,
    ) -> None:
        transport = self.ensure_wired()
        await transport.receive_envelope(envelope, context)
