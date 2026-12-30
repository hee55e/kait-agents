"""The Chromium browser families KAIT can pair with, where each is installed, and where it keeps profiles.

One table, one discovery path. The connect flow (``user_chrome.connect_user_chrome`` ->
:func:`choose_user_browser` -> :func:`open_connect_page`) and the runtime availability
read-model (``services/browser/runtime_availability.py``) both resolve a family through
:func:`find_browser_executable`, so the status Studio shows and the browser the connect flow
opens cannot disagree.

Discovery is read-only and cheap: the ``App Paths`` registry value (Windows, current user
first), a fixed list of install locations, and ``which`` on Linux. Nothing is launched and no
profile file is opened here; reading profiles for the connector extension is
``extension_probe.py``'s job.

The table is keyed by family, not by product edition: ``chrome`` is Google Chrome stable and
``edge`` is Microsoft Edge stable. Both run the same Chromium extension stack: Edge keeps the
``chrome-extension://`` scheme, the ``chrome.debugger`` API, ``--profile-directory`` and
``minimum_chrome_version`` (measured against msedge.dll 153, 2026-09-23), so connecting to Edge
is a different executable and a different extension-id pin, not a different protocol.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .errors import BrowserNotFoundError

BROWSER_FAMILY_CHROME = "chrome"
BROWSER_FAMILY_EDGE = "edge"

# Families the user_chrome connect flow can open (user_chrome.connect_user_chrome ->
# choose_user_browser -> open_connect_page). A family outside this set would still be
# discovered and probed, but never chosen for a connection.
USER_CHROME_CONNECT_FAMILIES = frozenset({BROWSER_FAMILY_CHROME, BROWSER_FAMILY_EDGE})

# Why the connect flow chose the browser it opened (reported to the owner with the pairing state).
USER_BROWSER_CHOICE_REQUESTED = "requested"
USER_BROWSER_CHOICE_ONLY_INSTALLED = "only_installed"
USER_BROWSER_CHOICE_CONNECTOR_DETECTED = "connector_detected"
USER_BROWSER_CHOICE_TABLE_ORDER = "table_order"

# The word owner-facing messages use when the session's browser is not known.
UNKNOWN_BROWSER_SHORT_NAME = "browser"

# How strongly a browser's profiles show the connector, for choosing between installed
# browsers: 0 = not seen, 1 = installed (on/off not readable), 2 = installed and on.
# A plain bool works too (True = 1).
ConnectorEvidence = Callable[["DiscoveredBrowser"], int]

RegistryReader = Callable[[str], tuple[str, ...]]
"""Default values registered under ``App Paths\\<executable name>``, current user first."""

WhichLookup = Callable[[str], str | None]


@dataclass(frozen=True, slots=True)
class BrowserFamily:
    family: str
    display_name: str
    # How owner-facing sentences name it ("the owner's Edge").
    short_name: str
    # The browser's own extensions page (install and "Allow access to file URLs" steps).
    extensions_page: str
    # Windows: the App Paths key name, then install locations as (env var, path parts).
    windows_app_paths_name: str
    windows_install_locations: tuple[tuple[str, tuple[str, ...]], ...]
    # macOS: the executable inside the .app bundle, tried under /Applications then ~/Applications.
    darwin_app_executable: str
    # Linux: command names resolved with ``which``.
    linux_commands: tuple[str, ...]
    # Where the family keeps its profiles ("User Data" directory).
    windows_user_data: tuple[str, ...]  # under %LOCALAPPDATA%
    darwin_user_data: tuple[str, ...]  # under ~/Library/Application Support
    linux_user_data: tuple[str, ...]  # under $XDG_CONFIG_HOME (default ~/.config)


BROWSER_FAMILIES: Mapping[str, BrowserFamily] = {
    BROWSER_FAMILY_CHROME: BrowserFamily(
        family=BROWSER_FAMILY_CHROME,
        display_name="Google Chrome",
        short_name="Chrome",
        extensions_page="chrome://extensions",
        windows_app_paths_name="chrome.exe",
        windows_install_locations=(
            ("PROGRAMFILES", ("Google", "Chrome", "Application", "chrome.exe")),
            ("PROGRAMFILES(X86)", ("Google", "Chrome", "Application", "chrome.exe")),
            ("LOCALAPPDATA", ("Google", "Chrome", "Application", "chrome.exe")),
        ),
        darwin_app_executable="Google Chrome.app/Contents/MacOS/Google Chrome",
        linux_commands=("google-chrome", "google-chrome-stable"),
        windows_user_data=("Google", "Chrome", "User Data"),
        darwin_user_data=("Google", "Chrome"),
        linux_user_data=("google-chrome",),
    ),
    BROWSER_FAMILY_EDGE: BrowserFamily(
        family=BROWSER_FAMILY_EDGE,
        display_name="Microsoft Edge",
        short_name="Edge",
        extensions_page="edge://extensions",
        windows_app_paths_name="msedge.exe",
        windows_install_locations=(
            ("PROGRAMFILES(X86)", ("Microsoft", "Edge", "Application", "msedge.exe")),
            ("PROGRAMFILES", ("Microsoft", "Edge", "Application", "msedge.exe")),
            ("LOCALAPPDATA", ("Microsoft", "Edge", "Application", "msedge.exe")),
        ),
        darwin_app_executable="Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        linux_commands=("microsoft-edge", "microsoft-edge-stable"),
        windows_user_data=("Microsoft", "Edge", "User Data"),
        darwin_user_data=("Microsoft Edge",),
        linux_user_data=("microsoft-edge",),
    ),
}

# The public ``browser`` values of browser.open(runtime='user_chrome'), in table order.
USER_BROWSER_FAMILIES: tuple[str, ...] = tuple(
    family for family in BROWSER_FAMILIES if family in USER_CHROME_CONNECT_FAMILIES
)


@dataclass(frozen=True, slots=True)
class DiscoveredBrowser:
    """One known family on this machine; ``executable`` is None when it is not installed."""

    family: str
    display_name: str
    executable: Path | None
    user_data_dir: Path | None
    connect_supported: bool

    @property
    def installed(self) -> bool:
        return self.executable is not None


@dataclass(frozen=True, slots=True)
class UserBrowserTarget:
    """The browser one user_chrome connection opens, and why it was the one chosen.

    ``user_data_dir`` is where that browser keeps its profiles (None when unknown); the
    connect flow reads it, read-only, to open the approval page in the profile that has
    the connector (``user_chrome.choose_connect_page``).
    """

    family: str
    display_name: str
    executable: Path
    choice: str
    user_data_dir: Path | None = None

    @property
    def short_name(self) -> str:
        return BROWSER_FAMILIES[self.family].short_name

    @property
    def extensions_page(self) -> str:
        return BROWSER_FAMILIES[self.family].extensions_page


def read_app_paths_registry(executable_name: str) -> tuple[str, ...]:
    """``App Paths`` default values for an executable, HKCU before HKLM (read-only access)."""
    if sys.platform != "win32":
        return ()
    import winreg

    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{executable_name}"
    values: list[str] = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as key:
                value, _ = winreg.QueryValueEx(key, "")
        except OSError:
            continue
        if isinstance(value, str) and value.strip():
            values.append(value)
    return tuple(values)


def _family(family: str) -> BrowserFamily:
    try:
        return BROWSER_FAMILIES[family]
    except KeyError:
        raise ValueError(f"unknown browser family: {family!r}") from None


def _file_or_none(value: str | os.PathLike[str] | None) -> Path | None:
    if not value:
        return None
    candidate = Path(str(value).strip().strip('"'))
    return candidate if candidate.is_file() else None


def find_browser_executable(
    family: str,
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    registry: RegistryReader | None = None,
    which: WhichLookup | None = None,
    home: Path | None = None,
) -> Path | None:
    """The installed executable of one browser family, or None.

    Windows order: the App Paths registration (current user, then machine), then the fixed
    install locations in table order. macOS: /Applications, then ~/Applications. Linux: the
    command names in table order on PATH.
    """
    spec = _family(family)
    platform = platform or sys.platform
    environ = os.environ if environ is None else environ
    if platform == "win32":
        reader = read_app_paths_registry if registry is None else registry
        for registered in reader(spec.windows_app_paths_name):
            if (found := _file_or_none(registered)) is not None:
                return found
        for env_name, parts in spec.windows_install_locations:
            base = environ.get(env_name)
            if base and (found := _file_or_none(Path(base).joinpath(*parts))) is not None:
                return found
        return None
    if platform == "darwin":
        home_dir = Path.home() if home is None else home
        for applications in (Path("/Applications"), home_dir / "Applications"):
            if (found := _file_or_none(applications / spec.darwin_app_executable)) is not None:
                return found
        return None
    lookup = shutil.which if which is None else which
    for command in spec.linux_commands:
        if (found := _file_or_none(lookup(command))) is not None:
            return found
    return None


def require_browser_executable(
    family: str,
    *,
    find: Callable[[str], Path | None] | None = None,
) -> Path:
    """The installed executable of one family, or :class:`BrowserNotFoundError` naming it."""
    spec = _family(family)
    found = (find or find_browser_executable)(family)
    if found is None:
        raise BrowserNotFoundError(f"{spec.display_name} was not found on this computer", family=family)
    return found


def browser_user_data_dir(
    family: str,
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path | None:
    """The family's "User Data" directory when it exists on this machine."""
    spec = _family(family)
    platform = platform or sys.platform
    environ = os.environ if environ is None else environ
    home_dir = Path.home() if home is None else home
    if platform == "win32":
        local = environ.get("LOCALAPPDATA")
        candidate = Path(local).joinpath(*spec.windows_user_data) if local else None
    elif platform == "darwin":
        candidate = home_dir.joinpath("Library", "Application Support", *spec.darwin_user_data)
    else:
        config_home = environ.get("XDG_CONFIG_HOME") or str(home_dir / ".config")
        candidate = Path(config_home).joinpath(*spec.linux_user_data)
    return candidate if candidate is not None and candidate.is_dir() else None


