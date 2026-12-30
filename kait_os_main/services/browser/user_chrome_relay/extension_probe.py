"""Is the KAIT Browser Connector installed in a browser's profiles? Read-only and three-valued.

There is no API to ask a browser which extensions it has, and the connector exposes no
``web_accessible_resources`` a page could probe. What a desktop app can honestly do is read
the browser's own profile files, the way other desktop apps with a companion extension do:

* ``<User Data>/<profile>/Secure Preferences`` (and ``Preferences`` as a fallback) keep one
  ``extensions.settings[<id>]`` entry per installed extension. The entry has a ``path``
  (``<id>/<version>`` for a store install, the absolute folder for "Load unpacked") and says
  whether it is turned off: ``disable_reasons`` is an integer list in current Edge/Chrome
  (``[]`` or absent = on), an integer bitmask in older builds (``0`` = on), and very old
  builds used ``state`` (``1`` on, ``0`` off).
* ``<User Data>/<profile>/Extensions/<id>/<version>/manifest.json`` exists for a store install.

These files are the browser's, not KAIT's. ``Secure Preferences`` is signed
(``protection.macs`` / ``super_mac``); a file edited from outside is reset by the browser,
which then turns the edited extensions off. This module therefore only ever opens files for
reading, with a size cap, and never keeps them open.

The answer is three-valued on purpose (:data:`EXTENSION_STATES`):

* ``installed``: a profile's preferences carry an entry with a ``path`` for one of the ids, or
  the store-install folder exists while the preferences could not be read.
* ``unknown``: nothing was seen. That is not "not installed": the browser writes its
  preferences to disk only every few seconds, so a fresh "Load unpacked" install can be
  invisible for a while, and a profile KAIT cannot read says nothing either. Pairing is the
  only certain signal.
* ``browser_missing``: the browser itself is not installed; profiles are not read at all.

"Installed" is per profile. The browser-level answer is "installed in at least one profile";
``profiles`` carries the per-profile facts so Studio can say which.

The connect flow reads the same files for one more answer (:func:`find_extension_installs`,
:func:`read_last_used_profile`): which id is installed in which profile, so the approval page
is opened at the id that profile really has (a store listing gets its own id) and in that
profile. ``Local State`` is the browser's own profile list; it is read for ``profile.last_used``
only, with the same size cap, and never written.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

EXTENSION_STATE_INSTALLED = "installed"
EXTENSION_STATE_UNKNOWN = "unknown"
EXTENSION_STATE_BROWSER_MISSING = "browser_missing"
EXTENSION_STATES = (EXTENSION_STATE_INSTALLED, EXTENSION_STATE_UNKNOWN, EXTENSION_STATE_BROWSER_MISSING)

INSTALL_KIND_STORE = "store"
INSTALL_KIND_UNPACKED = "unpacked"
INSTALL_KIND_OTHER = "other"

# Profile directories a person uses. "Guest Profile" and "System Profile" are excluded.
_PROFILE_DIRECTORY = re.compile(r"^(Default|Profile \d{1,4})$")
MAX_PROFILES = 16
# Current Edge/Chrome preferences are a few hundred KB; anything far larger is not read.
MAX_PREFERENCES_BYTES = 8 * 1024 * 1024
# Extensions/<id>/ normally holds one version folder, two while an update is pending.
_MAX_VERSION_FOLDERS = 8

_PREFERENCE_FILES = ("Secure Preferences", "Preferences")
# The browser-wide state file in the "User Data" directory (``profile.last_used``).
_LOCAL_STATE_FILE = "Local State"
# ManifestLocation values (extensions/common/mojom/manifest.mojom).
_LOCATION_INTERNAL = 1
_LOCATION_UNPACKED = 4
_LOCATION_COMMAND_LINE = 8


@dataclass(frozen=True, slots=True)
class ProfileExtensionState:
    directory: str
    installed: bool
    enabled: bool | None
    install_kind: str | None


@dataclass(frozen=True, slots=True)
class ExtensionInstallProbe:
    state: str
    enabled: bool | None
    profiles: tuple[ProfileExtensionState, ...]
    profiles_truncated: bool


@dataclass(frozen=True, slots=True)
class ExtensionInstallSighting:
    """One extension id seen installed in one profile (the connect flow's page choice)."""

    directory: str
    extension_id: str
    enabled: bool | None
    install_kind: str | None


def _read_bounded_json(path: Path) -> Mapping[str, object] | None:
    """The file's JSON object, or None when it is absent, too large, unreadable or not an object."""
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_PREFERENCES_BYTES + 1)
    except OSError:
        return None
    if len(data) > MAX_PREFERENCES_BYTES:
        return None
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _extension_settings(document: Mapping[str, object]) -> Mapping[str, object] | None:
    extensions = document.get("extensions")
    settings = extensions.get("settings") if isinstance(extensions, dict) else None
    return settings if isinstance(settings, dict) else None


