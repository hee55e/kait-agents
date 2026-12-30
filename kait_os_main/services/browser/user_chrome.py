"""Connect KAIT's Browser-Use runtime to the owner's everyday browser (Google Chrome or Microsoft Edge).

Standard model (Claude in Chrome and the other browser-agent extensions): the owner approves KAIT
**once** per browser profile. That approval creates a pairing trust (``user_chrome_relay/hub.py``,
stored in ``browser_connector_trusts`` through ``connector_trust.py``); afterwards the connector
extension reconnects to KAIT by itself whenever KAIT runs, and every AI task gets its own KAIT tab
group in a KAIT window of the owner's browser - with no second prompt. The owner's other tabs are
invisible to the AI; the owner may share a tab by putting it into the group. Enabling/disabling is
the owner's ``allowed_runtimes`` switch (tool gate), stopping is the extension's [Stop] or the
browser's debugging bar, and revoking the pairing works from Studio or from the extension popup.

Entry points here:

* :func:`start_browser_pairing` / :func:`wait_for_browser_pairing` - the one approval (Studio's
  [Connect], or the AI's first use of a browser without a trust).
* :func:`connect_user_chrome` - one AI session: a connected trust gets a session offer right away;
  a trust whose browser is not connected is waited for briefly; no trust at all runs the pairing
  first and continues in the same call.
* :func:`revoke_browser_trust`, :func:`browser_trust_views`, :func:`set_default_browser_trust`,
  :func:`resume_browser_connection` - Studio's trust rows ([연결 해제], [기본으로], [다시 연결]).
* :func:`user_chrome_connection_status` - the honest connection block of the availability rows
  (connected / waiting for the browser / waiting for the extension / no pairing yet).
* :func:`ensure_connector_hub` / :func:`shutdown_connector_hub` - the hub's lifetime in the API
  process that owns the viewport control plane.

Consent is layered: KAIT's tool policy (``user_chrome`` family, ``allowed_runtimes``) gates the
open and the hub re-checks it, the owner's approval creates the trust, the extension shares only the
KAIT group's tabs, and the relay refuses cookie-jar and browsing-data access.

The runtime keeps its name ``user_chrome`` for every browser: the dialog, download, hidden-tab
and tab_close contracts depend only on "this is the owner's own browser", never on its brand.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import os
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from kait_os_main.services.browser.connector_extension import (
    BROWSER_CONNECTOR_EXTENSION_DIR_ENV,
    BROWSER_CONNECTOR_EXTENSION_DIRNAME,
    resolve_browser_connector_extension_directory,
)
from kait_os_main.services.browser.connector_host_registration import ensure_native_host_for_hub
from kait_os_main.services.browser.connector_hub_runtime import (
    ConnectorHubUnavailableError,
    account_hint_for_user,
    ensure_connector_hub,
    get_connector_hub,
    shutdown_connector_hub,
)
from kait_os_main.services.browser.user_chrome_errors import (
    UserChromeConnectError,
    user_chrome_session_end_error,
)
from kait_os_main.services.browser.user_chrome_errors import closed_during_start_error as _closed_during_start_error
from kait_os_main.services.browser.user_chrome_errors import not_found_error as _not_found_error
from kait_os_main.services.browser.user_chrome_errors import session_offer_error as _session_error
from kait_os_main.services.browser.user_chrome_errors import unavailable_error as _unavailable_error
from kait_os_main.services.browser.user_chrome_errors import waiting_error as _waiting_error
from kait_os_main.services.browser.user_chrome_relay import (
    BrowserNotFoundError,
    ConnectorHub,
    ExtensionConnectTimeoutError,
    PairingFailedError,
    PairingOutcome,
    RelayClosedError,
    RelayHandle,
    RelayMethodPolicy,
    RevokeResult,
    SessionOfferError,
    TrustConnectionView,
    TrustStoreUnavailableError,
    UserBrowserTarget,
    UserChromeRelayError,
    choose_user_browser,
    discover_installed_browsers,
    normalize_user_browser_family,
    open_connect_page,
)
from kait_os_main.services.browser.user_chrome_relay import hub as hub_module
from kait_os_main.services.browser.user_chrome_relay.browsers import (
    BROWSER_FAMILIES,
    BROWSER_FAMILY_CHROME,
    BROWSER_FAMILY_EDGE,
    USER_BROWSER_FAMILIES,
    DiscoveredBrowser,
    browser_process_running,
    require_browser_executable,
)
from kait_os_main.services.browser.user_chrome_relay.extension_probe import (
    EXTENSION_STATE_INSTALLED,
    ExtensionInstallSighting,
    find_extension_installs,
    probe_extension_install,
    read_last_used_profile,
)
from kait_os_main.services.browser.user_chrome_relay.policy import EXTENSION_ID_PATTERN
from kait_os_main.services.browser.user_chrome_status import (
    CONNECTION_STATE_ORDER,
    user_chrome_connection_status,
)
from kait_os_main.services.browser.user_chrome_status import host_healthy as _host_healthy
from kait_os_main.services.browser.user_chrome_status import owner_account_id as _owner_id
from kait_os_main.services.browser.user_chrome_status import trust_preference as _trust_preference

logger = logging.getLogger(__name__)

# Chromium derives this id from the ``key`` in kait_browser_extension/manifest.json
# (test_user_chrome_connection_contract pins the two together). The same shipped folder loaded
# with "Load unpacked" gets this id in Chrome and in Edge alike: both hash the manifest key.
KAIT_BROWSER_CONNECTOR_EXTENSION_ID = "ibpkalbndkegienjafocbcplhopfcipe"
USER_CHROME_PAIRING_TIMEOUT_SECONDS = 180.0
# A trusted browser that is not connected right now (KAIT or the browser just restarted) gets
# this long to reconnect on its own before the AI is told to ask the owner.
USER_CHROME_RECONNECT_WAIT_SECONDS = 20.0
# From the extension accepting a session offer to the relay being ready (window + group + hello).
USER_CHROME_SESSION_START_SECONDS = 30.0

# Store listings get an id from the store, one per store. Add a published id to its browser's
# row only; a relay is pinned to the ids of the one browser it pairs with, never to all of them
# (each extra id is one more extension that could answer a pairing).
PUBLISHED_BROWSER_CONNECTOR_EXTENSION_IDS: Mapping[str, frozenset[str]] = {
    BROWSER_FAMILY_CHROME: frozenset(),
    BROWSER_FAMILY_EDGE: frozenset(),
}

# Operator/development overrides, comma separated, per browser.
BROWSER_CONNECTOR_EXTENSION_IDS_ENV: Mapping[str, str] = {
    BROWSER_FAMILY_CHROME: "KAIT_BROWSER_CONNECTOR_CHROME_EXTENSION_IDS",
    BROWSER_FAMILY_EDGE: "KAIT_BROWSER_CONNECTOR_EDGE_EXTENSION_IDS",
}
BROWSER_CONNECTOR_CONNECT_EXTENSION_ID_ENV: Mapping[str, str] = {
    BROWSER_FAMILY_CHROME: "KAIT_BROWSER_CONNECTOR_CHROME_EXTENSION_ID",
    BROWSER_FAMILY_EDGE: "KAIT_BROWSER_CONNECTOR_EDGE_EXTENSION_ID",
}
# The names from when Google Chrome was the only browser: they keep meaning Chrome.
LEGACY_EXTENSION_IDS_ENV = "KAIT_BROWSER_CONNECTOR_EXTENSION_IDS"
LEGACY_CONNECT_EXTENSION_ID_ENV = "KAIT_BROWSER_CONNECTOR_EXTENSION_ID"

# Why the connect flow used the browser it used, when a trust (not a pairing) chose it.
USER_BROWSER_CHOICE_TRUSTED_CONNECTED = "trusted_connected"

JsonObject = dict[str, object]


def _valid_ids(values: Iterable[object]) -> set[str]:
    return {item for item in values if isinstance(item, str) and EXTENSION_ID_PATTERN.fullmatch(item)}


def _env_ids(name: str) -> set[str]:
    return _valid_ids(item.strip() for item in os.environ.get(name, "").split(",") if item.strip())


def _require_family(family: str) -> str:
    if family not in USER_BROWSER_FAMILIES:
        raise ValueError(f"unknown user_chrome browser family: {family!r}")
    return family


def configured_connect_extension_id(family: str | None = None) -> str | None:
    """The operator's connect-URL id for ``family`` (process env), or None when none is set.

    ``KAIT_BROWSER_CONNECTOR_<FAMILY>_EXTENSION_ID`` sets one browser; the older
    ``KAIT_BROWSER_CONNECTOR_EXTENSION_ID`` still means Google Chrome (and the display default).
    """
    candidates: list[str] = []
    if family is not None:
        candidates.append(os.environ.get(BROWSER_CONNECTOR_CONNECT_EXTENSION_ID_ENV[_require_family(family)], ""))
    if family in (None, BROWSER_FAMILY_CHROME):
        candidates.append(os.environ.get(LEGACY_CONNECT_EXTENSION_ID_ENV, ""))
    for candidate in candidates:
        if EXTENSION_ID_PATTERN.fullmatch(candidate.strip()):
            return candidate.strip()
    return None


def browser_connector_connect_extension_id(family: str | None = None) -> str:
    """The operator's connect-URL id for ``family``, else the id the shipped folder installs as.

    Without an operator id the connect flow does not stop here: ``choose_connect_page`` opens
    the approval page at the id a profile of that browser actually has installed.
    """
    return configured_connect_extension_id(family) or KAIT_BROWSER_CONNECTOR_EXTENSION_ID


def browser_connector_extension_ids(family: str) -> frozenset[str]:
    """The extension ids a pairing with ``family`` accepts: that browser's ids only.

    The shipped folder's id (any Chromium browser, "Load unpacked"), the browser's published
    store ids, its configured ids, and the id its connect URL opens. A trust then narrows this to
    the one id that actually approved.
    """
    _require_family(family)
    ids = {KAIT_BROWSER_CONNECTOR_EXTENSION_ID, browser_connector_connect_extension_id(family)}
    ids |= _valid_ids(PUBLISHED_BROWSER_CONNECTOR_EXTENSION_IDS.get(family, frozenset()))
    ids |= _env_ids(BROWSER_CONNECTOR_EXTENSION_IDS_ENV[family])
    if family == BROWSER_FAMILY_CHROME:
        ids |= _env_ids(LEGACY_EXTENSION_IDS_ENV)
    return frozenset(ids)


def all_browser_connector_extension_ids() -> frozenset[str]:
    """Every browser's ids: display, the hub's Origin gate and the native helper's allowed origins.

    Never pin a pairing or a session with this set.
    """
    return frozenset().union(*(browser_connector_extension_ids(family) for family in USER_BROWSER_FAMILIES))


def user_chrome_supported() -> bool:
    """The hub listens on the backend host, so only a backend on the owner's machine can reach their browser."""
    from kait_os_main.core.permissions.capability_profile import PROFILE_CLOUD_STRICT, get_active_capability_profile

    return get_active_capability_profile().name != PROFILE_CLOUD_STRICT


