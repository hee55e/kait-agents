"""Browser runtime availability for Studio's browser connector rows.

Endpoint:
- GET /viewport/browser/runtimes - per runtime (visible / isolated / user_chrome): whether the
  owner's BROWSER_CONFIG allows it and whether this machine can run it.

Read-only. Policy comes from the config provider (``load_browser_config``), the owner's pick of
the isolated binary from their user env (``local_runtime_settings.py``; Studio writes it through
the user-env API), machine facts from ``services/browser/runtime_availability.py``. Nothing here
launches a browser, attempts a pairing, or writes anything; profile reads are bounded and run
off the event loop.

Schema 2 (2026-09-24): the ``user_chrome`` row carries ``connection`` - the connector hub's honest
answer for this account (``user_chrome.user_chrome_connection_status``). Asking it may start the
hub of an installation that was paired before (idempotent, the same lazy start the pairing API
and the AI's open use); it never opens a browser or a page.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.routers.viewport.session import get_current_user_id
from kait_os_main.services.browser.local_runtime_settings import load_owner_isolated_executable
from kait_os_main.services.browser.runtime_availability import build_browser_runtime_availability
from kait_os_main.services.browser.user_chrome import user_chrome_connection_status
from kait_os_main.services.system.config_provider import load_browser_config

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/viewport/browser")

# The connector hub's answer for the signed-in account (tests replace it).
load_user_chrome_connection = user_chrome_connection_status


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BrowserProfileExtension(_StrictModel):
    directory: str
    extension_installed: bool
    extension_enabled: bool | None
    install_kind: Literal["store", "unpacked", "other"] | None


class UserBrowserAvailability(_StrictModel):
    family: Literal["chrome", "edge"]
    display_name: str
    browser_installed: bool
    executable: str | None
    connect_supported: bool
    extension_state: Literal["installed", "unknown", "browser_missing"]
    extension_enabled: bool | None
    profiles: list[BrowserProfileExtension]
    profiles_truncated: bool


class BrowserConnectorExtensionInfo(_StrictModel):
    ids: list[str]
    connect_id: str
    directory: str | None


class BrowserConnectorHostInfo(_StrictModel):
    """The native messaging helper that lets the browser find KAIT again after a restart."""

    supported: bool
    registered: bool | None
    healthy: bool | None
    version: str | None
    checked_at: str | None


ConnectionState = Literal[
    "connected",
    "paused_by_owner",
    "reload_required",
    "waiting_extension",
    "waiting_browser_closed",
    "no_trust",
    "trust_store_unavailable",
    "hub_unavailable",
    "unsupported",
]


class BrowserConnectorTrustInfo(_StrictModel):
    """One browser profile the owner approved once (display-safe: no key, ticket or token)."""

    trust_id: str
    browser_family: Literal["chrome", "edge"]
    browser_product: str
    profile_directory: str | None
    status: Literal["active", "revoke_pending_delivery"]
    state: Literal["connected", "paused_by_owner", "reload_required", "waiting_extension", "waiting_browser_closed"] | None
    reason: Literal["host_unregistered", "host_unhealthy", "profile_or_extension_not_responding"] | None
    connected: bool
    paused: bool | None
    capabilities_ok: bool | None
    auto_reconnect: bool | None
    #: Why (``user_chrome_status``): the helper answered, did not answer, is not registered, is
    #: broken (manifest, copy or self test), the platform has no helper, or not confirmed yet.
    #: The status block always sets it; None only from a producer older than the helper.
    auto_reconnect_reason: (
        Literal[
            "helper_answering",
            "helper_not_answering",
            "helper_not_registered",
            "helper_broken",
            "unsupported_platform",
            "not_confirmed",
        ]
        | None
    ) = None
    default: bool
    sessions: int
    created_at: str | None
    last_auth_at: str | None
    extension_version: str


class BrowsersRunning(_StrictModel):
    chrome: bool | None
    edge: bool | None


class UserChromeConnectionInfo(_StrictModel):
    state: ConnectionState
    reason: str | None
    host: BrowserConnectorHostInfo
    trusts: list[BrowserConnectorTrustInfo]
    browsers_running: BrowsersRunning


class BrowserRuntimeAvailability(_StrictModel):
    runtime: Literal["visible", "isolated", "user_chrome"]
    policy_allowed: bool
    policy_reason: str | None
    available: bool | None
    reason: str | None
    executable: str | None
    executable_source: Literal["explicit_env", "chrome", "playwright_chromium", "browser_use_discovery"] | None
    configured_executable: str | None
    configured_executable_valid: bool | None
    browsers: list[UserBrowserAvailability] | None
    extension: BrowserConnectorExtensionInfo | None
    connection: UserChromeConnectionInfo | None


class IsolatedExecutableSetting(_StrictModel):
    env_key: Literal["KAIT_BROWSER_ISOLATED_EXECUTABLE"]
    owner_editable: bool
    owner_value: str | None


class BrowserDownloadsInfo(_StrictModel):
    directory: str | None
    directory_exists: bool | None
    asset_folder: str


class BrowserRuntimeAvailabilityResponse(_StrictModel):
    schema_version: Literal[2]
    connector_enabled: bool
    allowed_runtimes: list[str]
    runtimes: list[BrowserRuntimeAvailability]
    isolated_executable_setting: IsolatedExecutableSetting
    downloads: BrowserDownloadsInfo


@router.get("/runtimes", response_model=BrowserRuntimeAvailabilityResponse)
async def get_browser_runtime_availability(
    response: Response,
    user_id: UUID = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> BrowserRuntimeAvailabilityResponse:
    """Per-runtime policy and machine availability; ``available`` is null when it cannot be verified."""
    try:
        config = await load_browser_config({"db": db, "user_id": user_id})
        # The isolated row must show the binary the next launch uses, the owner's pick included.
        owner_isolated_executable = await load_owner_isolated_executable(db=db, user_id=user_id)
    except Exception as exc:
        # Without the owner's settings there is no honest policy_allowed or isolated row to report.
        logger.warning("[BrowserRuntimes] Browser settings could not be resolved (user=%s)", str(user_id)[:8], exc_info=True)
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": "browser_policy_unavailable",
                "message": "The browser connector settings could not be read; availability was not reported.",
            },
        ) from exc
    try:
        connection = await load_user_chrome_connection(user_id)
    except Exception:
        # Unknown is reported as unknown (null), never as "not connected".
        logger.warning("[BrowserRuntimes] The browser connector state could not be read (user=%s)", str(user_id)[:8], exc_info=True)
        connection = None
    payload = await asyncio.to_thread(
        build_browser_runtime_availability,
        config,
        owner_isolated_executable=owner_isolated_executable,
        user_chrome_connection=connection,
    )
    # Machine state changes under the page (a browser installed, an extension turned off).
    response.headers["Cache-Control"] = "no-store"
    return BrowserRuntimeAvailabilityResponse.model_validate(payload)
