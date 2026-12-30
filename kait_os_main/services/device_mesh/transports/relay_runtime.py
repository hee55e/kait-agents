"""Relay runtime wiring skeleton for Device Mesh.

This module owns only the assembly seam that creates a relay transport from an
injected factory and registers it with a transport manager. It does not own any
network implementation, database access, router integration, or background loop.
"""

from __future__ import annotations

from collections.abc import Callable

from kait_os_main.services.device_mesh.transport_manager import DeviceMeshTransportManager
from kait_os_main.services.device_mesh.transports.relay import RelayDeviceMeshTransport, RelaySendClient

RelaySendClientFactory = Callable[[], RelaySendClient]


def build_relay_transport(
    *,
    send_client_factory: RelaySendClientFactory,
    transport_name: str = "relay",
) -> RelayDeviceMeshTransport:
    """Create a relay transport from an injected client factory."""
    send_client = send_client_factory()
    return RelayDeviceMeshTransport(send_client=send_client, transport_name=transport_name)


def wire_relay_transport(
    manager: DeviceMeshTransportManager,
    *,
    send_client_factory: RelaySendClientFactory,
    transport_name: str = "relay",
    replace: bool = False,
) -> RelayDeviceMeshTransport:
    """Build and register a relay transport into the provided manager."""
    transport = build_relay_transport(send_client_factory=send_client_factory, transport_name=transport_name)
    manager.register_transport(transport, replace=replace)
    return transport