def _connector_detected(browser: DiscoveredBrowser) -> int:
    """How strongly a profile of ``browser`` shows the connector (read-only, three-valued probe).

    2 = installed and on, 1 = installed with on/off not readable, 0 = not seen or off
    (``browsers.ConnectorEvidence``). "unknown" is not "absent", which is why this only breaks
    a tie between installed browsers and never rules one out. The order matches
    ``runtime_availability._combine_browser_outcomes``: the browser that makes the Studio
    badge say "usable" is the browser a connection opens.
    """
    probe = probe_extension_install(
        browser_installed=browser.installed,
        user_data_dir=browser.user_data_dir,
        extension_ids=browser_connector_extension_ids(browser.family),
    )
    if probe.state != EXTENSION_STATE_INSTALLED or probe.enabled is False:
        return 0
    return 2 if probe.enabled is True else 1


def resolve_user_browser(requested: str | None = None) -> UserBrowserTarget:
    """The browser a user_chrome connection opens on this machine (blocking: run off the loop)."""
    return choose_user_browser(requested, discover_installed_browsers(), connector_detected=_connector_detected)


# Why the approval page was opened at the id it was (logged; the ticket is never logged).
CONNECT_PAGE_SOURCE_CONFIGURED = "configured"
CONNECT_PAGE_SOURCE_INSTALLED = "installed"
CONNECT_PAGE_SOURCE_DEFAULT = "default"


