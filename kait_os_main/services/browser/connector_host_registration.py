"""Registering the browser connector's reconnect helper for this OS user (HKCU only, no admin).

The helper (``kait-browser-host.exe``, crate ``kait_rust_tools/crates/browser-connector-host``) is
the native messaging host ``com.kait.browser_connector``: the extension keeps a
``chrome.runtime.connectNative`` port to it, and it reports the hub's current loopback address from
the endpoint files (``user_chrome_relay/endpoint_file.py``). That is what makes the extension
reconnect by itself after KAIT restarts - no page, no click. Standard shape: Claude Code's
``com.anthropic.claude_code_browser_extension`` and OpenAI's ``com.openai.codexextension`` (measured
on the owner's PC) are registered the same way, per user.

What registration writes, and nothing else:

* the helper, copied content-addressed to ``<root>/host/<sha256[:16]>/kait-browser-host.exe``
  (``<root>`` = ``endpoint_file.browser_connector_root()``); an existing copy is never overwritten -
  a helper a browser is running stays untouched, a new build lands in a new folder;
* the host manifest ``<root>/<host name>.json`` (``allowed_origins`` = every connector extension id
  KAIT accepts - discovery only; the trust itself is pinned to one id);
* the default value of ``HKCU\\Software\\{Microsoft\\Edge, Google\\Chrome, Chromium}\\NativeMessagingHosts\\<host name>``
  = the manifest path. Edge reads Edge, then Chromium, then Chrome; Chrome reads Chrome.

Never HKLM, never a browser's Secure Preferences. When: the owner's first pairing
(``user_chrome.start_browser_pairing``, before the approval page opens) and engine start while an
active pairing exists (``startup/browser_connector_startup.py``) - both idempotent, so the second is
the self-repair. Removal: the NSIS uninstaller (``kait_desktop/scripts/windows-file-associations.ts``)
and :func:`unregister_native_host`.

Tests may only register a test-scoped name (``com.kait.browser_connector.test_<random>``): the
registry writer refuses the production name while pytest runs a test (``PYTEST_CURRENT_TEST``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from kait_os_main.services.browser.connector_host import (
    FAMILY_REGISTRY_HIVES,
    NATIVE_HOST_NAME,
    host_key,
    host_supported,
)

logger = logging.getLogger(__name__)

HOST_EXECUTABLE_NAME = "kait-browser-host.exe"
#: Explicit helper binary (development override); otherwise the packaged resource or cargo's output.
HOST_EXECUTABLE_ENV = "KAIT_BROWSER_CONNECTOR_HOST_EXE"
#: electron-builder copies the helper here inside the app's resources (kait_desktop/package.json).
PACKAGED_HOST_RESOURCE_DIR = "browser_connector_host"
HOST_DESCRIPTION = "KAIT Browser Connector helper"
HOST_DIRNAME = "host"
TEST_HOST_NAME_PREFIX = f"{NATIVE_HOST_NAME}.test_"
SELF_TEST_TIMEOUT_S = 5.0
_DIGEST_DIR = re.compile(r"^[0-9a-f]{16}$")
_EXTENSION_ID = re.compile(r"^[a-p]{32}$")
_HOST_NAME = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)*$")
#: Every hive a supported browser reads, written in this order.
REGISTERED_HIVES: tuple[str, ...] = tuple(dict.fromkeys(h for hives in FAMILY_REGISTRY_HIVES.values() for h in hives))

# Typed reasons a registration did not complete (display-safe).
ERROR_UNSUPPORTED_PLATFORM = "unsupported_platform"
ERROR_SOURCE_MISSING = "helper_binary_missing"
ERROR_NO_EXTENSION_IDS = "no_extension_ids"
ERROR_COPY_FAILED = "helper_copy_failed"
ERROR_MANIFEST_FAILED = "manifest_write_failed"
ERROR_REGISTRY_FAILED = "registry_write_failed"
ERROR_REFUSED_UNDER_TEST = "refused_under_test"


class RegistrationRefusedError(RuntimeError):
    """A registry write this process may not make (the production name while pytest runs)."""


class RegistryAccess(Protocol):
    """Default values of keys under HKEY_CURRENT_USER (the only hive this module ever touches)."""

    def ensure_writable(self, subkey: str) -> None:
        """Raise :class:`RegistrationRefusedError` when ``subkey`` may not be written (checked first)."""
        ...

    def read_default(self, subkey: str) -> str | None: ...

    def write_default(self, subkey: str, value: str) -> None: ...

    def delete_key(self, subkey: str) -> bool: ...


def _allowed_subkey(subkey: str) -> bool:
    return any(subkey.startswith(host_key(hive).rsplit(chr(92), 1)[0] + chr(92)) for hive in REGISTERED_HIVES)


class CurrentUserRegistry:
    """``winreg`` on HKEY_CURRENT_USER, limited to the three NativeMessagingHosts keys."""

    def ensure_writable(self, subkey: str) -> None:
        self._guard(subkey)

    def _guard(self, subkey: str) -> None:
        if not _allowed_subkey(subkey):
            raise RegistrationRefusedError(
                "only HKCU NativeMessagingHosts keys of Edge, Chrome and Chromium are written"
            )
        name = subkey.rsplit(chr(92), 1)[-1]
        if os.environ.get("PYTEST_CURRENT_TEST") and not name.startswith(TEST_HOST_NAME_PREFIX):
            raise RegistrationRefusedError("tests may only register a test-scoped helper name")

    def read_default(self, subkey: str) -> str | None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ) as key:
                value, _kind = winreg.QueryValueEx(key, "")
        except FileNotFoundError:
            return None
        return value if isinstance(value, str) and value else None

    def write_default(self, subkey: str, value: str) -> None:
        import winreg

        self._guard(subkey)
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_WRITE) as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, value)

    def delete_key(self, subkey: str) -> bool:
        import winreg

        self._guard(subkey)
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, subkey)
        except FileNotFoundError:
            return False
        return True


@dataclass(frozen=True, slots=True)
class NativeHostTarget:
    """Where one helper registration lives: the connector root and the host name."""

    root: Path
    host_name: str = NATIVE_HOST_NAME

    def __post_init__(self) -> None:
        if not _HOST_NAME.fullmatch(self.host_name) or len(self.host_name) > 128:
            raise ValueError("a native messaging host name is lowercase letters, digits, _ and dots")

    @property
    def manifest_path(self) -> Path:
        return self.root / f"{self.host_name}.json"

    @property
    def host_dir(self) -> Path:
        return self.root / HOST_DIRNAME

    def keys(self) -> tuple[str, ...]:
        """The HKCU subkeys of this registration, one per hive in :data:`REGISTERED_HIVES`."""
        return tuple(host_key(hive, self.host_name) for hive in REGISTERED_HIVES)


@dataclass(frozen=True, slots=True)
class NativeHostRegistrationResult:
    """What one registration did (display-safe: paths and names only; no secret exists here)."""

    registered: bool
    host_name: str
    reason: str
    manifest_path: str | None = None
    executable: str | None = None
    hives: tuple[str, ...] = ()
    #: True when this call wrote anything (copy, manifest or registry value).
    changed: bool = False
    #: The installed copy answered a ping (it runs on this machine); None when not tried.
    self_test: bool | None = None
    host_version: str | None = None
    error: str | None = None
    checked_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def to_json(self) -> dict[str, object]:
        return {
            "registered": self.registered,
            "host_name": self.host_name,
            "reason": self.reason,
            "hives": list(self.hives),
            "changed": self.changed,
            "self_test": self.self_test,
            "host_version": self.host_version,
            "error": self.error,
            "checked_at": self.checked_at.isoformat(),
        }


# ------------------------------------------------------------------ where the binary comes from
def helper_source_candidates() -> tuple[Path, ...]:
    """Where this installation's helper binary may be, in order."""
    from kait_os_main.core.system.path_provider import get_package_root, is_packaged_runtime

    candidates: list[Path] = []
    override = os.environ.get(HOST_EXECUTABLE_ENV, "").strip()
    if override:
        candidates.append(Path(override).expanduser())
    if is_packaged_runtime():
        # Packaged Desktop: resources/engine/kait_engine.exe beside resources/browser_connector_host/.
        executable_dir = Path(sys.executable).absolute().parent
        candidates.append(executable_dir.parent / PACKAGED_HOST_RESOURCE_DIR / HOST_EXECUTABLE_NAME)
        candidates.append(executable_dir / PACKAGED_HOST_RESOURCE_DIR / HOST_EXECUTABLE_NAME)
    # Source checkout: `cargo build --release -p browser-connector-host` in kait_rust_tools.
    candidates.append(get_package_root().parent / "kait_rust_tools" / "target" / "release" / HOST_EXECUTABLE_NAME)
    return tuple(dict.fromkeys(candidates))


