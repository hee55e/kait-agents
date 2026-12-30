"""
FileSystem Factory (DI boundary)

Selects the active FileSystemInterface implementation based on runtime profile,
or an explicit override set by entrypoints (platform wiring).
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

from kait_os_main.core.interfaces.filesystem import FileSystemInterface
from kait_os_main.core.permissions.capability_profile import (
    PROFILE_CLOUD_STRICT,
    get_active_capability_profile,
)

_FILESYSTEM_PROVIDER_OVERRIDE: Callable[..., FileSystemInterface] | None = None


def _signature_allows_call(signature: inspect.Signature, *args: Any, **kwargs: Any) -> bool:
    try:
        signature.bind(*args, **kwargs)
        return True
    except TypeError:
        return False


def set_filesystem_provider_override(provider: Callable[..., FileSystemInterface]) -> None:
    global _FILESYSTEM_PROVIDER_OVERRIDE
    _FILESYSTEM_PROVIDER_OVERRIDE = provider


def clear_filesystem_provider_override() -> None:
    global _FILESYSTEM_PROVIDER_OVERRIDE
    _FILESYSTEM_PROVIDER_OVERRIDE = None


def get_filesystem(context: dict[str, Any] | None = None) -> FileSystemInterface:
    if _FILESYSTEM_PROVIDER_OVERRIDE is not None:
        provider = _FILESYSTEM_PROVIDER_OVERRIDE
        try:
            provider_signature = inspect.signature(provider)
        except (TypeError, ValueError):
            # Keep backward compatibility for unusual callables that are not inspectable.
            try:
                return provider(context=context)
            except TypeError:
                try:
                    return provider(context)
                except TypeError:
                    return provider()

        if _signature_allows_call(provider_signature, context=context):
            return provider(context=context)
        if _signature_allows_call(provider_signature, context):
            return provider(context)
        if _signature_allows_call(provider_signature):
            return provider()
        raise TypeError(
            "Filesystem provider override must accept either `context` argument or no arguments."
        )

    profile = get_active_capability_profile()
    if profile.name == PROFILE_CLOUD_STRICT:
        from kait_os_main.platforms.cloud.implementations.restricted_filesystem import RestrictedFileSystem

        return RestrictedFileSystem()

    from kait_os_main.platforms.client.implementations.local_filesystem import LocalFileSystem

    return LocalFileSystem(context=context)
