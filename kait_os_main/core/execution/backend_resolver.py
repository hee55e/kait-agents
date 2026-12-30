"""
Execution Backend Resolver

Single source of truth for deciding whether execution should run
in-process (local) or via arq/redis workers.
"""

from __future__ import annotations

import logging
import os

from kait_os_main.core.common.enums import ExecutionBackend
from kait_os_main.core.permissions.capability_profile import get_active_capability_profile

logger = logging.getLogger(__name__)

_BACKEND_ALIASES: dict[str, ExecutionBackend] = {
    "arq": ExecutionBackend.ARQ,
    "redis": ExecutionBackend.ARQ,
    "worker": ExecutionBackend.ARQ,
    "local": ExecutionBackend.LOCAL,
    "inprocess": ExecutionBackend.LOCAL,
    "in-process": ExecutionBackend.LOCAL,
    "in_process": ExecutionBackend.LOCAL,
}


def _normalize_backend(value: str | None) -> ExecutionBackend | None:
    if not value:
        return None
    return _BACKEND_ALIASES.get(value.strip().lower())


def resolve_execution_backend() -> ExecutionBackend:
    """
    Resolve execution backend in a consistent order:
    1) KAIT_EXECUTION_BACKEND env (explicit)
    2) Config.EXECUTION_BACKEND (optional)
    3) Runtime capability profile (client_local => local)
    4) Fallback to ARQ
    """
    env_backend = _normalize_backend(os.getenv("KAIT_EXECUTION_BACKEND"))
    if env_backend is not None:
        return env_backend

    try:
        from kait_os_main.core.config import Config

        config_backend = _normalize_backend(getattr(Config, "EXECUTION_BACKEND", None))
        if config_backend is not None:
            return config_backend
    except Exception as exc:
        logger.debug("[ExecutionBackend] Config lookup failed: %s", exc)

    try:
        profile = get_active_capability_profile()
        if profile.name == "client_local":
            return ExecutionBackend.LOCAL
    except Exception as exc:
        logger.debug("[ExecutionBackend] Profile lookup failed: %s", exc)

    return ExecutionBackend.ARQ


def is_arq_backend() -> bool:
    return resolve_execution_backend() == ExecutionBackend.ARQ