def resolve_helper_source() -> Path | None:
    for candidate in helper_source_candidates():
        if candidate.is_file():
            return candidate
    return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _replace_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def _install_copy(source: Path, target: NativeHostTarget) -> tuple[Path, bool]:
    """The content-addressed copy of ``source`` (created when missing; never overwritten when intact)."""
    digest = _sha256(source)
    destination = target.host_dir / digest[:16] / HOST_EXECUTABLE_NAME
    if destination.is_file() and _sha256(destination) == digest:
        return destination, False
    _replace_bytes(destination, source.read_bytes())
    if _sha256(destination) != digest:
        raise OSError("the helper copy does not match its source")
    return destination, True


def _remove_old_copies(target: NativeHostTarget, keep: Path) -> None:
    """Older helper folders, when no browser is running them (a running one stays until next time)."""
    try:
        folders = [item for item in target.host_dir.iterdir() if item.is_dir() and _DIGEST_DIR.fullmatch(item.name)]
    except OSError:
        return
    for folder in folders:
        if folder == keep.parent:
            continue
        try:
            shutil.rmtree(folder)
        except OSError:
            logger.debug("An older browser connector helper is still in use: %s", folder.name)


def manifest_document(target: NativeHostTarget, executable: Path, extension_ids: Iterable[str]) -> dict[str, object]:
    origins = sorted(
        {
            f"chrome-extension://{extension_id}/"
            for extension_id in extension_ids
            if _EXTENSION_ID.fullmatch(extension_id)
        }
    )
    return {
        "name": target.host_name,
        "description": HOST_DESCRIPTION,
        "path": str(executable),
        "type": "stdio",
        "allowed_origins": origins,
    }