def discover_installed_browsers(
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    registry: RegistryReader | None = None,
    which: WhichLookup | None = None,
    home: Path | None = None,
) -> tuple[DiscoveredBrowser, ...]:
    """One entry per known family, in table order, whether or not it is installed."""
    discovered: list[DiscoveredBrowser] = []
    for family, spec in BROWSER_FAMILIES.items():
        executable = find_browser_executable(
            family, platform=platform, environ=environ, registry=registry, which=which, home=home
        )
        discovered.append(
            DiscoveredBrowser(
                family=family,
                display_name=spec.display_name,
                executable=executable,
                user_data_dir=browser_user_data_dir(family, platform=platform, environ=environ, home=home),
                connect_supported=family in USER_CHROME_CONNECT_FAMILIES,
            )
        )
    return tuple(discovered)


def normalize_user_browser_family(value: object) -> str | None:
    """A public ``browser`` value as a connectable family; None means "not chosen".

    Anything else is a ``ValueError`` naming the accepted values, so an unsupported browser
    is never silently replaced by another one.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"browser must be one of {', '.join(USER_BROWSER_FAMILIES)}")
    normalized = value.strip().lower()
    if not normalized:
        return None
    if normalized not in USER_CHROME_CONNECT_FAMILIES:
        raise ValueError(f"browser must be one of {', '.join(USER_BROWSER_FAMILIES)}, not {value.strip()!r}")
    return normalized


def _connectable_names() -> str:
    return " or ".join(BROWSER_FAMILIES[family].display_name for family in USER_BROWSER_FAMILIES)


def _target(browser: DiscoveredBrowser, choice: str) -> UserBrowserTarget:
    assert browser.executable is not None
    return UserBrowserTarget(browser.family, browser.display_name, browser.executable, choice, browser.user_data_dir)


def choose_user_browser(
    requested: object,
    discovered: Iterable[DiscoveredBrowser],
    *,
    connector_detected: ConnectorEvidence,
) -> UserBrowserTarget:
    """Which installed browser one user_chrome connection opens.

    1. An explicit ``requested`` family is used or refused - never swapped for another one.
    2. Otherwise the only installed connectable browser.
    3. Otherwise the one whose profiles show the KAIT Browser Connector most strongly
       (``connector_detected``, a read-only profile probe ranked like
       :data:`ConnectorEvidence`; called only when step 2 is ambiguous). "Installed and on"
       beats "installed, on/off not readable" - the same order the runtime availability
       read-model uses to say the runtime is usable, so the badge and the connection agree.
    4. Otherwise table order (Google Chrome first): the connection before Edge was supported.

    The choice is reported with the pairing state, so the owner sees which browser to look at.
    """
    family = normalize_user_browser_family(requested)
    connectable = [browser for browser in discovered if browser.connect_supported]
    if family is not None:
        match = next((browser for browser in connectable if browser.family == family and browser.executable), None)
        if match is None or match.executable is None:
            raise BrowserNotFoundError(f"{_family(family).display_name} was not found on this computer", family=family)
        return _target(match, USER_BROWSER_CHOICE_REQUESTED)
    installed = [browser for browser in connectable if browser.executable is not None]
    if not installed:
        raise BrowserNotFoundError(f"Neither {_connectable_names()} was found on this computer")
    if len(installed) == 1:
        return _target(installed[0], USER_BROWSER_CHOICE_ONLY_INSTALLED)
    evidence = [(int(connector_detected(browser)), browser) for browser in installed]
    strongest = max(rank for rank, _ in evidence)
    detected = [browser for rank, browser in evidence if strongest > 0 and rank == strongest]
    if len(detected) == 1:
        return _target(detected[0], USER_BROWSER_CHOICE_CONNECTOR_DETECTED)
    return _target((detected or installed)[0], USER_BROWSER_CHOICE_TABLE_ORDER)


# Process names of each family's browser (the main executable; child processes share it).
_BROWSER_PROCESS_NAMES: Mapping[str, frozenset[str]] = {
    BROWSER_FAMILY_CHROME: frozenset({"chrome.exe", "google chrome", "chrome", "google-chrome", "google-chrome-stable"}),
    BROWSER_FAMILY_EDGE: frozenset({"msedge.exe", "microsoft edge", "msedge", "microsoft-edge", "microsoft-edge-stable"}),
}


def browser_process_running(family: str) -> bool | None:
    """Is this family's browser running for the current OS user? None when that cannot be told.

    Read-only (process list only; nothing is started, signalled or opened). Processes of other OS
    users are not counted: KAIT can only ever reach the owner's own browser.
    """
    names = _BROWSER_PROCESS_NAMES.get(family)
    if names is None:
        return None
    try:
        import psutil

        me = psutil.Process().username()
        for process in psutil.process_iter(["name", "username"]):
            info = process.info
            name = str(info.get("name") or "").lower()
            if name in names and info.get("username") == me:
                return True
        return False
    except Exception:
        return None


def owner_browser_short_name(family: str | None) -> str:
    """How an owner-facing sentence names the session's browser ("Edge"), or a neutral word."""
    spec = BROWSER_FAMILIES.get(family or "")
    return spec.short_name if spec is not None else UNKNOWN_BROWSER_SHORT_NAME


