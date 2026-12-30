"""
Environment bootstrap (single source of truth).

- Loads environment files once, early, and idempotently.
- Applies package defaults before repo-root overrides without replacing explicit
  process environment values.
"""

from __future__ import annotations

from collections.abc import MutableMapping, Sequence
import os
from pathlib import Path
from typing import Optional

from dotenv import dotenv_values


_ENV_LOADED = False


def resolve_env_paths() -> tuple[Path, ...]:
    """Return existing env files from lowest to highest file precedence."""

    # Avoid importing services/core packages here.
    # bootstrap must stay dependency-light to prevent import cycles during app startup.
    package_root = Path(__file__).resolve().parents[1]
    package_env = package_root / ".env"
    repo_root_env = package_root.parent / ".env"
    return tuple(path for path in (package_env, repo_root_env) if path.exists())


def resolve_env_path() -> Optional[Path]:
    """
    Resolve the highest-precedence .env path for compatibility callers:
    1) repo root (.env next to project root)
    2) package root (kait_os_main/.env)
    """
    env_paths = resolve_env_paths()
    return env_paths[-1] if env_paths else None


def _apply_env_layers(
    env_paths: Sequence[Path],
    *,
    environment: MutableMapping[str, str] | None = None,
) -> bool:
    """Apply env files in order while preserving explicit process values."""

    target = os.environ if environment is None else environment
    protected_keys = {key for key, value in target.items() if value != ""}
    loaded = False

    for env_path in env_paths:
        if not env_path.exists():
            continue
        for key, value in dotenv_values(env_path).items():
            if value is None or key in protected_keys:
                continue
            target[key] = value
        loaded = True

    return loaded


def load_env() -> bool:
    """
    Load .env only once.

    Returns:
        bool: True if a .env was loaded, False otherwise.
    """
    global _ENV_LOADED
    if _ENV_LOADED:
        return False

    loaded = _apply_env_layers(resolve_env_paths())
    # Mark as loaded even when no file exists to avoid repeated filesystem checks.
    _ENV_LOADED = True
    return loaded
