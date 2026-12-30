from __future__ import annotations

from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from uuid import UUID
    from sqlalchemy.ext.asyncio import AsyncSession
    from kait_os_main.core.interfaces.filesystem import FileSystemConfig

from ._helpers import require_provider
from .keys import FILESYSTEM, FILESYSTEM_CONFIG_LOADER


def get_filesystem(context: dict[str, Any] | None = None) -> Any:
    provider = require_provider(FILESYSTEM)
    return provider(context)


async def load_filesystem_config(context: dict[str, Any] | None = None) -> Any:
    provider = require_provider(FILESYSTEM_CONFIG_LOADER)
    return await provider(context)


async def load_verified_filesystem_config(*, db: AsyncSession | None, user_id: UUID | str | None) -> FileSystemConfig:
    """Resolve authenticated user policy and surface DB verification failures."""
    return await load_filesystem_config(
        {
            "db": db,
            "user_id": user_id,
            "_strict_filesystem_policy_resolution": True,
        }
    )
