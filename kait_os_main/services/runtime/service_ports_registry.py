from __future__ import annotations

from kait_os_main.core.runtime.registry import RuntimePortRegistry


def register_core_service_ports(force: bool = False) -> None:
    if force:
        RuntimePortRegistry.reset_instance()
    RuntimePortRegistry.get_instance()

