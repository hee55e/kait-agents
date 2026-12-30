from __future__ import annotations

from typing import Any, ClassVar, Generic, TypeVar

from kait_os_main.core.common.registry_aliases import register_manifest_aliases, resolve_alias_name

ProviderT = TypeVar("ProviderT")


class ProviderRegistryAliasCompatMixin(Generic[ProviderT]):
    """Compatibility shim for alias-aware provider lookup on top of strict provider registry core."""

    _default_alias_map: ClassVar[dict[str, str]] = {}
    _alias_map: dict[str, str]

    def _init_provider_registry_alias_compat(self) -> None:
        self._alias_map = dict(self._default_alias_map)

    def register(
        self,
        name: str,
        type_class: type[ProviderT],
        *,
        manifest: dict[str, Any] | None = None,
        override: bool = True,
    ) -> None:
        super().register(name, type_class, manifest=manifest, override=override)
        register_manifest_aliases(self._alias_map, manifest, canonical_key="provider")

    def get_provider_class(self, name: str) -> type[ProviderT] | None:
        primary_name = resolve_alias_name(self._alias_map, name)
        return super().get_provider_class(primary_name)
