from __future__ import annotations

from typing import Any, ClassVar, Generic, TypeVar

from kait_os_main.core.common.registry_base import RegistryBase

ProviderT = TypeVar("ProviderT")


class ProviderRegistryCore(RegistryBase[type[ProviderT]], Generic[ProviderT]):
    """Strict provider registry core without alias/deprecated compatibility behavior."""

    _manifest_required_keys: ClassVar[set[str]] = {"provider", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "*/manifest.json"
    _type_name_key: ClassVar[str] = "provider"
    _provider_label: ClassVar[str] = "provider"

    def __init__(self) -> None:
        super().__init__()

    def _create_instance(self, cls: type, manifest: dict[str, Any]) -> type:
        """RegistryBase cache stores provider classes, not provider instances."""
        return cls

    def get_provider_class(self, name: str) -> type[ProviderT] | None:
        return self.get(name, create_instance=True)

    def create_provider_instance(self, name: str, **kwargs: Any) -> ProviderT:
        cls = self.get_provider_class(name)
        if not cls:
            raise ValueError(f"Unsupported {self._provider_label} provider: {name}")

        valid_kwargs = self.filter_constructor_kwargs(cls, **kwargs)
        return cls(**valid_kwargs)
