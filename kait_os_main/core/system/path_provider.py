from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Callable, Protocol


def _ensure_env_loaded() -> None:
    try:
        from kait_os_main.config.bootstrap import load_env

        load_env()
    except Exception:
        # bootstrap must remain best-effort here; path helpers are used in low-level startup flows.
        return


def is_packaged_runtime() -> bool:
    """Recognize deployable builds, not accelerated/extension compilation.

    Nuitka supplies module-local __compiled__.standalone, not sys.frozen.
    Keep PyInstaller support without mutating interpreter-wide flags.
    """
    return bool(
        getattr(sys, "frozen", False)
        or getattr(globals().get("__compiled__"), "standalone", False)
    )


class PathProviderPort(Protocol):
    def get_package_root(self) -> Path: ...
    def get_bundle_root(self) -> Path: ...
    def get_app_data_root(self) -> Path: ...
    def get_user_storage_root(self) -> Path: ...
    def get_temp_root(self) -> Path: ...


class _DefaultPathProvider:
    def get_package_root(self) -> Path:
        # this file is in kait_os_main/core/system/path_provider.py
        # Use absolute() instead of resolve() to avoid unnecessary filesystem
        # realpath/stat work in hot async/runtime paths.
        return Path(__file__).absolute().parents[2]

    def get_bundle_root(self) -> Path:
        if getattr(globals().get("__compiled__"), "standalone", False):
            # Nuitka __file__ follows the extracted data, including in onefile mode.
            return self.get_package_root().parent
        if getattr(sys, "frozen", False):
            meipass = getattr(sys, "_MEIPASS", None)
            if meipass:
                return Path(meipass).absolute()
            return Path(sys.executable).absolute().parent
        return Path(os.getcwd())

    def peek_app_data_root(self) -> Path:
        _ensure_env_loaded()
        override = os.getenv("KAIT_DATA_DIR")
        if override:
            return Path(override).expanduser().resolve()
        local_app_data = os.getenv("LOCALAPPDATA")
        return Path(local_app_data) / "KAIT" if local_app_data else Path.home() / ".kait"

    def get_app_data_root(self) -> Path:
        root = self.peek_app_data_root()
        root.mkdir(parents=True, exist_ok=True)
        return root

    def get_user_storage_root(self) -> Path:
        _ensure_env_loaded()
        override = os.getenv("KAIT_USER_STORAGE_PATH")
        if override:
            return Path(override).expanduser().resolve()
        return self.get_app_data_root() / "storage"

    def get_temp_root(self) -> Path:
        return Path(tempfile.gettempdir())


_provider: Callable[[], PathProviderPort] | None = None


def set_path_provider(provider: Callable[[], PathProviderPort] | None) -> None:
    global _provider
    _provider = provider


def _get_provider() -> PathProviderPort:
    if _provider is not None:
        return _provider()
    return _DefaultPathProvider()


def get_package_root() -> Path:
    return _get_provider().get_package_root()


def get_bundle_root() -> Path:
    return _get_provider().get_bundle_root()


def get_app_data_root() -> Path:
    return _get_provider().get_app_data_root()


def peek_app_data_root() -> Path | None:
    """Location only. Never call a legacy provider's potentially creating getter."""
    peek = getattr(_get_provider(), 'peek_app_data_root', None)
    return peek() if callable(peek) else None


def get_runtime_data_root() -> Path:
    """Return the single app-data root for source and packaged runtimes."""
    return get_app_data_root()


def get_user_storage_root() -> Path:
    return _get_provider().get_user_storage_root()


def get_temp_root() -> Path:
    return _get_provider().get_temp_root()
