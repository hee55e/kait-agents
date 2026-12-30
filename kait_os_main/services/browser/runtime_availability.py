"""Can each browser runtime actually run on this machine, and does the owner's policy allow it?

Read-only read-model behind ``GET /api/v1/viewport/browser/runtimes``. One row per public
runtime (``visible``, ``isolated``, ``user_chrome``), each with two separate answers:

* ``policy_allowed``: what the tool gate would answer for ``browser.open(runtime=<row>)``
  under the owner's ``BROWSER_CONFIG.allowed_runtimes``. It is not decided here; the row asks
  ``browser_allowed_runtimes_denial`` (config_provider/runtime/browser_runtimes.py), the same
  function the gate uses, with the config the config provider resolved for this user. The
  connector master switch (``BROWSER_CONFIG.enabled``) is reported once as
  ``connector_enabled``.
* ``available``: whether this machine can run it, from real probes. It is three-valued:
  ``True``, ``False``, or ``None`` = "not verified here" (Studio shows "확인 안 됨"). A
  prerequisite that cannot be observed never becomes ``True``.

Probes are cheap and never launch a browser or attempt a pairing: the isolated binary is the
resolution ``browser_executable.py`` performs at launch, the owner's browsers come from
``user_chrome_relay/browsers.py``, and the connector extension state from
``user_chrome_relay/extension_probe.py`` (bounded, read-only profile reads). ``user_chrome``
probes run only when the backend is on the owner's machine (``user_chrome_supported``);
a cloud backend has no business reading its own host's browser profiles.

``available=True`` for ``user_chrome`` means the prerequisites KAIT can see are in place
(a connectable browser - Google Chrome or Microsoft Edge - with the connector installed and
on). It is not "connected": that word belongs to the row's ``connection`` block (schema 2),
which the caller computes from the connector hub (``user_chrome.user_chrome_connection_status``:
``connected`` / ``paused_by_owner`` / ``reload_required`` / ``waiting_extension`` /
``waiting_browser_closed`` / ``no_trust`` / ``trust_store_unavailable`` / ``hub_unavailable`` /
``unsupported``) and passes in; this module never talks to the hub. The other rows carry
``connection: null``.
Each browser is probed for its own connector ids only (the ids a relay pairing with that
browser accepts), so a store id published for one browser never marks another one installed.

Two machine-level blocks come with the rows (``local_runtime_settings.py``):
``isolated_executable_setting`` says whether the owner may pick the isolated binary here and
which pick the isolated row was resolved with, and ``downloads`` names the folder the
Browser-Use runtimes save into. Both are reported only when the backend is the owner's own
computer (``client_local``); a server does not show its paths or take a user's binary.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from kait_os_main.services.browser.asset_capture_values import _ASSET_CAPTURE_DEFAULT_DIR
from kait_os_main.services.browser.browser_executable import (
    ISOLATED_BROWSER_EXECUTABLE_ENV,
    IsolatedBrowserExecutable,
    describe_isolated_browser_executable,
)
from kait_os_main.services.browser.local_runtime_settings import (
    browser_downloads_root,
    isolated_executable_environ,
    owner_browser_settings_supported,
)
from kait_os_main.services.browser.user_chrome_relay.browsers import (
    DiscoveredBrowser,
    discover_installed_browsers,
)
from kait_os_main.services.browser.user_chrome_relay.extension_probe import (
    EXTENSION_STATE_INSTALLED,
    ExtensionInstallProbe,
    probe_extension_install,
)
from kait_os_main.services.system.config_provider import BrowserConnectorConfig, browser_allowed_runtimes_denial

# 2 (2026-09-24): the user_chrome row gained its ``connection`` block (approve once, reconnect).
BROWSER_RUNTIME_AVAILABILITY_SCHEMA_VERSION = 2
BROWSER_RUNTIME_ROWS = ("visible", "isolated", "user_chrome")
POLICY_DENIED_REASON = "browser_config.allowed_runtimes"

# Stable reason codes (Studio maps them to text; never parse ``reason`` as prose).
REASON_VISIBLE_CLIENT_SIDE = "visible_availability_client_side"
REASON_ISOLATED_CONFIGURED_EXECUTABLE_MISSING = "isolated_configured_executable_missing"
REASON_ISOLATED_EXECUTABLE_NOT_FOUND = "isolated_executable_not_found"
REASON_USER_CHROME_REQUIRES_LOCAL_BACKEND = "user_chrome_requires_local_backend"
REASON_USER_CHROME_BROWSER_MISSING = "user_chrome_browser_missing"
REASON_USER_CHROME_EXTENSION_DISABLED = "user_chrome_extension_disabled"
REASON_USER_CHROME_EXTENSION_ENABLED_UNKNOWN = "user_chrome_extension_enabled_unknown"
REASON_USER_CHROME_EXTENSION_UNVERIFIED = "user_chrome_extension_unverified"

# Where a collected download is kept (an asset folder, unless the AI names another one).
DOWNLOADS_ASSET_FOLDER = _ASSET_CAPTURE_DEFAULT_DIR

JsonObject = dict[str, object]


def _default_user_chrome_supported() -> bool:
    from kait_os_main.services.browser.user_chrome import user_chrome_supported

    return user_chrome_supported()


def _default_extension_ids() -> frozenset[str]:
    from kait_os_main.services.browser.user_chrome import all_browser_connector_extension_ids

    return all_browser_connector_extension_ids()


def _default_family_extension_ids(family: str) -> frozenset[str]:
    from kait_os_main.services.browser.user_chrome import browser_connector_extension_ids

    return browser_connector_extension_ids(family)


def _default_connect_extension_id() -> str:
    # ``extension.connect_id`` is the id the install card tells the owner to look for after
    # "Load unpacked" of the shipped folder: the manifest key's id, the same in Chrome and
    # Edge. A pairing opens its approval page at the id a profile really has
    # (``user_chrome.choose_connect_page``), so a store install is not described by this.
    from kait_os_main.services.browser.user_chrome import KAIT_BROWSER_CONNECTOR_EXTENSION_ID

    return KAIT_BROWSER_CONNECTOR_EXTENSION_ID


def _default_extension_directory() -> Path | None:
    from kait_os_main.services.browser.connector_extension import resolve_browser_connector_extension_directory

    return resolve_browser_connector_extension_directory()


def _default_probe_extension(browser: DiscoveredBrowser, extension_ids: frozenset[str]) -> ExtensionInstallProbe:
    return probe_extension_install(
        browser_installed=browser.installed,
        user_data_dir=browser.user_data_dir,
        extension_ids=extension_ids,
    )


def _describe_isolated_for_owner(owner_value: str) -> IsolatedBrowserExecutable:
    """The launch's resolution with the owner's pick layered over the process env."""
    return describe_isolated_browser_executable(environ=isolated_executable_environ(owner_value))


@dataclass(frozen=True, slots=True)
class RuntimeAvailabilityProbes:
    """The machine facts this read-model reads; tests replace them, production uses the defaults."""

    isolated_executable: Callable[[], IsolatedBrowserExecutable] = describe_isolated_browser_executable
    user_chrome_supported: Callable[[], bool] = _default_user_chrome_supported
    discover_browsers: Callable[[], tuple[DiscoveredBrowser, ...]] = discover_installed_browsers
    # Every browser's ids (the ``extension.ids`` display) and one browser's ids (its probe).
    extension_ids: Callable[[], frozenset[str]] = _default_extension_ids
    family_extension_ids: Callable[[str], frozenset[str]] = _default_family_extension_ids
    connect_extension_id: Callable[[], str] = _default_connect_extension_id
    extension_directory: Callable[[], Path | None] = _default_extension_directory
    probe_extension: Callable[[DiscoveredBrowser, frozenset[str]], ExtensionInstallProbe] = _default_probe_extension
    # Machine-level settings: only on the owner's own computer (``local_runtime_settings.py``).
    owner_settings_supported: Callable[[], bool] = owner_browser_settings_supported
    isolated_executable_for_owner: Callable[[str], IsolatedBrowserExecutable] = _describe_isolated_for_owner
    downloads_directory: Callable[[], Path] = browser_downloads_root


def runtime_policy_allowed(allowed_runtimes: Iterable[str], runtime: str) -> bool:
    """The tool gate's allowed_runtimes answer for ``browser.open(runtime=<runtime>)``."""
    return browser_allowed_runtimes_denial(list(allowed_runtimes), "open", {"runtime": runtime}) is None


