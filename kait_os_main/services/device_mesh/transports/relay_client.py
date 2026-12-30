"""Relay send client adapter skeleton for Device Mesh.

This module defines the concrete callable shape used by relay transport/runtime
layers. It still does not own any real HTTP implementation, database access,
router integration, or background execution.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from kait_os_main.schemas.device_mesh import DeviceTaskEnvelope
from kait_os_main.services.device_mesh.transport_contract import DeviceMeshSendContext, DeviceMeshSendResult

JSONMapping = Mapping[str, Any]
RelayClientExecutor = Callable[["RelayClientConfig", DeviceTaskEnvelope, DeviceMeshSendContext | None], Awaitable[DeviceMeshSendResult]]


@dataclass(frozen=True, slots=True)
class RelayClientConfig:
    endpoint: str
    timeout_seconds: float | None = None
    headers: Mapping[str, str] = field(default_factory=dict)
    metadata: JSONMapping = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.endpoint.strip():
            raise ValueError("RelayClientConfig.endpoint must not be empty")


class RelayDeviceMeshSendClient:
    """Concrete callable skeleton used by relay transport/runtime seams."""

    def __init__(self, *, config: RelayClientConfig, send_impl: RelayClientExecutor) -> None:
        self._config = config
        self._send_impl = send_impl

    @property
    def config(self) -> RelayClientConfig:
        return self._config

    async def __call__(
        self,
        envelope: DeviceTaskEnvelope,
        context: DeviceMeshSendContext | None = None,
    ) -> DeviceMeshSendResult:
        return await self._send_impl(self._config, envelope, context)
