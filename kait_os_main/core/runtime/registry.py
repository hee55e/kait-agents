from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

from kait_os_main.core.common.registry_base import RegistryBase
from kait_os_main.core.runtime.ports.manifests.base import BaseRuntimePortProvider

_MANIFESTS_DIR = Path(__file__).resolve().parent / "ports" / "manifests"


class RuntimePortRegistry(RegistryBase[Any]):
    """RegistryBase-based runtime port registry (single SSOT)."""

    _base_class: ClassVar[type] = BaseRuntimePortProvider
    _manifest_required_keys: ClassVar[set[str]] = {
        "type_name",
        "entry_point",
        "class_name",
        "target_module",
        "target_symbol",
    }
    _manifest_glob_pattern: ClassVar[str] = "*.json"

    def __init__(self) -> None:
        if hasattr(self, "_runtime_ready"):
            return
        super().__init__()
        self._runtime_ready = True
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        return [_MANIFESTS_DIR]

    def _create_instance(self, cls: Any, manifest: dict[str, Any]) -> Any:
        kwargs = self.filter_constructor_kwargs(cls, manifest=manifest)
        return cls(**kwargs)

    def require_provider(self, name: str) -> Any:
        provider = self.get(name, create_instance=True)
        if provider is not None:
            return provider
        raise RuntimeError(
            f"core.runtime service port '{name}' is not configured. "
            "Call `register_core_service_ports()` during startup."
        )
