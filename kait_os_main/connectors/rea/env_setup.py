"""Optional REA provider settings from canonical user environment only.

The existing MCP env-default hook puts these explicit values into both discovery
and stored execution config before local-process review. No system environment
fallback, directory autodiscovery, global mutation or provider installation.
"""
from __future__ import annotations

from pathlib import Path
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.services.system.user_env_service import UserEnvService


async def get_env_defaults(user_id: UUID, db: AsyncSession) -> dict[str, str]:
    result: dict[str, str] = {}
    for key in ('GHIDRA_INSTALL_DIR', 'JAVA_HOME'):
        value = await UserEnvService.get_env(db, user_id, key)
        if value is None or not str(value).strip():
            continue
        path = str(value).strip()
        if not Path(path).is_absolute() or '\x00' in path or '${' in path:
            raise ValueError(f'{key} must be an explicit absolute provider directory')
        result[key] = path
    return result
