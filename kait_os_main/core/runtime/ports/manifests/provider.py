from __future__ import annotations

import importlib
from threading import RLock
from typing import Any

from .base import BaseRuntimePortProvider


class ImportSymbolProvider(BaseRuntimePortProvider):
    """Manifest-driven runtime port provider that lazily resolves target symbol."""

    def __init__(self, manifest: dict[str, Any]) -> None:
        self._manifest = dict(manifest)
        self._target_module = str(manifest.get("target_module") or "").strip()
        self._target_symbol = str(manifest.get("target_symbol") or "").strip()
        self._invoke = bool(manifest.get("invoke", True))
        self._lock = RLock()
        self._resolved_symbol: Any | None = None

    def _resolve_symbol(self) -> Any:
        if self._resolved_symbol is not None:
            return self._resolved_symbol

        with self._lock:
            if self._resolved_symbol is None:
                if not self._target_module or not self._target_symbol:
                    raise ValueError("Runtime port manifest must define target_module and target_symbol")
                module = importlib.import_module(self._target_module)
                self._resolved_symbol = getattr(module, self._target_symbol)
        return self._resolved_symbol

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        symbol = self._resolve_symbol()
        if self._invoke:
            return symbol(*args, **kwargs)
        return symbol
