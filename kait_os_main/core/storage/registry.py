"""Storage provider registry (manifest-driven)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from kait_os_main.core.common.registry_base import RegistryBase
from kait_os_main.core.interfaces.storage import StorageInterface, StorageLocation


class StorageProviderBase(ABC):
    @abstractmethod
    def create(self, location: StorageLocation, context: dict[str, Any] | None = None) -> StorageInterface:
        raise NotImplementedError


class StorageProviderRegistry(RegistryBase[StorageProviderBase]):
    _base_class = StorageProviderBase

    def __init__(self) -> None:
        super().__init__()
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        return [Path(__file__).parent / "providers"]

    def _create_instance(self, cls, manifest: dict[str, Any]) -> StorageProviderBase:
        return cls()
