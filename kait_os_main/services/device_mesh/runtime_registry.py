"""Device Mesh runtime registry seam.

This module owns only app/process-scope reuse of RelayRuntimeService instances.
It does not import database layers, routers, concrete HTTP clients, or any
background runtime loop.
"""

from __future__ import annotations

from collections.abc import Callable

from kait_os_main.services.device_mesh.relay_runtime_service import RelayRuntimeService
from kait_os_main.services.device_mesh.transports.relay_runtime import RelaySendClientFactory


class DeviceMeshRuntimeRegistry:
    """App/process-scope holder for relay runtime services."""

    def __init__(self) -> None:
        self._relay_runtimes: dict[str, RelayRuntimeService] = {}

    def has(self, runtime_key: str = "default") -> bool:
        return runtime_key in self._relay_runtimes

    def get(self, runtime_key: str = "default") -> RelayRuntimeService | None:
        return self._relay_runtimes.get(runtime_key)

    def get_or_create_relay_runtime(
        self,
        *,
        send_client_factory: RelaySendClientFactory,
        runtime_key: str = "default",
        transport_name: str = "relay",
    ) -> RelayRuntimeService:
        existing = self.get(runtime_key)
        if existing is not None:
            return existing
        runtime = RelayRuntimeService(
            send_client_factory=send_client_factory,
            transport_name=transport_name,
        )
        self._relay_runtimes[runtime_key] = runtime
        return runtime

    def reset(self, runtime_key: str | None = None) -> None:
        if runtime_key is None:
            self._relay_runtimes.clear()
            return
        self._relay_runtimes.pop(runtime_key, None)

    def keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._relay_runtimes))


_device_mesh_runtime_registry: DeviceMeshRuntimeRegistry | None = None


def get_device_mesh_runtime_registry() -> DeviceMeshRuntimeRegistry:
    global _device_mesh_runtime_registry
    if _device_mesh_runtime_registry is None:
        _device_mesh_runtime_registry = DeviceMeshRuntimeRegistry()
    return _device_mesh_runtime_registry


def reset_device_mesh_runtime_registry() -> None:
    global _device_mesh_runtime_registry
    _device_mesh_runtime_registry = None