@dataclass(frozen=True, slots=True)
class ConnectPage:
    """Where one pairing's approval page opens: the extension id and the browser profile."""

    extension_id: str
    profile_directory: str | None
    source: str


def _default_connect_page(family: str) -> ConnectPage:
    configured = configured_connect_extension_id(family)
    if configured is not None:
        return ConnectPage(configured, None, CONNECT_PAGE_SOURCE_CONFIGURED)
    return ConnectPage(KAIT_BROWSER_CONNECTOR_EXTENSION_ID, None, CONNECT_PAGE_SOURCE_DEFAULT)


def choose_connect_page(
    target: UserBrowserTarget,
    *,
    find_installs: Callable[..., tuple[ExtensionInstallSighting, ...]] = find_extension_installs,
    last_used_profile: Callable[[Path | None], str | None] = read_last_used_profile,
) -> ConnectPage:
    """The extension id and profile the approval page for ``target`` opens at (blocking, read-only).

    A store listing has its own id, so "the id the shipped folder installs as" is right only
    for a "Load unpacked" install. The page therefore opens at the id a profile of this
    browser really has:

    1. An operator id (``KAIT_BROWSER_CONNECTOR_<FAMILY>_EXTENSION_ID``) wins; the profile is
       one that shows that id, if any does.
    2. Otherwise an id of this browser's pin (``browser_connector_extension_ids``) that a
       profile shows installed and not off, in the profile that shows it: a profile whose
       connector is known to be on first, then the profile the browser last used, then
       profile order. The page opens in that profile (``--profile-directory``), so a
       connector installed in a profile other than the last used one still answers.
    3. Nothing seen (a fresh "Load unpacked" reaches the preferences file only after a few
       seconds): the shipped folder's id, and the browser picks the profile - the behaviour
       before this probe existed.

    Every id returned is in the pairing pin for this browser, so the hub accepts the answer.
    """
    pinned = browser_connector_extension_ids(target.family)
    configured = configured_connect_extension_id(target.family)
    sightings = [
        sighting
        for sighting in find_installs(user_data_dir=target.user_data_dir, extension_ids=pinned)
        if sighting.enabled is not False and sighting.extension_id in pinned
    ]
    if configured is not None:
        sightings = [sighting for sighting in sightings if sighting.extension_id == configured]
    if not sightings:
        return _default_connect_page(target.family)
    last_used = last_used_profile(target.user_data_dir)
    position = {id(sighting): index for index, sighting in enumerate(sightings)}
    best = min(
        sightings,
        key=lambda sighting: (sighting.enabled is not True, sighting.directory != last_used, position[id(sighting)]),
    )
    source = CONNECT_PAGE_SOURCE_CONFIGURED if configured is not None else CONNECT_PAGE_SOURCE_INSTALLED
    return ConnectPage(best.extension_id, best.directory, source)


