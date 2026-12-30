"""Device Mesh transport contract.

This module defines transport-facing interfaces only. It has no database,
router, background loop, or concrete transport implementation ownership.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol

from kait_os_main.schemas.device_mesh import DeviceTaskEnvelope

JSONMapping = Mapping[str, Any]


class DeviceMeshTransportCapability(str, Enum):
    """Abstract transport capabilities, independent from concrete transport backends."""

    DISCOVERY = "discovery"
    PAIRING_HINT_EXCHANGE = "pairing_hint_exchange"
    ENVELOPE_SEND = "envelope_send"
    ENVELOPE_RECEIVE = "envelope_receive"
    HEARTBEAT = "heartbeat"
    LARGE_PAYLOAD = "large_payload"
    ASSET_REFERENCE_TRANSFER = "asset_reference_transfer"


class DeviceMeshTransportStatus(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    READY = "ready"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class DeviceMeshTransportPeer:
    """A peer visible to a transport implementation.

    The peer record is intentionally a routing hint, not a database record.
    """

    device_id: str
    endpoint_hint: str | None = None
    metadata: JSONMapping = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DeviceMeshSendContext:
    """Optional send-time context supplied by the caller."""

    trace_id: str | None = None
    preferred_peer: DeviceMeshTransportPeer | None = None
    deadline_seconds: float | None = None
    metadata: JSONMapping = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DeviceMeshReceiveContext:
    """Receive-time metadata emitted by a transport implementation."""

    source_peer: DeviceMeshTransportPeer | None = None
    received_at_iso: str | None = None
    metadata: JSONMapping = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DeviceMeshSendResult:
    """Result returned after a transport accepts or rejects an envelope send request."""

    accepted: bool
    envelope_id: str
    status: str
    transport_message_id: str | None = None
    retryable: bool = False
    error_code: str | None = None
    error_message: str | None = None
    metadata: JSONMapping = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DeviceMeshTransportHealth:
    """Transport health snapshot."""

    status: DeviceMeshTransportStatus
    message: str | None = None
    metadata: JSONMapping = field(default_factory=dict)


DeviceMeshReceiveCallback = Callable[[DeviceTaskEnvelope, DeviceMeshReceiveContext], Awaitable[None]]


class DeviceMeshTransport(Protocol):
    """Protocol implemented by concrete device-mesh transport adapters."""

    @property
    def transport_name(self) -> str:
        ...

    @property
    def status(self) -> DeviceMeshTransportStatus:
        ...

    @property
    def capabilities(self) -> frozenset[DeviceMeshTransportCapability]:
        ...

    def set_receive_callback(self, callback: DeviceMeshReceiveCallback | None) -> None:
        ...

    async def start(self) -> None:
        ...

    async def stop(self) -> None:
        ...

    async def send_envelope(
        self,
        envelope: DeviceTaskEnvelope,
        context: DeviceMeshSendContext | None = None,
    ) -> DeviceMeshSendResult:
        ...

    async def health(self) -> DeviceMeshTransportHealth:
        ...