def _preference_entries(
    profile_dir: Path, extension_ids: frozenset[str]
) -> tuple[dict[str, Mapping[str, object]], bool]:
    """Entries per id (``Secure Preferences`` first, ``Preferences`` for ids not found there),
    and whether any preferences file could be read at all."""
    entries: dict[str, Mapping[str, object]] = {}
    readable = False
    for name in _PREFERENCE_FILES:
        missing = [extension_id for extension_id in sorted(extension_ids) if extension_id not in entries]
        if not missing:
            break
        document = _read_bounded_json(profile_dir / name)
        if document is None:
            continue
        readable = True
        settings = _extension_settings(document)
        if settings is None:
            continue
        for extension_id in missing:
            entry = settings.get(extension_id)
            if isinstance(entry, dict):
                entries[extension_id] = entry
    return entries, readable


def _store_folder_present(profile_dir: Path, extension_id: str) -> bool:
    root = profile_dir / "Extensions" / extension_id
    try:
        children = sorted(root.iterdir())[:_MAX_VERSION_FOLDERS]
    except OSError:
        return False
    return any((child / "manifest.json").is_file() for child in children)


def _entry_enabled(entry: Mapping[str, object]) -> bool | None:
    reasons = entry.get("disable_reasons")
    if isinstance(reasons, list):
        return not reasons
    if isinstance(reasons, bool):
        return None
    if isinstance(reasons, int):
        return reasons == 0
    if reasons is not None:
        return None
    state = entry.get("state")
    if isinstance(state, int) and not isinstance(state, bool):
        return state != 0
    # Current builds drop both keys for an extension that is on.
    return True


def _install_kind(entry: Mapping[str, object]) -> str | None:
    location = entry.get("location")
    if not isinstance(location, int) or isinstance(location, bool):
        return None
    if location in (_LOCATION_UNPACKED, _LOCATION_COMMAND_LINE):
        return INSTALL_KIND_UNPACKED
    if location == _LOCATION_INTERNAL:
        return INSTALL_KIND_STORE
    return INSTALL_KIND_OTHER


def _unpacked_folder_missing(entry: Mapping[str, object], install_kind: str | None) -> bool:
    """An unpacked install whose folder is gone: the browser can no longer load it."""
    if install_kind != INSTALL_KIND_UNPACKED:
        return False
    raw_path = entry.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return False
    folder = Path(raw_path.strip())
    return folder.is_absolute() and not (folder / "manifest.json").is_file()


def _probe_install(
    profile_dir: Path,
    extension_id: str,
    entry: Mapping[str, object] | None,
    preferences_readable: bool,
) -> tuple[bool, bool | None, str | None]:
    """(installed, enabled, install_kind) for one extension id in one profile."""
    if entry is not None:
        raw_path = entry.get("path")
        has_path = isinstance(raw_path, str) and bool(raw_path.strip())
        if has_path or _store_folder_present(profile_dir, extension_id):
            kind = _install_kind(entry)
            enabled = False if _unpacked_folder_missing(entry, kind) else _entry_enabled(entry)
            return True, enabled, kind
        # An entry with neither a path nor a folder is a placeholder, not an install.
        return False, None, None
    if not preferences_readable and _store_folder_present(profile_dir, extension_id):
        # The folder is there and nothing contradicts it; on/off cannot be read.
        return True, None, None
    # Readable preferences without an entry outrank a leftover folder (an uninstall the
    # browser has not cleaned up yet), and no evidence at all is simply "not seen".
    return False, None, None


def _combine_enabled(values: list[bool | None]) -> bool | None:
    """On if any install is on, off only if every install is off, otherwise not known."""
    if any(value is True for value in values):
        return True
    if values and all(value is False for value in values):
        return False
    return None


