"""The honest connection state of the owner's paired browsers (the ``user_chrome`` row's ``connection``).

Standard model: the owner approves a browser profile once, and afterwards the connector extension
reconnects to KAIT by itself whenever KAIT runs. This module answers, per KAIT account, how that is
going right now - for the availability read-model, Studio's pairing rows and the connect flow:

* ``connected`` only for an authenticated control connection heard from within the hub's idle
  limit (``TrustConnectionView.connected``); installed is never connected;
* ``paused_by_owner`` / ``reload_required`` for a connected browser the owner stopped or whose
  extension must be reloaded;
* ``waiting_browser_closed`` only when every paired browser is known not to run (process list of
  this OS user); otherwise ``waiting_extension``, with why (``host_unregistered`` - no reconnect
  helper, ``host_unhealthy`` - a broken one, ``profile_or_extension_not_responding``);
* per pairing, ``auto_reconnect`` (will this browser find KAIT again by itself after KAIT
  restarts?) with ``auto_reconnect_reason``: ``helper_answering`` (the browser reported its helper
  answering), ``helper_not_answering``, ``helper_not_registered``, ``helper_broken`` (manifest,
  copy or self test), ``unsupported_platform`` or ``not_confirmed`` (registered and intact, the
  browser has not confirmed it yet);
* ``no_trust`` (nothing paired, or only revocations the browser has not heard yet),
  ``trust_store_unavailable``, ``hub_unavailable``, ``unsupported`` (cloud_strict,
  multi_process_backend).

The hub is started only for an installation that was paired before; a never-paired KAIT answers
``no_trust`` without opening a port. Nothing here is secret: no key, ticket, nonce or token.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime

from kait_os_main.services.browser.connector_host import HostRegistration, probe_host_registration
from kait_os_main.services.browser.connector_host_registration import NativeHostRegistrationResult, last_registration
from kait_os_main.services.browser.connector_hub_runtime import (
    HUB_UNSUPPORTED_CLOUD_STRICT,
    HUB_UNSUPPORTED_MULTI_PROCESS,
    ConnectorHubUnavailableError,
    connector_hub_unsupported_reason,
    ensure_connector_hub,
    existing_connector_install_id,
    get_connector_hub,
)
from kait_os_main.services.browser.user_chrome_relay import (
    ConnectorHub,
    TrustConnectionView,
    TrustStoreUnavailableError,
)
from kait_os_main.services.browser.user_chrome_relay.browsers import USER_BROWSER_FAMILIES, browser_process_running

logger = logging.getLogger(__name__)

JsonObject = dict[str, object]


def owner_account_id(user_id: object) -> str | None:
    """The KAIT account a pairing belongs to (a UUID string), or None when unknown."""
    if user_id is None:
        return None
    try:
        return str(uuid.UUID(str(user_id)))
    except (TypeError, ValueError):
        text = str(user_id).strip()
        return text or None


CONNECTION_CONNECTED = "connected"
CONNECTION_PAUSED = "paused_by_owner"
CONNECTION_RELOAD_REQUIRED = "reload_required"
CONNECTION_WAITING_EXTENSION = "waiting_extension"
CONNECTION_WAITING_BROWSER_CLOSED = "waiting_browser_closed"
CONNECTION_NO_TRUST = "no_trust"
CONNECTION_TRUST_STORE_UNAVAILABLE = "trust_store_unavailable"
CONNECTION_HUB_UNAVAILABLE = "hub_unavailable"
CONNECTION_UNSUPPORTED = "unsupported"
#: Best first: the row shows the best state any of the account's browsers is in.
CONNECTION_STATE_ORDER = (
    CONNECTION_CONNECTED,
    CONNECTION_PAUSED,
    CONNECTION_RELOAD_REQUIRED,
    CONNECTION_WAITING_EXTENSION,
    CONNECTION_WAITING_BROWSER_CLOSED,
)
# Why a paired browser that is running did not reconnect (``waiting_extension``).
WAITING_REASON_HOST_UNREGISTERED = "host_unregistered"
WAITING_REASON_HOST_UNHEALTHY = "host_unhealthy"
WAITING_REASON_NOT_RESPONDING = "profile_or_extension_not_responding"
# Why a pairing does or does not reconnect by itself after KAIT restarts (``auto_reconnect_reason``).
AUTO_RECONNECT_HELPER_ANSWERING = "helper_answering"
AUTO_RECONNECT_HELPER_NOT_ANSWERING = "helper_not_answering"
AUTO_RECONNECT_HELPER_NOT_REGISTERED = "helper_not_registered"
AUTO_RECONNECT_HELPER_BROKEN = "helper_broken"
AUTO_RECONNECT_UNSUPPORTED_PLATFORM = "unsupported_platform"
AUTO_RECONNECT_NOT_CONFIRMED = "not_confirmed"

BrowserRunningProbe = Callable[[str], "bool | None"]
HostProbe = Callable[[Iterable[str]], HostRegistration]


def _default_host_probe(families: Iterable[str]) -> HostRegistration:
    return probe_host_registration(families)


def _self_test_failed(registered: NativeHostRegistrationResult | None) -> bool:
    """This process registered the helper and the installed copy did not answer its ping."""
    return registered is not None and registered.registered and registered.self_test is False


def _host_block(
    registration: HostRegistration,
    reported: list[bool | None],
    versions: list[str | None] | None = None,
    registered: NativeHostRegistrationResult | None = None,
) -> JsonObject:
    """``healthy`` is True only on a real round trip (the extension's own ``host_ok``)."""
    if not registration.supported:
        healthy: bool | None = None
    elif (
        any(value is False for value in reported)
        or registration.registered is False
        or registration.manifest_ok is False
        or _self_test_failed(registered)
    ):
        healthy = False
    elif any(value is True for value in reported):
        healthy = True
    else:
        healthy = None
    version = next((item for item in versions or [] if item), None)
    if version is None and registered is not None and registered.registered:
        version = registered.host_version
    return {
        "supported": registration.supported,
        "registered": registration.registered,
        "healthy": healthy,
        "version": version,
        "checked_at": registration.checked_at.isoformat() if registration.checked_at is not None else None,
    }


def _auto_reconnect(
    view: TrustConnectionView,
    registration: HostRegistration,
    registered: NativeHostRegistrationResult | None = None,
) -> tuple[bool | None, str]:
    """Will this browser find KAIT again by itself after KAIT restarts (through the helper), and why."""
    if not registration.supported:
        return False, AUTO_RECONNECT_UNSUPPORTED_PLATFORM
    if registration.registered_for(view.browser_family) is False:
        return False, AUTO_RECONNECT_HELPER_NOT_REGISTERED
    if registration.manifest_ok is False or _self_test_failed(registered):
        return False, AUTO_RECONNECT_HELPER_BROKEN
    if view.connected and view.host_ok is True:
        return True, AUTO_RECONNECT_HELPER_ANSWERING
    if view.connected and view.host_ok is False:
        return False, AUTO_RECONNECT_HELPER_NOT_ANSWERING
    return None, AUTO_RECONNECT_NOT_CONFIRMED


def _waiting_reason(
    view: TrustConnectionView, registration: HostRegistration, registered: NativeHostRegistrationResult | None = None
) -> str:
    registered_for = registration.registered_for(view.browser_family)
    if not registration.supported or registered_for is False:
        return WAITING_REASON_HOST_UNREGISTERED
    if registration.manifest_ok is False or _self_test_failed(registered):
        return WAITING_REASON_HOST_UNHEALTHY
    return WAITING_REASON_NOT_RESPONDING


def _trust_state(
    view: TrustConnectionView,
    running: Mapping[str, bool | None],
    registration: HostRegistration,
    registered: NativeHostRegistrationResult | None = None,
) -> tuple[str, str | None]:
    if view.connected:
        if view.paused:
            return CONNECTION_PAUSED, None
        if view.reload_required:
            return CONNECTION_RELOAD_REQUIRED, None
        return CONNECTION_CONNECTED, None
    if running.get(view.browser_family) is False:
        return CONNECTION_WAITING_BROWSER_CLOSED, None
    return CONNECTION_WAITING_EXTENSION, _waiting_reason(view, registration, registered)


def _default_trust_id(views: list[TrustConnectionView]) -> str | None:
    active = [view for view in views if view.status == "active"]
    if not active:
        return None
    return max(active, key=trust_preference).trust_id


def trust_preference(view: TrustConnectionView) -> tuple[bool, datetime, datetime, datetime]:
    """The owner's [기본으로] choice first (latest wins), then the most recent pairing."""
    floor = datetime.min.replace(tzinfo=view.created_at.tzinfo)
    return (
        view.preferred_at is not None,
        view.preferred_at or floor,
        view.created_at,
        view.last_auth_at or view.created_at,
    )


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _connection_block(
    state: str,
    *,
    reason: str | None = None,
    host: JsonObject,
    trusts: list[JsonObject] | None = None,
    running: Mapping[str, bool | None] | None = None,
) -> JsonObject:
    return {
        "state": state,
        "reason": reason,
        "host": host,
        "trusts": trusts or [],
        "browsers_running": {family: (running or {}).get(family) for family in USER_BROWSER_FAMILIES},
    }


async def user_chrome_connection_status(
    user_id: object,
    *,
    hub: ConnectorHub | None = None,
    browser_running: BrowserRunningProbe | None = None,
    host_probe: HostProbe | None = None,
) -> JsonObject:
    """The ``connection`` block of the ``user_chrome`` availability row (display-safe).

    ``connected`` only for an authenticated control connection heard from within the idle limit
    (the hub's ``TrustConnectionView.connected``); ``waiting_browser_closed`` only when every
    paired browser is known not to run. Installed is not connected: without a pairing the state
    is ``no_trust``. The hub is started (``ensure_connector_hub``) only for an installation that was
    paired before; a never-paired KAIT reports ``no_trust`` without opening a port.
    """
    probe_host = host_probe or _default_host_probe
    unsupported = connector_hub_unsupported_reason()
    if unsupported is not None:
        registration = await asyncio.to_thread(probe_host, USER_BROWSER_FAMILIES)
        return _connection_block(CONNECTION_UNSUPPORTED, reason=unsupported, host=_host_block(registration, []))
    owner = owner_account_id(user_id)
    if owner is None:
        raise ValueError("user_chrome connection status needs the signed-in account")
    connector = hub or get_connector_hub()
    if connector is None:
        if existing_connector_install_id() is None:
            registration = await asyncio.to_thread(probe_host, USER_BROWSER_FAMILIES)
            return _connection_block(CONNECTION_NO_TRUST, host=_host_block(registration, []))
        try:
            connector = await ensure_connector_hub()
        except ConnectorHubUnavailableError as exc:
            registration = await asyncio.to_thread(probe_host, USER_BROWSER_FAMILIES)
            if exc.reason in (HUB_UNSUPPORTED_CLOUD_STRICT, HUB_UNSUPPORTED_MULTI_PROCESS):
                return _connection_block(CONNECTION_UNSUPPORTED, reason=exc.reason, host=_host_block(registration, []))
            return _connection_block(CONNECTION_HUB_UNAVAILABLE, reason=exc.reason, host=_host_block(registration, []))
    try:
        views = await connector.trust_views(owner)
    except TrustStoreUnavailableError:
        registration = await asyncio.to_thread(probe_host, USER_BROWSER_FAMILIES)
        return _connection_block(CONNECTION_TRUST_STORE_UNAVAILABLE, host=_host_block(registration, []))
    families = sorted({view.browser_family for view in views}) or list(USER_BROWSER_FAMILIES)
    registration = await asyncio.to_thread(probe_host, families)
    is_running = browser_running or browser_process_running
    running = {family: await asyncio.to_thread(is_running, family) for family in USER_BROWSER_FAMILIES}
    default_id = _default_trust_id(views)
    registered = last_registration()
    rows: list[JsonObject] = []
    states: list[tuple[str, str | None]] = []
    for view in views:
        state, reason = _trust_state(view, running, registration, registered)
        auto_reconnect, auto_reconnect_reason = _auto_reconnect(view, registration, registered)
        if view.status == "active":
            states.append((state, reason))
        rows.append(
            {
                "trust_id": view.trust_id,
                "browser_family": view.browser_family,
                "browser_product": view.browser_product,
                "profile_directory": view.profile_directory,
                "status": view.status,
                "state": state if view.status == "active" else None,
                "reason": reason if view.status == "active" else None,
                "connected": bool(view.connected),
                "paused": view.paused,
                "capabilities_ok": (not view.reload_required) if view.connected and view.reload_required is not None else None,
                "auto_reconnect": auto_reconnect,
                "auto_reconnect_reason": auto_reconnect_reason,
                "default": view.trust_id == default_id,
                "sessions": view.sessions,
                "created_at": _iso(view.created_at),
                "last_auth_at": _iso(view.last_auth_at),
                "extension_version": view.extension_version,
            }
        )
    host = _host_block(
        registration,
        [view.host_ok for view in views if view.connected],
        [view.host_version for view in views if view.connected],
        registered,
    )
    if not states:
        return _connection_block(CONNECTION_NO_TRUST, host=host, trusts=rows, running=running)
    best_state, best_reason = min(states, key=lambda item: CONNECTION_STATE_ORDER.index(item[0]))
    return _connection_block(best_state, reason=best_reason, host=host, trusts=rows, running=running)


async def host_healthy(families: Iterable[str]) -> bool | None:
    """False when the helper that would bring the browser back is missing or broken; else unknown."""
    try:
        registration = await asyncio.to_thread(probe_host_registration, list(families))
    except Exception:
        logger.debug("The browser connector helper could not be checked", exc_info=True)
        return None
    if (
        not registration.supported
        or registration.registered is False
        or registration.manifest_ok is False
        or _self_test_failed(last_registration())
    ):
        return False
    return None


__all__ = [
    "AUTO_RECONNECT_HELPER_ANSWERING",
    "AUTO_RECONNECT_HELPER_BROKEN",
    "AUTO_RECONNECT_HELPER_NOT_ANSWERING",
    "AUTO_RECONNECT_HELPER_NOT_REGISTERED",
    "AUTO_RECONNECT_NOT_CONFIRMED",
    "AUTO_RECONNECT_UNSUPPORTED_PLATFORM",
    "CONNECTION_STATE_ORDER",
    "host_healthy",
    "owner_account_id",
    "trust_preference",
    "user_chrome_connection_status",
]
