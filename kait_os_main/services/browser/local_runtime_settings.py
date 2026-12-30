"""Machine-level settings of the browser runtimes KAIT launches on the owner's computer.

Studio's browser panel (native-browser connector, Settings tab) shows two facts that belong to
the machine rather than to the tool policy in ``BROWSER_CONFIG``:

* **Which binary the isolated runtime launches.** The owner can pick one (automatic, Microsoft
  Edge, or a path). The pick is the owner's user env ``KAIT_BROWSER_ISOLATED_EXECUTABLE`` - the
  same key an operator can set in the backend process env - layered over the process value, the
  way ``ASSETS_EXTERNAL_URL`` is. There is one resolution: the launch
  (``BrowserUseViewportSession``) and the availability read-model
  (``GET /viewport/browser/runtimes``) both apply :func:`isolated_executable_environ` to
  ``browser_executable.describe_isolated_browser_executable``, so the row shows the binary the
  next launch uses.
* **Where downloads land.** Read-only: :func:`browser_downloads_root` is the folder the
  Browser-Use runtimes save into (one sub-folder per session); it is never created here.

The owner's layer is honored only on ``client_local``. The binary runs on the backend host, and
on a shared server a user-chosen executable path would let one account start programs there;
there the operator's process env stays the only source and Studio shows it read-only.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from pathlib import Path
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.services.browser.browser_executable import ISOLATED_BROWSER_EXECUTABLE_ENV

logger = logging.getLogger(__name__)


def owner_browser_settings_supported() -> bool:
    """Whether this backend runs on the owner's own computer (the ``client_local`` profile)."""
    from kait_os_main.core.permissions.capability_profile import PROFILE_CLIENT_LOCAL, get_active_capability_profile

    return get_active_capability_profile().name == PROFILE_CLIENT_LOCAL


def _normalized(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _as_uuid(value: object) -> UUID | None:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


async def load_owner_isolated_executable(*, db: AsyncSession, user_id: UUID) -> str | None:
    """The owner's saved isolated binary, or None (nothing saved, or this backend does not honor it).

    A store that cannot be read raises: the caller decides whether to refuse or degrade.
    """
    if not owner_browser_settings_supported():
        return None
    from kait_os_main.services.system.user_env_service import get_user_env_service

    raw = await get_user_env_service().get_env(db=db, user_id=user_id, key=ISOLATED_BROWSER_EXECUTABLE_ENV)
    return _normalized(raw)


async def load_owner_isolated_executable_for_launch(user_id: object) -> str | None:
    """The same value for a session launch, which has no request DB session and opens its own.

    A failed read must not fail the launch; it keeps the process setting and says so in the log.
    """
    if not owner_browser_settings_supported():
        return None
    owner = _as_uuid(user_id)
    if owner is None:
        return None
    from kait_os_main.db_models import database as database_module

    try:
        async with database_module.AsyncSessionLocal() as db:
            return await load_owner_isolated_executable(db=db, user_id=owner)
    except Exception:
        logger.warning(
            "[BrowserExecutable] The owner's %s could not be read (user=%s); launching with the process setting",
            ISOLATED_BROWSER_EXECUTABLE_ENV,
            str(owner)[:8],
            exc_info=True,
        )
        return None


def isolated_executable_environ(owner_value: str | None, *, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment the isolated binary is resolved from: the process env, owner's pick on top."""
    resolved = dict(os.environ if environ is None else environ)
    value = _normalized(owner_value)
    if value is not None:
        resolved[ISOLATED_BROWSER_EXECUTABLE_ENV] = value
    return resolved


def browser_downloads_root() -> Path:
    """The folder Browser-Use runtimes save downloads into (a sub-folder per session). Never created here."""
    from kait_os_main.core.config import Config

    return Path(Config.FILES_DIR).resolve() / "browser" / "downloads"


__all__ = [
    "browser_downloads_root",
    "isolated_executable_environ",
    "load_owner_isolated_executable",
    "load_owner_isolated_executable_for_launch",
    "owner_browser_settings_supported",
]
