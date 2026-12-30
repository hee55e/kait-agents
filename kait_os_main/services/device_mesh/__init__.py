"""Device Mesh local service skeletons.

This package owns local DB helpers only at this stage. Routers, transports,
runtime listeners, and envelope execution/routing are intentionally out of scope.
"""

from .capability import DeviceCapabilityService
from .identity import DeviceIdentityService
from .inbox import DeviceInboxService
from .journal import DeviceJournalService
from .outbox import DeviceOutboxService
from .pairing import DevicePairingService
from .presence import DevicePresenceService
from .relay_runtime_service import RelayRuntimeService
from .runtime_registry import DeviceMeshRuntimeRegistry, get_device_mesh_runtime_registry, reset_device_mesh_runtime_registry
from .transport_contract import (
    DeviceMeshReceiveCallback,
    DeviceMeshReceiveContext,
    DeviceMeshSendContext,
    DeviceMeshSendResult,
    DeviceMeshTransportCapability,
    DeviceMeshTransportHealth,
    DeviceMeshTransportStatus,
)
from .transport_directory import DeviceMeshTransportDirectory
from .transport_manager import DeviceMeshTransportManager
from .transports import BaseDeviceMeshTransport

__all__ = [
    "DeviceCapabilityService",
    "DeviceIdentityService",
    "DeviceInboxService",
    "DeviceJournalService",
    "DeviceOutboxService",
    "DevicePairingService",
    "DevicePresenceService",
    "RelayRuntimeService",
    "DeviceMeshRuntimeRegistry",
    "get_device_mesh_runtime_registry",
    "reset_device_mesh_runtime_registry",
    "DeviceMeshReceiveCallback",
    "DeviceMeshReceiveContext",
    "DeviceMeshSendContext",
    "DeviceMeshSendResult",
    "DeviceMeshTransportCapability",
    "DeviceMeshTransportHealth",
    "DeviceMeshTransportStatus",
    "DeviceMeshTransportDirectory",
    "DeviceMeshTransportManager",
    "BaseDeviceMeshTransport",
]
