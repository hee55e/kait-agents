"""The browser connector's native messaging helper, as KAIT sees it (the read side).

Standard shape (Claude Code's ``com.anthropic.claude_code_browser_extension``, OpenAI's
``com.openai.codexextension``): a local desktop app and its browser extension find each other
through a native messaging host registered per user. KAIT's helper is
``com.kait.browser_connector``: the extension connects to it, and it hands over the hub's
current loopback address (``user_chrome_relay/endpoint_file.py``), so the extension reconnects on
its own after KAIT restarts. Registration lives only under HKCU (no admin) and never in a
browser's Secure Preferences.

This module answers one question for the availability read-model and the connect flow: is the
helper registered for this user, and is its manifest intact (right name, the executable exists and,
for KAIT's content-addressed copy, still hashes to its folder name)? It only reads the registry and
the files. Writing belongs to ``connector_host_registration.py`` (first pairing, engine-start
repair) and removal to the NSIS uninstaller; the helper binary is
``kait_rust_tools/crates/browser-connector-host``. Without a registration the answer is honestly
"not registered", and the owner reconnects with Studio's [다시 연결] after a KAIT restart.

Browsers read these keys (HKCU, each followed by ``\\NativeMessagingHosts\\<name>``):

* Microsoft Edge: ``Software\\Microsoft\\Edge``, then ``Software\\Chromium``, then
  ``Software\\Google\\Chrome`` (measured on this PC with OpenAI's helper, which is registered
  under the Chrome key only and is still started by msedge.exe);
* Google Chrome: ``Software\\Google\\Chrome``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

NATIVE_HOST_NAME = "com.kait.browser_connector"
_KEY_SEPARATOR = chr(92)  # a single backslash: registry key paths
_EDGE_HIVE = _KEY_SEPARATOR.join(("Software", "Microsoft", "Edge"))
_CHROMIUM_HIVE = _KEY_SEPARATOR.join(("Software", "Chromium"))
_CHROME_HIVE = _KEY_SEPARATOR.join(("Software", "Google", "Chrome"))
#: The HKCU hives each browser family reads, in the order it reads them.
FAMILY_REGISTRY_HIVES: dict[str, tuple[str, ...]] = {
    "edge": (_EDGE_HIVE, _CHROMIUM_HIVE, _CHROME_HIVE),
    "chrome": (_CHROME_HIVE,),
}
_MANIFEST_MAX_BYTES = 64 * 1024

#: Reads the default value of ``HKEY_CURRENT_USER\<subkey>``; None when the key does not exist.
RegistryReader = Callable[[str], "str | None"]


def host_key(hive: str, host_name: str = NATIVE_HOST_NAME) -> str:
    """The HKCU subkey a browser reading ``hive`` looks up for KAIT's helper."""
    return _KEY_SEPARATOR.join((hive, "NativeMessagingHosts", host_name))


def host_supported() -> bool:
    """Only the Windows helper exists; other platforms report ``supported=false`` honestly."""
    return sys.platform == "win32"


def _read_hkcu_default(subkey: str) -> str | None:
    import winreg  # Windows only; callers check host_supported() first.

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ) as key:
            value, _kind = winreg.QueryValueEx(key, "")
    except FileNotFoundError:
        return None
    return value if isinstance(value, str) and value else None


@dataclass(frozen=True, slots=True)
class HostRegistration:
    """What the registry and the helper's manifest say (display-safe; no secret exists here)."""

    supported: bool
    #: True: a hive some asked-about browser reads names this helper. None: not checked
    #: (unsupported platform) or the registry could not be read.
    registered: bool | None
    #: False only when a registered manifest is broken (wrong name, missing executable, a
    #: content-addressed copy that no longer matches its hash). True is never claimed here: only a
    #: real round trip (the extension's ``host_ok``, or the registration's self test) proves the
    #: helper answers.
    manifest_ok: bool | None
    checked_at: datetime | None
    hives: tuple[str, ...] = field(default=())
    #: Per browser family asked about: does a hive that browser reads name the helper?
    families: dict[str, bool] = field(default_factory=dict)

    def registered_for(self, family: str) -> bool | None:
        if not self.supported or self.registered is None:
            return None
        return self.families.get(family, False)


def _copy_intact(executable: Path) -> bool:
    """KAIT's copy lives in ``host/<sha256[:16]>/``: it must still hash to that name."""
    folder = executable.parent.name
    if executable.parent.parent.name != "host" or len(folder) != 16 or any(c not in "0123456789abcdef" for c in folder):
        return True  # not a KAIT copy (e.g. a development override): existence is all we can check
    digest = hashlib.sha256()
    try:
        with executable.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 16), b""):
                digest.update(chunk)
    except OSError:
        return False
    return digest.hexdigest()[:16] == folder


def _manifest_ok(manifest_path: Path, host_name: str = NATIVE_HOST_NAME) -> bool:
    try:
        raw = manifest_path.read_bytes()[: _MANIFEST_MAX_BYTES + 1]
    except OSError:
        return False
    if len(raw) > _MANIFEST_MAX_BYTES:
        return False
    try:
        document = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return False
    if not isinstance(document, dict) or document.get("name") != host_name or document.get("type") != "stdio":
        return False
    origins = document.get("allowed_origins")
    if not isinstance(origins, list) or not origins:
        return False
    executable = document.get("path")
    if not isinstance(executable, str) or not executable:
        return False
    target = Path(executable)
    if not target.is_absolute():
        target = manifest_path.parent / target
    return target.is_file() and _copy_intact(target)


def probe_host_registration(
    families: Iterable[str],
    *,
    reader: RegistryReader | None = None,
    supported: bool | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    host_name: str = NATIVE_HOST_NAME,
) -> HostRegistration:
    """Read-only: is the helper registered for ``families`` (blocking; run off the loop)."""
    is_supported = host_supported() if supported is None else supported
    if not is_supported:
        return HostRegistration(supported=False, registered=None, manifest_ok=None, checked_at=None)
    read = reader or _read_hkcu_default
    asked = [family for family in dict.fromkeys(families) if family in FAMILY_REGISTRY_HIVES] or ["chrome"]
    hives: list[str] = []
    for family in asked:
        hives.extend(hive for hive in FAMILY_REGISTRY_HIVES[family] if hive not in hives)
    found: list[str] = []
    healthy: list[bool] = []
    try:
        for hive in hives:
            value = read(host_key(hive, host_name))
            if value is None:
                continue
            found.append(hive)
            healthy.append(_manifest_ok(Path(value), host_name))
    except OSError:
        logger.debug("The browser connector helper registration could not be read", exc_info=True)
        return HostRegistration(supported=True, registered=None, manifest_ok=None, checked_at=now())
    per_family = {family: any(hive in found for hive in FAMILY_REGISTRY_HIVES[family]) for family in asked}
    if not found:
        return HostRegistration(supported=True, registered=False, manifest_ok=None, checked_at=now(), families=per_family)
    return HostRegistration(
        supported=True,
        registered=True,
        manifest_ok=None if all(healthy) else False,
        checked_at=now(),
        hives=tuple(found),
        families=per_family,
    )


__all__ = [
    "FAMILY_REGISTRY_HIVES",
    "NATIVE_HOST_NAME",
    "HostRegistration",
    "RegistryReader",
    "host_key",
    "host_supported",
    "probe_host_registration",
]