def _row(
    runtime: str,
    *,
    policy_allowed: bool,
    available: bool | None,
    reason: str | None,
    executable: Path | None = None,
    executable_source: str | None = None,
) -> JsonObject:
    return {
        "runtime": runtime,
        "policy_allowed": policy_allowed,
        "policy_reason": None if policy_allowed else POLICY_DENIED_REASON,
        "available": available,
        "reason": reason,
        "executable": str(executable) if executable is not None else None,
        "executable_source": executable_source,
        "configured_executable": None,
        "configured_executable_valid": None,
        "browsers": None,
        "extension": None,
        "connection": None,
    }


def _visible_row(policy_allowed: bool) -> JsonObject:
    # The visible runtime is the Electron browser inside KAIT Desktop. Whether this viewer
    # has it is known to the client (window.kaitDesktop), not to the backend.
    return _row("visible", policy_allowed=policy_allowed, available=None, reason=REASON_VISIBLE_CLIENT_SIDE)


def _isolated_row(policy_allowed: bool, resolved: IsolatedBrowserExecutable) -> JsonObject:
    if resolved.path is None:
        # Browser-Use searches (and may try to install a browser) at launch; KAIT cannot vouch for it.
        available: bool | None = None
        reason: str | None = REASON_ISOLATED_EXECUTABLE_NOT_FOUND
    else:
        available = True
        reason = REASON_ISOLATED_CONFIGURED_EXECUTABLE_MISSING if resolved.configured_valid is False else None
    row = _row(
        "isolated",
        policy_allowed=policy_allowed,
        available=available,
        reason=reason,
        executable=resolved.path,
        executable_source=resolved.source,
    )
    row["configured_executable"] = resolved.configured
    row["configured_executable_valid"] = resolved.configured_valid
    return row


