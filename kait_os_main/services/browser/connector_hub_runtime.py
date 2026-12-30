"""The browser connector hub's lifetime in this process (``user_chrome_relay/hub.py``).

One hub per KAIT installation, in the API process that owns the viewport control plane: arq
workers never run it (they do not run the app lifespan). :func:`ensure_connector_hub` is lazy and
idempotent - the pairing API, the availability read-model and ``connect_user_chrome`` all call it,
and the deferred startup stage calls it through :func:`start_connector_hub_if_paired` (only when
this installation already has pairings to reconnect: a KAIT that was never paired opens no port
and writes no endpoint file). A hub that cannot start is reported as
``browser_user_chrome_unavailable`` with ``reason=hub_unavailable``; it never fails the caller's
own startup. :func:`shutdown_connector_hub` closes every control connection with 1001 so the
browsers keep their KAIT windows (resting) and reconnect when KAIT comes back.

Where the hub cannot run, :func:`connector_hub_unsupported_reason` says why, and nothing starts:
``cloud_strict`` (the backend is not on the owner's computer) or ``multi_process_backend`` (several
API processes would each bind a hub and fight over one endpoint file; KAIT keeps Windows and the
client profiles single-process, ``startup/server_launch.py``).

Also here: this installation's id (trusts are bound to it) and the policy question the hub asks
before each offer and every 20 seconds (the tool gate's own answer, never a second policy owner).
"""

from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from pathlib import Path

from kait_os_main.services.browser.user_chrome_relay import ConnectorHub, HubConfig, TrustStore
from kait_os_main.services.browser.user_chrome_relay.connector_crypto import is_identifier
from kait_os_main.services.browser.user_chrome_relay.endpoint_file import (
    INSTALL_ID_FILENAME,
    endpoints_directory,
    load_or_create_install_id,
)
from kait_os_main.services.browser.user_chrome_relay.trust_store import TrustStoreUnavailableError

logger = logging.getLogger(__name__)

_HUB: ConnectorHub | None = None
_HUB_LOOP: asyncio.AbstractEventLoop | None = None
_HUB_LOCK: asyncio.Lock | None = None

HUB_UNSUPPORTED_CLOUD_STRICT = "cloud_strict"
HUB_UNSUPPORTED_MULTI_PROCESS = "multi_process_backend"
HUB_UNAVAILABLE = "hub_unavailable"

# What the deferred startup stage did (``startup_results["browser_connector_hub"]["status"]``).
HUB_STARTUP_STARTED = "started"
HUB_STARTUP_NOT_PAIRED = "not_paired"
HUB_STARTUP_TRUST_STORE_UNAVAILABLE = "trust_store_unavailable"


class ConnectorHubUnavailableError(RuntimeError):
    """The hub cannot run here (``cloud_strict``, ``multi_process_backend``) or could not start
    (``hub_unavailable``)."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _multi_process_api() -> bool:
    """Several uvicorn API processes: each would run its own hub (Windows is always one process)."""
    if sys.platform == "win32":
        return False
    from kait_os_main.core.config import Config

    try:
        workers = int(getattr(Config, "WORKERS", 1) or 1)
    except (TypeError, ValueError):
        workers = 1
    return workers > 1


def connector_hub_unsupported_reason() -> str | None:
    """Why this process may not run the hub, or None when it may."""
    from kait_os_main.services.browser.user_chrome import user_chrome_supported

    if not user_chrome_supported():
        return HUB_UNSUPPORTED_CLOUD_STRICT
    if _multi_process_api():
        return HUB_UNSUPPORTED_MULTI_PROCESS
    return None


def _install_id_directory() -> Path:
    from kait_os_main.core.system.path_provider import get_app_data_root

    return get_app_data_root() / "browser_connector"


def connector_install_id() -> str:
    """This KAIT installation's id (``<app data>/browser_connector/install_id``), created once."""
    return load_or_create_install_id(_install_id_directory())


def existing_connector_install_id() -> str | None:
    """The installation's id if it was ever created (read-only: never creates one)."""
    try:
        value = (_install_id_directory() / INSTALL_ID_FILENAME).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return value if is_identifier(value) else None


async def user_chrome_policy_allows(user_id: str) -> bool:
    """What the tool gate would answer for ``browser.open(runtime='user_chrome')`` for this account.

    Raises when the policy cannot be read (the hub then refuses new offers and keeps live ones).
    """
    from kait_os_main.db_models import database as database_module
    from kait_os_main.services.system.config_provider import browser_allowed_runtimes_denial, load_browser_config

    owner = uuid.UUID(str(user_id))
    async with database_module.AsyncSessionLocal() as db:
        config = await load_browser_config({"db": db, "user_id": owner})
    if not config.enabled:
        return False
    return browser_allowed_runtimes_denial(list(config.allowed_runtimes), "open", {"runtime": "user_chrome"}) is None