def _choose_connect_page_safely(target: UserBrowserTarget) -> ConnectPage:
    try:
        return choose_connect_page(target)
    except OSError:
        # An unreadable profile says nothing; open the page the way it opened before the probe.
        logger.warning("User browser profiles could not be read to choose the approval page", exc_info=True)
        return _default_connect_page(target.family)


def _browser_state(target: UserBrowserTarget) -> dict[str, str]:
    return {"browser": target.family, "browser_name": target.display_name, "browser_choice": target.choice}


def _family_state(family: str, choice: str) -> dict[str, str]:
    spec = BROWSER_FAMILIES.get(family)
    state = {"browser": family, "browser_choice": choice}
    if spec is not None:
        state["browser_name"] = spec.display_name
    return state


def _install_recovery(target: UserBrowserTarget) -> JsonObject:
    """Install steps for this machine and this browser; the folder is resolved per call, never at import."""
    directory = resolve_browser_connector_extension_directory()
    if directory is None:
        # Naming a folder the owner does not have is worse than admitting the
        # connector was not shipped with this installation.
        steps = [
            "The KAIT Browser Connector extension folder is missing from this KAIT installation.",
            f"Reinstall KAIT, or point {BROWSER_CONNECTOR_EXTENSION_DIR_ENV} at a copy of the "
            f"{BROWSER_CONNECTOR_EXTENSION_DIRNAME} folder.",
            "Then retry browser.open(runtime='user_chrome').",
        ]
    else:
        steps = [
            f"Open {target.extensions_page} in {target.display_name} and turn on Developer mode.",
            f"Choose 'Load unpacked' and select {directory}.",
            f"Retry browser.open(runtime='user_chrome') and approve the request in {target.display_name}.",
        ]
    return {
        "safe_retry": True,
        "requires_owner_action": True,
        "install": {
            "extension": "KAIT Browser Connector",
            "browser": target.family,
            "browser_name": target.display_name,
            "directory": str(directory) if directory is not None else None,
            "steps": steps,
        },
    }


@dataclass(frozen=True, slots=True)
class UserChromeConnection:
    handle: RelayHandle
    cdp_url: str
    headers: dict[str, str]
    #: The family the session runs in (``chrome``/``edge``); None only for callers predating Edge.
    browser: str | None = None
    #: The pairing trust the session was offered through, and the session key (not secrets).
    trust_id: str | None = None
    session_key: str | None = None


StateSink = Callable[[JsonObject], Awaitable[None] | None]


async def _emit(on_state: StateSink, state: JsonObject) -> None:
    try:
        outcome = on_state(state)
        if inspect.isawaitable(outcome):
            await outcome
    except Exception:
        # Showing the connection state is best effort; the browser side is authoritative.
        logger.warning("User browser connection state could not be published", exc_info=True)


# ===================================================================== connector hub runtime
async def _hub_or_default(hub: ConnectorHub | None) -> ConnectorHub:
    if hub is not None:
        return hub
    try:
        return await ensure_connector_hub()
    except ConnectorHubUnavailableError as exc:
        raise _unavailable_error(str(exc), reason=exc.reason) from exc


# ========================================================================= pairing (once)
@dataclass(frozen=True, slots=True)
class BrowserPairing:
    """One open pairing request (display-safe: the code the owner compares, never the ticket)."""

    pairing_id: str
    code: str
    browser: str
    browser_name: str
    browser_choice: str
    expires_at: datetime
    expires_in_s: int
    target: UserBrowserTarget