def _profile_payload(probe: ExtensionInstallProbe) -> list[JsonObject]:
    return [
        {
            "directory": profile.directory,
            "extension_installed": profile.installed,
            "extension_enabled": profile.enabled,
            "install_kind": profile.install_kind,
        }
        for profile in probe.profiles
    ]


def _browser_payload(browser: DiscoveredBrowser, probe: ExtensionInstallProbe) -> JsonObject:
    return {
        "family": browser.family,
        "display_name": browser.display_name,
        "browser_installed": browser.installed,
        "executable": str(browser.executable) if browser.executable is not None else None,
        "connect_supported": browser.connect_supported,
        "extension_state": probe.state,
        "extension_enabled": probe.enabled,
        "profiles": _profile_payload(probe),
        "profiles_truncated": probe.profiles_truncated,
    }


def _browser_availability(browser: DiscoveredBrowser, probe: ExtensionInstallProbe) -> tuple[bool | None, str | None]:
    if not browser.installed:
        return False, REASON_USER_CHROME_BROWSER_MISSING
    if probe.state != EXTENSION_STATE_INSTALLED:
        return None, REASON_USER_CHROME_EXTENSION_UNVERIFIED
    if probe.enabled is False:
        return False, REASON_USER_CHROME_EXTENSION_DISABLED
    if probe.enabled is None:
        return None, REASON_USER_CHROME_EXTENSION_ENABLED_UNKNOWN
    return True, None


def _combine_browser_outcomes(outcomes: list[tuple[bool | None, str | None]]) -> tuple[bool | None, str | None]:
    """The best connectable browser decides: any usable one makes the runtime usable, an
    unverified one keeps it "not verified", and only when every one is out is it False."""
    for outcome in outcomes:
        if outcome[0] is True:
            return outcome
    for outcome in outcomes:
        if outcome[0] is None:
            return outcome
    return outcomes[0] if outcomes else (False, REASON_USER_CHROME_BROWSER_MISSING)


