"""Relay transport skeleton for Device Mesh.

This module is a concrete transport shape with injected send behavior only.
It does not hardcode any network client, endpoint, router, database access,
or background runtime loop.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from kait_os_main.schemas.device_mesh import DeviceTaskEnvelope
from kait_os_main.services.device_mesh.transport_contract import (
    DeviceMeshReceiveContext,
    DeviceMeshSendContext,
    DeviceMeshSendResult,
    DeviceMeshTransportCapability,
    DeviceMeshTransportStatus,
)
from kait_os_main.services.device_mesh.transports.base import BaseDeviceMeshTransport

RelaySendClient = Callable[[DeviceTaskEnvelope, DeviceMeshSendContext | None], Awaitable[DeviceMeshSendResult]]


class RelayDeviceMeshTransport(BaseDeviceMeshTransport):
    """Relay-shaped transport skeleton backed by an injected async send client."""

    DEFAULT_CAPABILITIES = {
        DeviceMeshTransportCapability.ENVELOPE_SEND,
        DeviceMeshTransportCapability.ENVELOPE_RECEIVE,
        DeviceMeshTransportCapability.HEARTBEAT,
    }

    def __init__(self, *, send_client: RelaySendClient, transport_name: str = "relay") -> None:
        super().__init__(transport_name=transport_name, capabilities=set(self.DEFAULT_CAPABILITIES))
        self._send_client = send_client

    async def send_envelope(
        self,
        envelope: DeviceTaskEnvelope,
        context: DeviceMeshSendContext | None = None,
    ) -> DeviceMeshSendResult:
        if self.status != DeviceMeshTransportStatus.READY:
            return DeviceMeshSendResult(
                accepted=False,
                envelope_id=envelope.envelope_id,
                status="transport_not_ready",
                retryable=True,
                error_code="transport_not_ready",
                error_message=f"Relay transport is not ready: {self.status.value}",
            )
        return await self._send_client(envelope, context)

    async def receive_envelope(
        self,
        envelope: DeviceTaskEnvelope,
        context: DeviceMeshReceiveContext | None = None,
    ) -> None:
        """Forward an already-decoded inbound envelope to the registered callback."""
        await self._emit_received_envelope(envelope, context)
