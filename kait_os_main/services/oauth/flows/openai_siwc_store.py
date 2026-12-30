"""Windows-local, owner-scoped storage for SIWC registrations (not user Env)."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from uuid import UUID, uuid4


class SIWCStore:
    """DPAPI current Windows user + KAIT owner binding; one writer per local host."""

    def __init__(self, root: Path):
        import msvcrt
        import win32crypt

        self.root = root
        self._dpapi = win32crypt
        root.mkdir(parents=True, exist_ok=True)
        # Keep the handle for the lifetime of the service. Windows releases the lock on exit.
        lease = (root / "writer.lock").open("a+b")
        try:
            lease.seek(0)
            msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
        except BaseException:
            lease.close()
            raise
        self._lease = lease

    def close(self) -> None:
        self._lease.close()

    def _load(self, name: str, default):
        try:
            data = (self.root / name).read_bytes()
        except FileNotFoundError:
            return default
        _, raw = self._dpapi.CryptUnprotectData(data, self._entropy(name), None, None, 1)
        return json.loads(raw)

    @staticmethod
    def _entropy(name: str) -> bytes:
        return f"KAIT/SIWC/1/{name}".encode("ascii")

    def _save(self, name: str, value) -> None:
        raw = json.dumps(value, separators=(",", ":"), allow_nan=False).encode()
        protected = self._dpapi.CryptProtectData(raw, "KAIT SIWC", self._entropy(name), None, None, 1)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".siwc-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(protected)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.root / name)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def host(self) -> str:
        host_id = self._load("host.dpapi", None)
        if host_id is None:
            host_id = f"urn:uuid:{uuid4()}"
            self._save("host.dpapi", host_id)
        if not isinstance(host_id, str) or not host_id.startswith("urn:uuid:") or UUID(host_id[9:]).version != 4:
            raise ValueError("Invalid SIWC host registration")
        return host_id

    @staticmethod
    def _owner_file(owner: UUID) -> str:
        return f"owner-{UUID(str(owner)).hex}.dpapi"

    def read(self, owner: UUID) -> dict:
        data = self._load(self._owner_file(owner), {})
        if not isinstance(data, dict):
            raise ValueError("Invalid SIWC registrations")
        return data

    def write(self, owner: UUID, data: dict) -> None:
        self._save(self._owner_file(owner), data)
