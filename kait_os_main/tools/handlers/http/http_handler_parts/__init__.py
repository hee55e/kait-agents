"""Internal implementation facade for HTTP handler parts."""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORT_MAP: dict[str, tuple[str, str]] = {
    "HTTPTemplateMixin": ("core.template", "HTTPTemplateMixin"),
    "HTTPRequestBuildingMixin": ("execution.request", "HTTPRequestBuildingMixin"),
    "HTTPLongRunningOperationMixin": ("execution.lro", "HTTPLongRunningOperationMixin"),
}

__all__ = [
    "HTTPTemplateMixin",
    "HTTPRequestBuildingMixin",
    "HTTPLongRunningOperationMixin",
]


def __getattr__(name: str) -> Any:
    if name not in _EXPORT_MAP:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    module_rel, attr = _EXPORT_MAP[name]
    module = import_module(f"{__name__}.{module_rel}")
    value = getattr(module, attr)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(list(globals().keys()) + __all__)
