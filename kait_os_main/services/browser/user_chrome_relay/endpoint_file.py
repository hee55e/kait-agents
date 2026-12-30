"""Where a running KAIT hub can be found on this computer (discovery only - no secrets).

The hub listens on an ephemeral loopback port. It writes one small JSON file per KAIT
installation under the browser-connector folder; the native messaging helper
(``com.kait.browser_connector``) watches that folder and hands the extension the fresh entries,
so the extension reconnects on its own after KAIT or the browser restarts. The file names only
the WebSocket address and a boot id: authenticating the hub is the control protocol's job
(the hub proves possession of the pairing key first, ``connector_crypto``), so a stale file or a
port taken over by another process can never obtain a session.

Layout (``browser_connector_root()``)::

    Windows  %LOCALAPPDATA%\\KAIT\\BrowserConnector\\endpoints\\<install_id>.json
    macOS    ~/Library/Application Support/KAIT/BrowserConnector/endpoints/<install_id>.json
    Linux    $XDG_STATE_HOME/kait/browser-connector/endpoints/<install_id>.json

File: ``{"schema":1, "install_id", "ws", "boot_id", "pid", "client_name", "started_at",
"heartbeat_at"}`` (at most 4096 bytes, epoch seconds). It is written to a temporary file and
moved into place with ``os.replace``; the heartbeat rewrites it every 30 seconds. On shutdown the
file is removed only when it still carries this process's boot id - after a hot reload the new
process has already replaced it. Readers drop entries whose heartbeat is older than 90 seconds or
more than 60 seconds in the future, whose address is not loopback, has no explicit port, or whose
path is not ``/connector``.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .connector_crypto import is_identifier, new_identifier
from .hub_protocol import CONNECTOR_WS_PATH

BROWSER_CONNECTOR_DIR_ENV = "KAIT_BROWSER_CONNECTOR_DIR"
ENDPOINT_SCHEMA = 1
MAX_ENDPOINT_FILE_BYTES = 4096
ENDPOINT_HEARTBEAT_INTERVAL_S = 30.0
ENDPOINT_STALE_AFTER_S = 90.0
ENDPOINT_MAX_FUTURE_S = 60.0
INSTALL_ID_FILENAME = "install_id"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})


def browser_connector_root(
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """The per-user folder shared by the hub, the native helper and its registration."""
    environ = os.environ if environ is None else environ
    override = (environ.get(BROWSER_CONNECTOR_DIR_ENV) or "").strip()
    if override:
        return Path(override)
    platform = platform or sys.platform
    home_dir = Path.home() if home is None else home
    if platform == "win32":
        local = environ.get("LOCALAPPDATA")
        base = Path(local) if local else home_dir / "AppData" / "Local"
        return base / "KAIT" / "BrowserConnector"
    if platform == "darwin":
        return home_dir / "Library" / "Application Support" / "KAIT" / "BrowserConnector"
    state_home = environ.get("XDG_STATE_HOME") or str(home_dir / ".local" / "state")
    return Path(state_home) / "kait" / "browser-connector"


def endpoints_directory(root: Path | None = None) -> Path:
    return (root or browser_connector_root()) / "endpoints"


def load_or_create_install_id(directory: Path) -> str:
    """This KAIT installation's identifier (22 characters), created once under ``directory``.

    ``directory`` is ``<app data root>/browser_connector``: the installation, not the machine, is
    what a trust is bound to - a reinstall that wipes app data starts with new trusts.
    """
    path = directory / INSTALL_ID_FILENAME
    try:
        existing = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        existing = ""
    if is_identifier(existing):
        return existing
    directory.mkdir(parents=True, exist_ok=True)
    install_id = new_identifier()
    temporary = path.with_name(f".{INSTALL_ID_FILENAME}.{os.getpid()}.tmp")
    temporary.write_bytes(install_id.encode("ascii"))
    os.replace(temporary, path)
    return install_id


def valid_hub_ws_url(value: object) -> bool:
    """Loopback, explicit port, ``/connector`` and nothing else."""
    if not isinstance(value, str) or len(value) > 256:
        return False
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "ws"
        and parts.hostname in _LOOPBACK_HOSTS
        and port is not None
        and 0 < port < 65536
        and parts.path == CONNECTOR_WS_PATH
        and not parts.query
        and not parts.fragment
        and parts.username is None
        and parts.password is None
    )


@dataclass(frozen=True, slots=True)
class EndpointRecord:
    install_id: str
    ws: str
    boot_id: str
    pid: int
    client_name: str
    started_at: int
    heartbeat_at: int

    def to_json(self) -> dict[str, object]:
        return {
            "schema": ENDPOINT_SCHEMA,
            "install_id": self.install_id,
            "ws": self.ws,
            "boot_id": self.boot_id,
            "pid": self.pid,
            "client_name": self.client_name,
            "started_at": self.started_at,
            "heartbeat_at": self.heartbeat_at,
        }

    def fresh(self, now: float) -> bool:
        age = now - self.heartbeat_at
        return -ENDPOINT_MAX_FUTURE_S <= age <= ENDPOINT_STALE_AFTER_S and valid_hub_ws_url(self.ws)


def parse_endpoint(data: bytes) -> EndpointRecord | None:
    """One endpoint file, or None when it is oversized or malformed (the helper applies the same rules)."""
    if len(data) > MAX_ENDPOINT_FILE_BYTES:
        return None
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(document, dict) or document.get("schema") != ENDPOINT_SCHEMA:
        return None
    install_id, ws, boot_id = document.get("install_id"), document.get("ws"), document.get("boot_id")
    pid, client_name = document.get("pid"), document.get("client_name")
    started_at, heartbeat_at = document.get("started_at"), document.get("heartbeat_at")
    if not (is_identifier(install_id) and is_identifier(boot_id) and valid_hub_ws_url(ws)):
        return None
    if not isinstance(client_name, str) or not 0 < len(client_name) <= 40:
        return None
    for number in (pid, started_at, heartbeat_at):
        if not isinstance(number, int) or isinstance(number, bool) or number < 0:
            return None
    assert isinstance(install_id, str) and isinstance(ws, str) and isinstance(boot_id, str)
    assert isinstance(pid, int) and isinstance(started_at, int) and isinstance(heartbeat_at, int)
    return EndpointRecord(install_id, ws, boot_id, pid, client_name, started_at, heartbeat_at)


class EndpointFile:
    """The endpoint file of one running hub (owned by that hub for its lifetime)."""

    def __init__(
        self,
        directory: Path,
        *,
        install_id: str,
        ws_url: str,
        client_name: str = "KAIT",
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not is_identifier(install_id):
            raise ValueError("install_id must be a 22 character identifier")
        if not valid_hub_ws_url(ws_url):
            raise ValueError("ws_url must be ws://127.0.0.1:<port>/connector")
        self.directory = directory
        self.path = directory / f"{install_id}.json"
        self.boot_id = new_identifier()
        self._clock = clock
        started = int(clock())
        self._record = EndpointRecord(install_id, ws_url, self.boot_id, os.getpid(), client_name, started, started)

    @property
    def record(self) -> EndpointRecord:
        return self._record

    def write(self) -> None:
        """Create or refresh the file atomically (a reader never sees half a file)."""
        self._record = EndpointRecord(
            self._record.install_id,
            self._record.ws,
            self._record.boot_id,
            self._record.pid,
            self._record.client_name,
            self._record.started_at,
            int(self._clock()),
        )
        payload = json.dumps(self._record.to_json(), separators=(",", ":")).encode("utf-8")
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = self.directory / f".{self.path.stem}.{self.boot_id}.tmp"
        temporary.write_bytes(payload)
        os.replace(temporary, self.path)

    def remove(self) -> bool:
        """Delete the file if it is still this hub's (a newer process may already own the name)."""
        try:
            current = parse_endpoint(self.path.read_bytes())
        except OSError:
            return False
        if current is None or current.boot_id != self.boot_id:
            return False
        try:
            self.path.unlink()
        except OSError:
            return False
        return True


__all__ = [
    "BROWSER_CONNECTOR_DIR_ENV",
    "ENDPOINT_HEARTBEAT_INTERVAL_S",
    "ENDPOINT_MAX_FUTURE_S",
    "ENDPOINT_SCHEMA",
    "ENDPOINT_STALE_AFTER_S",
    "MAX_ENDPOINT_FILE_BYTES",
    "EndpointFile",
    "EndpointRecord",
    "browser_connector_root",
    "endpoints_directory",
    "load_or_create_install_id",
    "parse_endpoint",
    "valid_hub_ws_url",
]