def _probe_profile(profile_dir: Path, extension_ids: frozenset[str]) -> ProfileExtensionState:
    entries, preferences_readable = _preference_entries(profile_dir, extension_ids)
    installs = [
        install
        for install in (
            _probe_install(profile_dir, extension_id, entries.get(extension_id), preferences_readable)
            for extension_id in sorted(extension_ids)
        )
        if install[0]
    ]
    if not installs:
        return ProfileExtensionState(profile_dir.name, False, None, None)
    enabled = _combine_enabled([install[1] for install in installs])
    chosen = next((install for install in installs if install[1] is enabled), installs[0])
    return ProfileExtensionState(profile_dir.name, True, enabled, chosen[2])


def _profile_sort_key(directory: Path) -> tuple[int, int]:
    if directory.name == "Default":
        return (0, 0)
    return (1, int(directory.name.split(" ", 1)[1]))


def _profile_directories(user_data_dir: Path) -> tuple[list[Path], bool]:
    try:
        children = [child for child in user_data_dir.iterdir() if _PROFILE_DIRECTORY.fullmatch(child.name)]
    except OSError:
        return [], False
    directories = sorted((child for child in children if child.is_dir()), key=_profile_sort_key)
    return directories[:MAX_PROFILES], len(directories) > MAX_PROFILES


def probe_extension_install(
    *,
    browser_installed: bool,
    user_data_dir: Path | None,
    extension_ids: Iterable[str],
) -> ExtensionInstallProbe:
    """Read-only answer for one browser: installed / unknown / browser_missing."""
    if not browser_installed:
        return ExtensionInstallProbe(EXTENSION_STATE_BROWSER_MISSING, None, (), False)
    ids = frozenset(str(extension_id) for extension_id in extension_ids if extension_id)
    if user_data_dir is None or not ids:
        return ExtensionInstallProbe(EXTENSION_STATE_UNKNOWN, None, (), False)
    directories, truncated = _profile_directories(user_data_dir)
    profiles = tuple(_probe_profile(directory, ids) for directory in directories)
    installed = [profile for profile in profiles if profile.installed]
    if not installed:
        return ExtensionInstallProbe(EXTENSION_STATE_UNKNOWN, None, profiles, truncated)
    enabled = _combine_enabled([profile.enabled for profile in installed])
    return ExtensionInstallProbe(EXTENSION_STATE_INSTALLED, enabled, profiles, truncated)


def find_extension_installs(
    *,
    user_data_dir: Path | None,
    extension_ids: Iterable[str],
) -> tuple[ExtensionInstallSighting, ...]:
    """Every (profile, id) install the preferences show, in profile order; read-only.

    The same evidence rules as :func:`probe_extension_install`, kept per id: nothing seen is
    an empty answer, never "not installed".
    """
    ids = frozenset(str(extension_id) for extension_id in extension_ids if extension_id)
    if user_data_dir is None or not ids:
        return ()
    directories, _ = _profile_directories(user_data_dir)
    sightings: list[ExtensionInstallSighting] = []
    for directory in directories:
        entries, preferences_readable = _preference_entries(directory, ids)
        for extension_id in sorted(ids):
            installed, enabled, kind = _probe_install(
                directory, extension_id, entries.get(extension_id), preferences_readable
            )
            if installed:
                sightings.append(ExtensionInstallSighting(directory.name, extension_id, enabled, kind))
    return tuple(sightings)


def read_last_used_profile(user_data_dir: Path | None) -> str | None:
    """The profile directory the browser last used (``Local State`` ``profile.last_used``), or None.

    A launch that names no profile opens its URL there. Only person profiles count (the
    same ``Default`` / ``Profile N`` rule as the probe); anything else is "not known".
    """
    if user_data_dir is None:
        return None
    document = _read_bounded_json(user_data_dir / _LOCAL_STATE_FILE)
    profile = document.get("profile") if document is not None else None
    last_used = profile.get("last_used") if isinstance(profile, dict) else None
    if isinstance(last_used, str) and _PROFILE_DIRECTORY.fullmatch(last_used):
        return last_used
    return None


__all__ = [
    "EXTENSION_STATES",
    "EXTENSION_STATE_BROWSER_MISSING",
    "EXTENSION_STATE_INSTALLED",
    "EXTENSION_STATE_UNKNOWN",
    "INSTALL_KIND_OTHER",
    "INSTALL_KIND_STORE",
    "INSTALL_KIND_UNPACKED",
    "MAX_PREFERENCES_BYTES",
    "MAX_PROFILES",
    "ExtensionInstallProbe",
    "ExtensionInstallSighting",
    "ProfileExtensionState",
    "find_extension_installs",
    "probe_extension_install",
    "read_last_used_profile",
]
