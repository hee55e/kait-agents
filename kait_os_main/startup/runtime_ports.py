from __future__ import annotations


def register_runtime_ports() -> None:
    """Register service adapters for core runtime ports during app startup."""
    from kait_os_main.services.runtime import register_core_service_ports

    register_core_service_ports()
