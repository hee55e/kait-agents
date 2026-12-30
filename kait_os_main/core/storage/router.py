"""Storage router for domain -> provider resolution."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.interfaces.storage import StorageInterface, StorageLocation
from kait_os_main.core.storage.registry import StorageProviderRegistry
from kait_os_main.core.storage.uri import StorageUri


class StorageRouter:
    def __init__(
        self,
        locations: list[StorageLocation],
        *,
        registry: StorageProviderRegistry | None = None,
        context: dict[str, Any] | None = None,
        audit_hook: Any | None = None,
    ) -> None:
        self._locations = {location.domain: location for location in locations}
        self._registry = registry or StorageProviderRegistry.get_instance()
        self._context = context or {}
        self._instances: dict[str, StorageInterface] = {}
        self._audit_hook = audit_hook

    def get_storage(self, domain: str) -> StorageInterface:
        if domain in self._instances:
            storage = self._instances[domain]
            if self._audit_hook:
                return AuditedStorage(storage, domain, self._audit_hook)
            return storage

        location = self._locations.get(domain)
        if location is None:
            raise KeyError(f"Unknown storage domain: {domain}")

        provider = self._registry.get(location.provider)
        if provider is None:
            raise KeyError(f"Unknown storage provider: {location.provider}")
        storage = provider.create(location, context=self._context)
        self._instances[domain] = storage
        
        if self._audit_hook:
            return AuditedStorage(storage, domain, self._audit_hook)
        return storage

    def resolve_uri(self, uri: StorageUri | str) -> tuple[StorageInterface, str]:
        if isinstance(uri, str):
            uri = StorageUri.parse(uri)
        storage = self.get_storage(uri.domain)
        return storage, uri.key


class AuditedStorage:
    """Proxy for StorageInterface that reports operations to an audit hook."""
    def __init__(self, storage: StorageInterface, domain: str, hook: Any) -> None:
        self._storage = storage
        self._domain = domain
        self._hook = hook
        
        # LocalStorage root access support (for WALWriter sync mode)
        self._root = getattr(storage, "_root", None)

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._storage, name)
        if callable(attr):
            def audited_method(*args, **kwargs):
                if name in ("open_write", "write_bytes", "delete"):
                    self._hook(self._domain, name, args, kwargs)
                return attr(*args, **kwargs)
            return audited_method
        return attr
