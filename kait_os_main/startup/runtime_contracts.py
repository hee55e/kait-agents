from __future__ import annotations

from pathlib import Path
from typing import Final


APP_NAME: Final = "KAIT AI OS"
APP_VERSION: Final = "1.0.0"
APP_VERSION_LABEL: Final = f"{APP_NAME} v{APP_VERSION} - MCP Master Pipeline Enabled"


def get_frontend_build_candidates() -> tuple[Path, ...]:
    """Frontend build candidates in startup resolution order."""
    from kait_os_main.services.system.app_paths import (
        get_app_data_root,
        get_bundle_root,
        get_package_root,
    )

    import os

    candidates: list[Path] = []

    explicit = os.getenv("KAIT_FRONTEND_DIST")
    if explicit:
        candidates.append(Path(explicit))

    candidates.append(get_app_data_root() / "kait_studio" / "dist")
    candidates.append(get_bundle_root() / "kait_studio" / "dist")
    candidates.append(get_package_root() / "kait_studio" / "dist")

    return tuple(candidates)


def resolve_frontend_build_dir(*, require_index_html: bool = False) -> Path | None:
    """Resolve first available frontend build directory."""
    for candidate in get_frontend_build_candidates():
        if not candidate.exists() or not candidate.is_dir():
            continue
        if require_index_html and not (candidate / "index.html").is_file():
            continue
        return candidate
    return None