def open_connect_page(
    connect_url: str,
    *,
    family: str,
    executable: str | os.PathLike[str] | None = None,
    profile_directory: str | None = None,
) -> None:
    """Open the extension connect page in the owner's running browser of ``family``.

    ``chrome-extension://`` URLs have no OS protocol handler, so the page cannot be opened
    through the default-browser mechanism: it is passed to the browser executable, which
    forwards it to the already running browser process (and so to the profile the owner is
    signed into). Edge keeps the ``chrome-extension://`` scheme and ``--profile-directory``.

    ``connect_url`` carries the one-time pairing token. It is passed as a process argument
    (visible to same-user processes while the launcher runs); the token is single-use and
    useless without the owner's approval.
    """
    if not connect_url.startswith("chrome-extension://"):
        raise ValueError("connect_url must be a chrome-extension:// URL")
    spec = _family(family)
    browser = Path(executable) if executable is not None else require_browser_executable(family)
    if not browser.is_file():
        raise BrowserNotFoundError(f"{spec.display_name} executable does not exist: {browser}", family=family)
    args = [str(browser)]
    if profile_directory:
        args.append(f"--profile-directory={profile_directory}")
    args.append(connect_url)
    kwargs: dict[str, object] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(args, **kwargs)  # noqa: S603 - fixed executable, no shell


__all__ = [
    "BROWSER_FAMILIES",
    "BROWSER_FAMILY_CHROME",
    "BROWSER_FAMILY_EDGE",
    "UNKNOWN_BROWSER_SHORT_NAME",
    "USER_BROWSER_CHOICE_CONNECTOR_DETECTED",
    "USER_BROWSER_CHOICE_ONLY_INSTALLED",
    "USER_BROWSER_CHOICE_REQUESTED",
    "USER_BROWSER_CHOICE_TABLE_ORDER",
    "USER_BROWSER_FAMILIES",
    "USER_CHROME_CONNECT_FAMILIES",
    "BrowserFamily",
    "ConnectorEvidence",
    "DiscoveredBrowser",
    "RegistryReader",
    "UserBrowserTarget",
    "WhichLookup",
    "browser_process_running",
    "browser_user_data_dir",
    "choose_user_browser",
    "discover_installed_browsers",
    "find_browser_executable",
    "normalize_user_browser_family",
    "open_connect_page",
    "owner_browser_short_name",
    "read_app_paths_registry",
    "require_browser_executable",
]
