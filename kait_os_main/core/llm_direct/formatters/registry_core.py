from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

from kait_os_main.core.common.registry_base import RegistryBase

from .base import BaseMessageFormatter


class FormatterRegistryCore(RegistryBase[type[BaseMessageFormatter]]):
    """Strict formatter registry core without alias compatibility behavior."""

    _base_class: ClassVar[type] = BaseMessageFormatter
    _manifest_required_keys: ClassVar[set[str]] = {"formatter", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "**/manifest.json"
    _type_name_key: ClassVar[str] = "formatter"

    def __init__(self) -> None:
        super().__init__()

    def _get_discovery_paths(self) -> list[Path]:
        return [Path(__file__).parent]

    def register(
        self,
        name: str,
        type_class: type[BaseMessageFormatter],
        *,
        manifest: dict[str, Any] | None = None,
        override: bool = True,
    ) -> None:
        if manifest:
            setattr(type_class, "_manifest", dict(manifest))
        super().register(name, type_class, manifest=manifest, override=override)

    def _create_instance(self, cls: type, manifest: dict[str, Any]) -> type:
        return cls

    def get(self, name: str, *, create_instance: bool = True) -> type[BaseMessageFormatter] | None:
        with self._registry_lock:
            return self._registry.get(name)

    def get_formatter_class(self, formatter: str) -> type[BaseMessageFormatter] | None:
        return self.get(formatter)

    def create_formatter(self, formatter: str, **kwargs: Any) -> BaseMessageFormatter:
        formatter_class = self.get(formatter)
        if not formatter_class:
            available = self.list_types()
            raise ValueError(f"Unknown formatter '{formatter}'. Available: {available}")
        try:
            return formatter_class(**kwargs)
        except TypeError:
            return formatter_class()