def _write_manifest(target: NativeHostTarget, document: dict[str, object]) -> bool:
    data = (json.dumps(document, indent=2) + "\n").encode("utf-8")
    try:
        if target.manifest_path.read_bytes() == data:
            return False
    except OSError:
        logger.debug("No browser connector helper manifest yet at %s", target.manifest_path)
    _replace_bytes(target.manifest_path, data)
    return True


# ------------------------------------------------------------------------------ self test
def ping_native_host(executable: Path, *, timeout_s: float = SELF_TEST_TIMEOUT_S) -> str | None:
    """Start the helper the way a browser does and ask ``ping``; its ``host_version``, or None."""
    request = json.dumps({"type": "ping", "protocol": 1}).encode("utf-8")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        completed = subprocess.run(
            [str(executable), "chrome-extension://kait-self-test/"],
            input=struct.pack("=I", len(request)) + request,
            capture_output=True,
            timeout=timeout_s,
            check=False,
            creationflags=creationflags,
        )
    except (OSError, subprocess.SubprocessError):
        logger.warning("The browser connector helper did not start for its self test", exc_info=True)
        return None
    output = completed.stdout
    if len(output) < 4:
        return None
    (length,) = struct.unpack("=I", output[:4])
    try:
        answer = json.loads(output[4 : 4 + length].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(answer, dict) or answer.get("type") != "pong":
        return None
    version = answer.get("host_version")
    return version[:32] if isinstance(version, str) and version else "unknown"


# ------------------------------------------------------------------------- register / remove
def register_native_host(
    *,
    target: NativeHostTarget,
    extension_ids: Iterable[str],
    registry: RegistryAccess,
    source: Path | None = None,
    reason: str = "pairing",
    self_test: Callable[[Path], str | None] | None = ping_native_host,
    supported: bool | None = None,
) -> NativeHostRegistrationResult:
    """Copy, describe and register the helper (idempotent; blocking - run it off the event loop)."""
    name = target.host_name
    if not (host_supported() if supported is None else supported):
        return NativeHostRegistrationResult(False, name, reason, error=ERROR_UNSUPPORTED_PLATFORM)
    ids = [extension_id for extension_id in extension_ids if _EXTENSION_ID.fullmatch(extension_id)]
    if not ids:
        return NativeHostRegistrationResult(False, name, reason, error=ERROR_NO_EXTENSION_IDS)
    try:
        # Before any file is written: a registration that may not happen leaves nothing behind.
        for subkey in target.keys():
            registry.ensure_writable(subkey)
    except RegistrationRefusedError:
        return NativeHostRegistrationResult(False, name, reason, error=ERROR_REFUSED_UNDER_TEST)
    binary = source if source is not None else resolve_helper_source()
    if binary is None or not binary.is_file():
        return NativeHostRegistrationResult(False, name, reason, error=ERROR_SOURCE_MISSING)
    try:
        executable, copied = _install_copy(binary, target)
    except OSError:
        logger.warning("The browser connector helper could not be copied", exc_info=True)
        return NativeHostRegistrationResult(False, name, reason, error=ERROR_COPY_FAILED)
    try:
        wrote_manifest = _write_manifest(target, manifest_document(target, executable, ids))
    except OSError:
        logger.warning("The browser connector helper manifest could not be written", exc_info=True)
        return NativeHostRegistrationResult(
            False, name, reason, executable=str(executable), error=ERROR_MANIFEST_FAILED
        )
    manifest = str(target.manifest_path)
    written: list[str] = []
    wrote_keys = False
    try:
        for hive, subkey in zip(REGISTERED_HIVES, target.keys(), strict=True):
            if registry.read_default(subkey) != manifest:
                registry.write_default(subkey, manifest)
                wrote_keys = True
            written.append(hive)
    except RegistrationRefusedError:
        return NativeHostRegistrationResult(
            False, name, reason, manifest, str(executable), tuple(written), error=ERROR_REFUSED_UNDER_TEST
        )
    except OSError:
        logger.warning("The browser connector helper could not be registered", exc_info=True)
        return NativeHostRegistrationResult(
            False, name, reason, manifest, str(executable), tuple(written), error=ERROR_REGISTRY_FAILED
        )
    _remove_old_copies(target, executable)
    version = self_test(executable) if self_test is not None else None
    result = NativeHostRegistrationResult(
        True,
        name,
        reason,
        manifest,
        str(executable),
        tuple(written),
        changed=copied or wrote_manifest or wrote_keys,
        self_test=None if self_test is None else version is not None,
        host_version=version,
    )
    logger.info(
        "Browser connector helper %s (%s): hives=%d changed=%s self_test=%s",
        name,
        reason,
        len(written),
        result.changed,
        result.self_test,
    )
    return result


def unregister_native_host(*, target: NativeHostTarget, registry: RegistryAccess) -> tuple[str, ...]:
    """Remove this registration: its registry keys (only ones naming our manifest), manifest and copies."""
    removed: list[str] = []
    manifest = str(target.manifest_path)
    for hive, subkey in zip(REGISTERED_HIVES, target.keys(), strict=True):
        current = registry.read_default(subkey)
        if (
            current is not None
            and os.path.normcase(current) == os.path.normcase(manifest)
            and registry.delete_key(subkey)
        ):
            removed.append(hive)
    target.manifest_path.unlink(missing_ok=True)
    if target.host_name == NATIVE_HOST_NAME:
        shutil.rmtree(target.host_dir, ignore_errors=True)
    return tuple(removed)


# ------------------------------------------------------------------------- this installation
_LAST_RESULT: NativeHostRegistrationResult | None = None
_LOCK = threading.Lock()


def last_registration() -> NativeHostRegistrationResult | None:
    """The most recent registration attempt of this process (status read-model)."""
    return _LAST_RESULT


def production_target() -> NativeHostTarget:
    from kait_os_main.services.browser.user_chrome_relay.endpoint_file import browser_connector_root

    return NativeHostTarget(browser_connector_root())


def ensure_native_host_registration(reason: str, *, root: Path | None = None) -> NativeHostRegistrationResult:
    """Register (or repair) this user's helper for this installation (blocking).

    Never raises: a helper that cannot be registered leaves automatic reconnect off, which the
    availability read-model reports (``auto_reconnect_reason``); pairing and startup go on.
    """
    global _LAST_RESULT
    from kait_os_main.services.browser.user_chrome import all_browser_connector_extension_ids, user_chrome_supported

    target = NativeHostTarget(root) if root is not None else production_target()
    with _LOCK:
        if not user_chrome_supported():
            result = NativeHostRegistrationResult(False, target.host_name, reason, error=ERROR_UNSUPPORTED_PLATFORM)
        else:
            try:
                result = register_native_host(
                    target=target,
                    extension_ids=all_browser_connector_extension_ids(),
                    registry=CurrentUserRegistry(),
                    reason=reason,
                )
            except Exception as exc:  # the caller's pairing/startup must go on
                logger.warning("Registering the browser connector helper failed", exc_info=True)
                result = NativeHostRegistrationResult(False, target.host_name, reason, error=type(exc).__name__)
        _LAST_RESULT = result
    return result


#: How long a pairing or the startup step waits for the registration (copy + keys + self test).
REGISTRATION_WAIT_S = 10.0


async def ensure_native_host_for_hub(
    endpoint_directory: Path | None, reason: str
) -> NativeHostRegistrationResult | None:
    """Register the helper for the folder a hub publishes its address in (``<root>/endpoints``).

    Only a hub that publishes an endpoint file needs a helper to find it; a hub without one (tests,
    embedded use) registers nothing. Waits at most :data:`REGISTRATION_WAIT_S` and never raises.
    """
    import asyncio

    if endpoint_directory is None:
        return None
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(ensure_native_host_registration, reason, root=endpoint_directory.parent),
            timeout=REGISTRATION_WAIT_S,
        )
    except TimeoutError:
        logger.warning("Registering the browser connector helper took longer than %.0fs", REGISTRATION_WAIT_S)
        return None


__all__ = [
    "ERROR_COPY_FAILED",
    "ERROR_MANIFEST_FAILED",
    "ERROR_NO_EXTENSION_IDS",
    "ERROR_REFUSED_UNDER_TEST",
    "ERROR_REGISTRY_FAILED",
    "ERROR_SOURCE_MISSING",
    "ERROR_UNSUPPORTED_PLATFORM",
    "HOST_EXECUTABLE_ENV",
    "HOST_EXECUTABLE_NAME",
    "PACKAGED_HOST_RESOURCE_DIR",
    "REGISTERED_HIVES",
    "TEST_HOST_NAME_PREFIX",
    "CurrentUserRegistry",
    "NativeHostRegistrationResult",
    "NativeHostTarget",
    "RegistrationRefusedError",
    "REGISTRATION_WAIT_S",
    "RegistryAccess",
    "ensure_native_host_for_hub",
    "ensure_native_host_registration",
    "helper_source_candidates",
    "last_registration",
    "manifest_document",
    "ping_native_host",
    "production_target",
    "register_native_host",
    "resolve_helper_source",
    "unregister_native_host",
]