async def start_browser_pairing(
    *,
    user_id: object,
    browser: str | None = None,
    open_connect_page: Callable[[str], None] | None = None,
    resolve_browser: Callable[[str | None], UserBrowserTarget] | None = None,
    choose_page: Callable[[UserBrowserTarget], ConnectPage] | None = None,
    hub: ConnectorHub | None = None,
) -> BrowserPairing:
    """Open the connector's approval page (no tab list) in the owner's browser; returns at once.

    The owner compares the code and presses [Allow] once. :func:`wait_for_browser_pairing`
    reports the outcome; "approved" is reported only after the extension proved the key.
    """
    owner = _owner_id(user_id)
    if owner is None:
        raise _unavailable_error("KAIT could not tell which account is pairing the browser", reason="account_unknown")
    connector = await _hub_or_default(hub)
    try:
        target = await asyncio.to_thread(resolve_browser or resolve_user_browser, browser)
    except BrowserNotFoundError as exc:
        raise _not_found_error(exc) from exc
    except ValueError as exc:
        raise UserChromeConnectError(
            "browser_user_chrome_unsupported_browser",
            str(exc),
            recovery={"safe_retry": False, "supported_browsers": list(USER_BROWSER_FAMILIES)},
        ) from exc
    page = await asyncio.to_thread(choose_page or _choose_connect_page_safely, target)
    logger.info(
        "User browser approval page: family=%s id=%s profile=%s source=%s",
        target.family,
        page.extension_id,
        page.profile_directory or "-",
        page.source,
    )
    # The owner's first pairing registers the reconnect helper (HKCU, idempotent) before the approval
    # page opens, so the page can tell whether KAIT will be found again after a restart.
    await ensure_native_host_for_hub(connector.config.endpoint_directory, "pairing")
    start = connector.issue_pairing(
        user_id=owner,
        family=target.family,
        allowed_extension_ids=browser_connector_extension_ids(target.family),
        profile_directory=page.profile_directory,
        account_hint=await account_hint_for_user(owner),
    )
    connect_url = connector.pairing_connect_url(start.pairing_id, page.extension_id)
    try:
        if open_connect_page is not None:
            await asyncio.to_thread(open_connect_page, connect_url)
        else:
            await asyncio.to_thread(_open_in_target, connect_url, target, page.profile_directory)
    except BrowserNotFoundError as exc:
        connector.cancel_pairing(start.pairing_id)
        raise _not_found_error(exc) from exc
    return BrowserPairing(
        pairing_id=start.pairing_id,
        code=start.code,
        browser=target.family,
        browser_name=target.display_name,
        browser_choice=target.choice,
        expires_at=start.expires_at,
        expires_in_s=start.expires_in_s,
        target=target,
    )


async def wait_for_browser_pairing(
    pairing_id: str, *, timeout: float = USER_CHROME_PAIRING_TIMEOUT_SECONDS, hub: ConnectorHub | None = None
) -> PairingOutcome:
    connector = await _hub_or_default(hub)
    return await connector.wait_pairing(pairing_id, timeout)


def browser_pairing_status(pairing_id: str, *, user_id: object, hub: ConnectorHub | None = None) -> JsonObject | None:
    """Studio's poll of an open pairing (display-safe), only for the account that asked for it.

    ``state`` is ``approved`` only after the extension proved the key and answered the welcome.
    """
    owner = _owner_id(user_id)
    connector = hub or get_connector_hub()
    if owner is None or connector is None:
        return None
    outcome = connector.pairing_outcome_for(pairing_id, owner)
    if outcome is None:
        return None
    return {
        "pairing_id": outcome.pairing_id,
        "state": outcome.state,
        "trust_id": outcome.trust_id,
        "error_code": outcome.error_code,
        "browser": outcome.family,
    }


def _pairing_error(outcome: PairingOutcome, target: UserBrowserTarget) -> UserChromeConnectError:
    name = target.display_name
    if outcome.state == hub_module.PAIRING_STATE_DENIED:
        return UserChromeConnectError(
            "browser_user_chrome_denied",
            f"The owner declined the KAIT connection in {name}",
            recovery={"safe_retry": False, "requires_owner_action": True},
        )
    if outcome.state == hub_module.PAIRING_STATE_CLAIMED or outcome.error_code == hub_module.PAIRING_ERROR_INTERRUPTED:
        # The owner pressed Allow; the browser and KAIT did not finish the pairing. KAIT did not keep
        # it; the browser normally drops it too, but in a rare race it may keep a key KAIT does not
        # know (its popup then shows the pairing as unknown to KAIT) - so only KAIT's side is stated.
        return UserChromeConnectError(
            "browser_user_chrome_failed",
            f"The owner approved in {name}, but the pairing did not finish and KAIT did not keep it; the owner must connect again",
            recovery={"safe_retry": True, "requires_owner_action": True, "reason": hub_module.PAIRING_ERROR_INTERRUPTED},
        )
    if outcome.state in (hub_module.PAIRING_STATE_EXPIRED, hub_module.PAIRING_STATE_WAITING):
        return UserChromeConnectError(
            "browser_user_chrome_pairing_timeout",
            f"{name} did not approve the KAIT connection in time. "
            "Is the KAIT Browser Connector extension installed and enabled there?",
            recovery=_install_recovery(target),
        )
    if outcome.error_code == hub_module.PAIRING_ERROR_STORE:
        return _unavailable_error("KAIT could not store the browser pairing", reason="trust_store_unavailable")
    return UserChromeConnectError(
        "browser_user_chrome_failed",
        f"The {name} pairing did not complete ({outcome.error_code or outcome.state})",
        recovery={"safe_retry": True, "requires_owner_action": True, "reason": outcome.error_code or outcome.state},
    )


# =========================================================================== trust views
async def browser_trust_views(user_id: object, *, hub: ConnectorHub | None = None) -> list[TrustConnectionView]:
    owner = _owner_id(user_id)
    if owner is None:
        return []
    connector = await _hub_or_default(hub)
    return await connector.trust_views(owner)