async def account_hint_for_user(user_id: str) -> str:
    """"ks***": which KAIT account a browser is paired with, without showing the address."""
    try:
        from sqlalchemy import select

        from kait_os_main.db_models import database as database_module
        from kait_os_main.db_models.user import User

        async with database_module.AsyncSessionLocal() as db:
            result = await db.execute(select(User.email).where(User.user_id == uuid.UUID(user_id)))
            email = result.scalar_one_or_none()
    except Exception:
        logger.debug("Account hint for a browser pairing could not be read", exc_info=True)
        return ""
    if not isinstance(email, str) or not email:
        return ""
    return f"{email.split('@', 1)[0][:2]}***"


def get_connector_hub() -> ConnectorHub | None:
    """The running hub of this process, or None (not started yet, or started on another loop)."""
    if _HUB is None or not _HUB.running:
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return _HUB
    return _HUB if _HUB_LOOP is loop else None


async def ensure_connector_hub(*, store: TrustStore | None = None) -> ConnectorHub:
    """Start this process's hub if needed (idempotent)."""
    global _HUB, _HUB_LOOP, _HUB_LOCK
    from kait_os_main.services.browser.user_chrome import all_browser_connector_extension_ids

    unsupported = connector_hub_unsupported_reason()
    if unsupported == HUB_UNSUPPORTED_CLOUD_STRICT:
        raise ConnectorHubUnavailableError(
            unsupported, "The owner's browser can only be connected when KAIT runs on the owner's computer"
        )
    if unsupported is not None:
        raise ConnectorHubUnavailableError(
            unsupported, "The owner's browser can only be connected from a single-process KAIT backend"
        )
    running = get_connector_hub()
    if running is not None:
        return running
    loop = asyncio.get_running_loop()
    if _HUB_LOCK is None or _HUB_LOOP is not loop:
        _HUB_LOCK = asyncio.Lock()
    async with _HUB_LOCK:
        running = get_connector_hub()
        if running is not None:
            return running
        if store is None:
            from kait_os_main.services.browser.connector_trust import DatabaseTrustStore

            store = DatabaseTrustStore()
        try:
            hub = ConnectorHub(
                HubConfig(
                    install_id=connector_install_id(),
                    allowed_extension_ids=all_browser_connector_extension_ids,
                    endpoint_directory=endpoints_directory(),
                ),
                store,
                policy_allows=user_chrome_policy_allows,
            )
            await hub.start()
        except (OSError, RuntimeError) as exc:
            logger.warning("The browser connector hub could not start", exc_info=True)
            raise ConnectorHubUnavailableError(HUB_UNAVAILABLE, "The browser connector could not start in KAIT") from exc
        _HUB, _HUB_LOOP = hub, loop
        return hub


async def start_connector_hub_if_paired(*, store: TrustStore | None = None) -> str:
    """Deferred startup: bring the hub up when this installation has pairings to reconnect.

    Returns what happened (``started``, ``not_paired``, ``trust_store_unavailable``); raises
    :class:`ConnectorHubUnavailableError` when the hub may not or could not run. Never creates the
    installation id: a KAIT that was never paired opens no port and writes no endpoint file here
    (the first [Connect] starts the hub lazily). Revoked tombstones count as pairings: their
    browsers must still hear the revocation.
    """
    unsupported = connector_hub_unsupported_reason()
    if unsupported is not None:
        raise ConnectorHubUnavailableError(unsupported, "The browser connector hub does not run in this backend")
    install_id = existing_connector_install_id()
    if install_id is None:
        return HUB_STARTUP_NOT_PAIRED
    if store is None:
        from kait_os_main.services.browser.connector_trust import DatabaseTrustStore

        store = DatabaseTrustStore()
    try:
        records = await store.list_for_install(install_id)
    except TrustStoreUnavailableError:
        return HUB_STARTUP_TRUST_STORE_UNAVAILABLE
    if not records:
        return HUB_STARTUP_NOT_PAIRED
    await ensure_connector_hub(store=store)
    return HUB_STARTUP_STARTED


async def shutdown_connector_hub() -> None:
    """KAIT is stopping: connected browsers hear 1001 and keep their KAIT windows (resting)."""
    global _HUB, _HUB_LOOP
    hub, _HUB, _HUB_LOOP = _HUB, None, None
    if hub is not None:
        await hub.close()


__all__ = [
    "HUB_STARTUP_NOT_PAIRED",
    "HUB_STARTUP_STARTED",
    "HUB_STARTUP_TRUST_STORE_UNAVAILABLE",
    "HUB_UNAVAILABLE",
    "HUB_UNSUPPORTED_CLOUD_STRICT",
    "HUB_UNSUPPORTED_MULTI_PROCESS",
    "ConnectorHubUnavailableError",
    "account_hint_for_user",
    "connector_hub_unsupported_reason",
    "connector_install_id",
    "ensure_connector_hub",
    "existing_connector_install_id",
    "get_connector_hub",
    "shutdown_connector_hub",
    "start_connector_hub_if_paired",
    "user_chrome_policy_allows",
]
