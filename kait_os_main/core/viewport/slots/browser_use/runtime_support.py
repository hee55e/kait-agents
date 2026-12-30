from __future__ import annotations

import logging
from pathlib import Path
from types import ModuleType
from typing import Any

from kait_os_main.core.runtime import service_ports


def _browser_use_source_api() -> Any:
    return service_ports.get_browser_use_source_api()


def _browser_runtime_artifacts_api() -> Any:
    return service_ports.get_browser_runtime_artifacts_api()


def _browser_runtime_artifact_symbol(symbol_name: str) -> Any:
    return getattr(_browser_runtime_artifacts_api(), symbol_name)


def _clear_browser_runtime_artifact_cache(symbol_name: str) -> None:
    cache_clear = getattr(_browser_runtime_artifact_symbol(symbol_name), "cache_clear", None)
    if callable(cache_clear):
        cache_clear()


def _browser_snapshot_api() -> Any:
    return service_ports.get_browser_snapshot_api()


def configure_browser_dependency_logging(level: int = logging.WARNING) -> None:
    return _browser_use_source_api().configure_browser_dependency_logging(level)


def ensure_browser_use_source() -> Path:
    return _browser_use_source_api().ensure_browser_use_source()


def import_browser_use_module(module_name: str) -> ModuleType:
    return _browser_use_source_api().import_browser_use_module(module_name)


def _files_root() -> Path:
    return _browser_runtime_artifacts_api()._files_root()


def _safe_session_id(session_id: str) -> str:
    return _browser_runtime_artifacts_api()._safe_session_id(session_id)


def _screenshot_root() -> Path:
    return _browser_runtime_artifacts_api()._screenshot_root()


def _session_screenshot_dir(session_id: str) -> Path:
    return _browser_runtime_artifacts_api()._session_screenshot_dir(session_id)


def _clear_files_root_cache() -> None:
    _clear_browser_runtime_artifact_cache("_files_root")


def _clear_screenshot_root_cache() -> None:
    _clear_browser_runtime_artifact_cache("_screenshot_root")


def _clear_session_screenshot_dir_cache() -> None:
    _clear_browser_runtime_artifact_cache("_session_screenshot_dir")


_files_root.cache_clear = _clear_files_root_cache  # type: ignore[attr-defined]
_screenshot_root.cache_clear = _clear_screenshot_root_cache  # type: ignore[attr-defined]
_session_screenshot_dir.cache_clear = _clear_session_screenshot_dir_cache  # type: ignore[attr-defined]


def materialize_browser_page_overview_bytes(**kwargs: Any) -> dict[str, Any]:
    return _browser_runtime_artifacts_api().materialize_browser_page_overview_bytes(**kwargs)


def materialize_browser_screenshot_base64(**kwargs: Any) -> dict[str, Any]:
    return _browser_runtime_artifacts_api().materialize_browser_screenshot_base64(**kwargs)


def materialize_browser_screenshot_bytes(**kwargs: Any) -> dict[str, Any]:
    return _browser_runtime_artifacts_api().materialize_browser_screenshot_bytes(**kwargs)


def build_browser_viewport_metrics_script() -> str:
    return _browser_snapshot_api().build_browser_viewport_metrics_script()
