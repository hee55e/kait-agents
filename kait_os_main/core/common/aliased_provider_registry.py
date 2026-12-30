"""
Aliased Provider Registry facade.

Strict provider loading lives in `ProviderRegistryCore`.
Alias/deprecated compatibility lives in `ProviderRegistryAliasCompatMixin`.
"""

from __future__ import annotations

from typing import ClassVar, Generic, TypeVar

from kait_os_main.core.common.provider_registry_compat import ProviderRegistryAliasCompatMixin
from kait_os_main.core.common.provider_registry_core import ProviderRegistryCore

ProviderT = TypeVar("ProviderT")


class AliasedProviderRegistry(
    ProviderRegistryAliasCompatMixin[ProviderT],
    ProviderRegistryCore[ProviderT],
    Generic[ProviderT],
):
    """Public provider registry facade that preserves legacy alias behavior."""

    _default_alias_map: ClassVar[dict[str, str]] = {}

    def __init__(self) -> None:
        if hasattr(self, "_alias_map"):
            return
        super().__init__()
        self._init_provider_registry_alias_compat()
        self._complete_init()
