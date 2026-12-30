"""
Dynamic bundled imports for frozen builds.

- PyInstaller/Nuitka가 놓치기 쉬운 동적 로딩 모듈을
  client_profile.resolved.json 기반으로 안전하게 로드한다.
- 개발 모드에서는 동작하지 않는다 (배포형 PyInstaller/Nuitka 전용).
"""

from __future__ import annotations

import importlib
import json
import logging
from pathlib import Path

from kait_os_main.core.system.path_provider import is_packaged_runtime

logger = logging.getLogger(__name__)

PROFILE_FILENAME = "client_profile.resolved.json"


def _load_module_list() -> list[str]:
    if not is_packaged_runtime():
        return []

    try:
        profile_path = Path(__file__).with_name(PROFILE_FILENAME)
        if not profile_path.exists():
            return []
        payload = json.loads(profile_path.read_text(encoding="utf-8"))
        modules = payload.get("module_imports") or payload.get("modules") or []
        if not isinstance(modules, list):
            return []
        return [m for m in modules if isinstance(m, str) and m]
    except Exception as exc:
        logger.debug("[bundled_imports] failed to load profile: %s", exc)
        return []


def _import_modules(modules: list[str]) -> None:
    for name in modules:
        try:
            importlib.import_module(name)
        except Exception as exc:
            logger.debug("[bundled_imports] import skipped: %s (%s)", name, exc)


_import_modules(_load_module_list())