async def revoke_browser_trust(trust_id: str, *, user_id: object, hub: ConnectorHub | None = None) -> RevokeResult:
    """Studio's [Disconnect]: effective at once; the result says whether the browser confirmed it.

    The trust's live sessions end first (their relays close, the extension detaches its debugger),
    then the revocation goes to the browser if it is connected; otherwise it waits as a tombstone
    for the browser's next reconnect.
    """
    owner = _owner_id(user_id)
    if owner is None:
        return RevokeResult(revoked=False, delivered_to_browser=False, sessions_ended=0)
    connector = await _hub_or_default(hub)
    return await connector.revoke_trust(trust_id, user_id=owner)


async def set_default_browser_trust(trust_id: str, *, user_id: object, hub: ConnectorHub | None = None) -> bool:
    """Studio's [기본으로]: the browser an AI session uses when the call does not name one."""
    owner = _owner_id(user_id)
    if owner is None:
        return False
    connector = await _hub_or_default(hub)
    return await connector.set_preferred_trust(trust_id, user_id=owner)


@dataclass(frozen=True, slots=True)
class BrowserResume:
    """Where Studio's [다시 연결] opened the no-approval reconnect page (display-safe)."""

    trust_id: str
    browser: str
    browser_name: str


async def resume_browser_connection(
    trust_id: str,
    *,
    user_id: object,
    open_page: Callable[[str, UserBrowserTarget, str | None], None] | None = None,
    hub: ConnectorHub | None = None,
) -> BrowserResume | None:
    """Studio's [다시 연결] (owner-initiated): reconnect a paired browser without the helper.

    Opens ``connect.html#mode=resume`` - no ticket, no approval, no secret - at the trust's own
    extension id in its own profile; the extension then runs the ordinary mutual-auth reconnect.
    None when this account has no active trust ``trust_id``. The AI path never opens this page
    (it reports ``browser_user_chrome_waiting_for_extension`` instead).
    """
    owner = _owner_id(user_id)
    if owner is None:
        return None
    connector = await _hub_or_default(hub)
    try:
        record = await connector.store.get(trust_id)
    except TrustStoreUnavailableError as exc:
        raise _unavailable_error("KAIT could not read its browser pairings", reason="trust_store_unavailable") from exc
    if record is None or record.user_id != owner or not record.active or record.install_id != connector.config.install_id:
        return None
    spec = BROWSER_FAMILIES.get(record.browser_family)
    if spec is None:
        return None
    url = connector.resume_connect_url(record.extension_id)
    try:
        executable = await asyncio.to_thread(require_browser_executable, record.browser_family)
    except BrowserNotFoundError as exc:
        raise _not_found_error(exc) from exc
    target = UserBrowserTarget(record.browser_family, spec.display_name, executable, USER_BROWSER_CHOICE_TRUSTED_CONNECTED)
    try:
        if open_page is not None:
            await asyncio.to_thread(open_page, url, target, record.profile_directory)
        else:
            await asyncio.to_thread(_open_in_target, url, target, record.profile_directory)
    except BrowserNotFoundError as exc:
        raise _not_found_error(exc) from exc
    return BrowserResume(trust_id=record.trust_id, browser=record.browser_family, browser_name=spec.display_name)


# ============================================================================ sessions


def _pick_trust(views: list[TrustConnectionView], family: str | None, connected_ids: set[str]) -> str | None:
    """The requested browser; otherwise the owner's default ([기본으로], else the most recent
    pairing), then the most recently seen. Only connected, active trusts of this account."""
    candidates = [
        view
        for view in views
        if view.status == "active" and view.trust_id in connected_ids and (family is None or view.browser_family == family)
    ]
    if not candidates:
        return None
    return max(candidates, key=_trust_preference).trust_id


async def _browsers_running(views: list[TrustConnectionView]) -> dict[str, bool | None]:
    """Whether each trusted browser is running for this OS user (None = could not tell)."""
    families = sorted({view.browser_family for view in views})
    return {family: await asyncio.to_thread(browser_process_running, family) for family in families}