def _user_chrome_row(
    policy_allowed: bool, probes: RuntimeAvailabilityProbes, connection: JsonObject | None
) -> JsonObject:
    if not probes.user_chrome_supported():
        row = _row(
            "user_chrome",
            policy_allowed=policy_allowed,
            available=False,
            reason=REASON_USER_CHROME_REQUIRES_LOCAL_BACKEND,
        )
        row["browsers"] = []
        row["connection"] = connection
        return row

    extension_ids = frozenset(probes.extension_ids())
    browsers: list[JsonObject] = []
    outcomes: list[tuple[bool | None, str | None]] = []
    for browser in probes.discover_browsers():
        browser_ids = frozenset(probes.family_extension_ids(browser.family)) if browser.connect_supported else extension_ids
        probe = probes.probe_extension(browser, browser_ids)
        browsers.append(_browser_payload(browser, probe))
        if browser.connect_supported:
            outcomes.append(_browser_availability(browser, probe))

    available, reason = _combine_browser_outcomes(outcomes)
    directory = probes.extension_directory()
    row = _row("user_chrome", policy_allowed=policy_allowed, available=available, reason=reason)
    row["browsers"] = browsers
    row["extension"] = {
        "ids": sorted(extension_ids),
        "connect_id": probes.connect_extension_id(),
        "directory": str(directory) if directory is not None else None,
    }
    row["connection"] = connection
    return row


def _downloads_block(owner_machine: bool, probes: RuntimeAvailabilityProbes) -> JsonObject:
    if not owner_machine:
        return {"directory": None, "directory_exists": None, "asset_folder": DOWNLOADS_ASSET_FOLDER}
    directory = probes.downloads_directory()
    return {"directory": str(directory), "directory_exists": directory.is_dir(), "asset_folder": DOWNLOADS_ASSET_FOLDER}


def build_browser_runtime_availability(
    config: BrowserConnectorConfig,
    *,
    probes: RuntimeAvailabilityProbes | None = None,
    owner_isolated_executable: str | None = None,
    user_chrome_connection: JsonObject | None = None,
) -> JsonObject:
    """The runtime rows for this user's BROWSER_CONFIG on this machine. Blocking file reads: run off the loop.

    ``owner_isolated_executable`` is the owner's saved ``KAIT_BROWSER_ISOLATED_EXECUTABLE`` (user
    env). It is applied, and reported, only when this backend is the owner's own computer.
    ``user_chrome_connection`` is the connector hub's answer for this account (computed by the
    caller on the event loop); None when it was not asked.
    """
    probes = probes or RuntimeAvailabilityProbes()
    allowed_runtimes = list(config.allowed_runtimes)
    allowed = {runtime: runtime_policy_allowed(allowed_runtimes, runtime) for runtime in BROWSER_RUNTIME_ROWS}
    owner_machine = bool(probes.owner_settings_supported())
    owner_value = ((owner_isolated_executable or "").strip() or None) if owner_machine else None
    isolated = probes.isolated_executable_for_owner(owner_value) if owner_value else probes.isolated_executable()
    return {
        "schema_version": BROWSER_RUNTIME_AVAILABILITY_SCHEMA_VERSION,
        "connector_enabled": bool(config.enabled),
        "allowed_runtimes": allowed_runtimes,
        "runtimes": [
            _visible_row(allowed["visible"]),
            _isolated_row(allowed["isolated"], isolated),
            _user_chrome_row(allowed["user_chrome"], probes, user_chrome_connection),
        ],
        "isolated_executable_setting": {
            "env_key": ISOLATED_BROWSER_EXECUTABLE_ENV,
            "owner_editable": owner_machine,
            "owner_value": owner_value,
        },
        "downloads": _downloads_block(owner_machine, probes),
    }


__all__ = [
    "BROWSER_RUNTIME_AVAILABILITY_SCHEMA_VERSION",
    "BROWSER_RUNTIME_ROWS",
    "DOWNLOADS_ASSET_FOLDER",
    "POLICY_DENIED_REASON",
    "REASON_ISOLATED_CONFIGURED_EXECUTABLE_MISSING",
    "REASON_ISOLATED_EXECUTABLE_NOT_FOUND",
    "REASON_USER_CHROME_BROWSER_MISSING",
    "REASON_USER_CHROME_EXTENSION_DISABLED",
    "REASON_USER_CHROME_EXTENSION_ENABLED_UNKNOWN",
    "REASON_USER_CHROME_EXTENSION_UNVERIFIED",
    "REASON_USER_CHROME_REQUIRES_LOCAL_BACKEND",
    "REASON_VISIBLE_CLIENT_SIDE",
    "RuntimeAvailabilityProbes",
    "build_browser_runtime_availability",
    "runtime_policy_allowed",
]