async def connect_user_chrome(
    *,
    on_state: StateSink,
    browser: str | None = None,
    user_id: object = None,
    # The tab group title in the owner's browser reads "KAIT · AI" while the session works.
    ai_label: str = "AI",
    timeout_seconds: float = USER_CHROME_PAIRING_TIMEOUT_SECONDS,
    reconnect_wait_seconds: float = USER_CHROME_RECONNECT_WAIT_SECONDS,
    session_start_seconds: float = USER_CHROME_SESSION_START_SECONDS,
    open_connect_page: Callable[[str], None] | None = None,
    resolve_browser: Callable[[str | None], UserBrowserTarget] | None = None,
    choose_page: Callable[[UserBrowserTarget], ConnectPage] | None = None,
    hub: ConnectorHub | None = None,
    method_policy: RelayMethodPolicy | None = None,
) -> UserChromeConnection:
    """One AI session in the owner's browser, in a KAIT tab group of its own window.

    ``browser`` is ``chrome``/``edge`` or None. A connected trust of this account is used without
    any prompt; a trusted browser that is not connected gets ``reconnect_wait_seconds`` to come
    back; without a trust the approval page opens (once) and this call continues after [Allow].
    ``on_state`` receives only display-safe state (never tickets, tokens or relay URLs).
    """
    if not user_chrome_supported():
        raise _unavailable_error(
            "The owner's browser can only be connected when KAIT runs on the owner's computer", reason="cloud_strict"
        )
    owner = _owner_id(user_id)
    if owner is None:
        raise _unavailable_error("KAIT could not tell which account is using the browser", reason="account_unknown")
    try:
        family = normalize_user_browser_family(browser)
    except ValueError as exc:
        await _emit(on_state, {"state": "failed", "reason": "browser_user_chrome_unsupported_browser"})
        raise UserChromeConnectError(
            "browser_user_chrome_unsupported_browser",
            str(exc),
            recovery={"safe_retry": False, "supported_browsers": list(USER_BROWSER_FAMILIES)},
        ) from exc
    connector = await _hub_or_default(hub)
    try:
        views = await connector.trust_views(owner)
    except TrustStoreUnavailableError as exc:
        raise _unavailable_error("KAIT could not read its browser pairings", reason="trust_store_unavailable") from exc
    trust_id = _pick_trust(views, family, set(connector.connected_trust_ids(owner)))
    state: dict[str, str] = {}
    trusted = [view for view in views if view.status == "active" and (family is None or view.browser_family == family)]
    if trust_id is None and trusted:
        # A paired browser that is not connected right now: KAIT or the browser just restarted and
        # the connector reconnects by itself - unless the browser is not running at all.
        running = await _browsers_running(trusted)
        if all(value is False for value in running.values()):
            error = _waiting_error(running)
            await _emit(on_state, {"state": "failed", "reason": error.error_code})
            raise error
        trust_id = await connector.wait_for_connection(owner, family=family, timeout=reconnect_wait_seconds)
        if trust_id is None:
            error = _waiting_error(
                await _browsers_running(trusted),
                host_healthy=await _host_healthy(view.browser_family for view in trusted),
            )
            await _emit(on_state, {"state": "failed", "reason": error.error_code})
            raise error
    paired_now = trust_id is None
    if trust_id is None:
        pairing = await _pair_for_session(
            connector,
            on_state=on_state,
            owner=owner,
            family=family,
            timeout_seconds=timeout_seconds,
            open_connect_page=open_connect_page,
            resolve_browser=resolve_browser,
            choose_page=choose_page,
        )
        trust_id, state = pairing
    view = next((item for item in await connector.trust_views(owner) if item.trust_id == trust_id), None)
    session_family = view.browser_family if view is not None else (family or "")
    if not state:
        state = _family_state(session_family, USER_BROWSER_CHOICE_TRUSTED_CONNECTED)
    return await _start_session(
        connector,
        trust_id=trust_id,
        owner=owner,
        family=session_family,
        ai_label=ai_label,
        state=state,
        on_state=on_state,
        session_start_seconds=session_start_seconds,
        method_policy=method_policy,
        pairing_saved=paired_now,
    )


async def _pair_for_session(
    connector: ConnectorHub,
    *,
    on_state: StateSink,
    owner: str,
    family: str | None,
    timeout_seconds: float,
    open_connect_page: Callable[[str], None] | None,
    resolve_browser: Callable[[str | None], UserBrowserTarget] | None,
    choose_page: Callable[[UserBrowserTarget], ConnectPage] | None,
) -> tuple[str, dict[str, str]]:
    try:
        pairing = await start_browser_pairing(
            user_id=owner,
            browser=family,
            open_connect_page=open_connect_page,
            resolve_browser=resolve_browser,
            choose_page=choose_page,
            hub=connector,
        )
    except UserChromeConnectError as exc:
        missing = BROWSER_FAMILIES.get(str(exc.recovery.get("browser") or ""))
        await _emit(
            on_state,
            {
                "state": "failed",
                "reason": exc.error_code,
                **({"browser": missing.family, "browser_name": missing.display_name} if missing else {}),
            },
        )
        raise
    browser_state = _browser_state(pairing.target)
    await _emit(
        on_state,
        {
            "state": "awaiting_approval",
            "pairing_code": pairing.code,
            "timeout_seconds": int(timeout_seconds),
            **browser_state,
        },
    )
    try:
        outcome = await connector.wait_pairing(pairing.pairing_id, timeout_seconds)
    except PairingFailedError as exc:
        outcome = PairingOutcome(pairing.pairing_id, hub_module.PAIRING_STATE_FAILED, None, exc.code, pairing.browser)
    if outcome.state != hub_module.PAIRING_STATE_APPROVED or outcome.trust_id is None:
        connector.cancel_pairing(pairing.pairing_id)
        error = _pairing_error(outcome, pairing.target)
        await _emit(on_state, {"state": "failed", "reason": error.error_code, **browser_state})
        raise error
    return outcome.trust_id, browser_state


async def _start_session(
    connector: ConnectorHub,
    *,
    trust_id: str,
    owner: str,
    family: str,
    ai_label: str,
    state: dict[str, str],
    on_state: StateSink,
    session_start_seconds: float,
    method_policy: RelayMethodPolicy | None,
    pairing_saved: bool = False,
) -> UserChromeConnection:
    # This call just created the pairing: a failed start must not read as a failed approval.
    failed_extra: dict[str, object] = {"pairing_saved": True} if pairing_saved else {}
    try:
        lease = await connector.offer_session(
            trust_id,
            user_id=owner,
            ai_label=ai_label,
            # Uploads reach the runtime only after KAIT's own upload gate admitted each source.
            method_policy=method_policy or RelayMethodPolicy(allow_file_upload=True),
        )
    except SessionOfferError as exc:
        error = _session_error(exc, family)
        await _emit(on_state, {"state": "failed", "reason": error.error_code, **state, **failed_extra})
        raise error from exc
    except TrustStoreUnavailableError as exc:
        await _emit(on_state, {"state": "failed", "reason": "browser_user_chrome_unavailable", **state, **failed_extra})
        raise _unavailable_error("KAIT could not read its browser pairings", reason="trust_store_unavailable") from exc
    handle = lease.handle
    try:
        try:
            await handle.wait_for_extension(session_start_seconds)
        except ExtensionConnectTimeoutError as exc:
            raise UserChromeConnectError(
                "browser_user_chrome_session_start_timeout",
                "The browser accepted the session but its KAIT window did not become ready in time.",
                recovery={"safe_retry": True, "workspace_created": True},
                side_effect_started=True,
            ) from exc
        except RelayClosedError as exc:
            raise _closed_during_start_error(exc, family) from exc
        await _emit(on_state, {"state": "connected", "shared_tabs": len(handle.shared_tabs()), **state})
        return UserChromeConnection(
            handle=handle,
            cdp_url=handle.cdp_http_url,
            headers=dict(handle.cdp_headers),
            browser=family or None,
            trust_id=trust_id,
            session_key=lease.session_key,
        )
    except BaseException as exc:
        reason = getattr(exc, "error_code", None) or type(exc).__name__
        try:
            await handle.close(f"KAIT session start failed: {reason}")
        except Exception:
            logger.warning("User browser relay close failed after a failed session start", exc_info=True)
        await _emit(on_state, {"state": "failed", "reason": reason, **state, **failed_extra})
        if isinstance(exc, UserChromeRelayError) and not isinstance(exc, UserChromeConnectError):
            raise UserChromeConnectError("browser_user_chrome_failed", str(exc)) from exc
        raise


def resume_connect_url(extension_id: str | None = None, *, hub: ConnectorHub | None = None) -> str | None:
    """Studio's [Reconnect] page (owner-initiated, no approval): used when the helper is missing."""
    connector = hub or get_connector_hub()
    if connector is None:
        return None
    return connector.resume_connect_url(extension_id or KAIT_BROWSER_CONNECTOR_EXTENSION_ID)


def _open_in_target(connect_url: str, target: UserBrowserTarget, profile_directory: str | None = None) -> None:
    open_connect_page(
        connect_url, family=target.family, executable=target.executable, profile_directory=profile_directory
    )


__all__ = [
    "BROWSER_CONNECTOR_CONNECT_EXTENSION_ID_ENV",
    "BROWSER_CONNECTOR_EXTENSION_IDS_ENV",
    "CONNECTION_STATE_ORDER",
    "KAIT_BROWSER_CONNECTOR_EXTENSION_ID",
    "PUBLISHED_BROWSER_CONNECTOR_EXTENSION_IDS",
    "USER_BROWSER_CHOICE_TRUSTED_CONNECTED",
    "USER_CHROME_PAIRING_TIMEOUT_SECONDS",
    "USER_CHROME_RECONNECT_WAIT_SECONDS",
    "USER_CHROME_SESSION_START_SECONDS",
    "BrowserPairing",
    "BrowserResume",
    "ConnectPage",
    "UserChromeConnectError",
    "UserChromeConnection",
    "all_browser_connector_extension_ids",
    "browser_connector_connect_extension_id",
    "browser_connector_extension_ids",
    "browser_pairing_status",
    "browser_trust_views",
    "choose_connect_page",
    "configured_connect_extension_id",
    "connect_user_chrome",
    "ensure_connector_hub",
    "get_connector_hub",
    "resolve_user_browser",
    "resume_browser_connection",
    "resume_connect_url",
    "revoke_browser_trust",
    "set_default_browser_trust",
    "shutdown_connector_hub",
    "start_browser_pairing",
    "user_chrome_connection_status",
    "user_chrome_session_end_error",
    "user_chrome_supported",
    "wait_for_browser_pairing",
]
