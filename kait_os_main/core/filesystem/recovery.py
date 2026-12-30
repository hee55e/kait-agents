"""One prepared native file operation. No grants are accepted from tool arguments or context JSON."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RECOVERY_ACTIONS = {
    'recovery_list': 'read',
    'recovery_restore': 'overwrite',
    'recovery_discard': 'delete',
}
MAX_FILES = 20
MAX_FILE_BYTES = 1 << 20
MAX_BATCH_BYTES = 4 << 20


class RecoveryDeniedError(PermissionError):
    """Keep platform errors, plaintext and storage locations out of public errors."""

    def __init__(self, code: str = 'unavailable') -> None:
        super().__init__(f'file_recovery.{code}')


@dataclass(frozen=True, slots=True)
class RecoveryRequest:
    subject: str
    action: str
    paths: tuple[Path, ...]
    versions: tuple[str | None, ...] = ()
    receipt: str | None = None


@dataclass(slots=True)
class FileRecovery:
    request: RecoveryRequest
    originals: dict[Path, bytes | None]
    perform: Callable[[dict[Path, bytes] | None], Awaitable[dict[str, Any]]]
    used: bool = False
    closed: bool = False

    def original(self, path: Path) -> bytes | None:
        if self.closed or path not in self.originals:
            raise RecoveryDeniedError('scope_changed')
        return self.originals[path]

    async def execute(self, changes: dict[Path, bytes] | None = None) -> dict[str, Any]:
        if self.used or self.closed:
            raise RecoveryDeniedError('spent')
        if self.request.action in RECOVERY_ACTIONS:
            if changes is not None:
                raise RecoveryDeniedError('scope_changed')
        elif (not changes or tuple(changes) != self.request.paths
              or any(not isinstance(v, bytes) or len(v) > MAX_FILE_BYTES for v in changes.values())
              or sum(map(len, changes.values())) > MAX_BATCH_BYTES):
            raise RecoveryDeniedError('scope_or_size')
        self.used = True
        return await self.perform(changes)


# This lives only across the authorized dispatch, never in a checkpoint or child grant.
_ACTIVE: ContextVar[FileRecovery | None] = ContextVar('native_file_recovery', default=None)


def active_recovery() -> FileRecovery | None:
    recovery = _ACTIVE.get()
    if recovery is not None and recovery.closed:
        raise RecoveryDeniedError('expired')
    return recovery


@contextmanager
def recovery_dispatch(recovery: FileRecovery | None) -> Iterator[None]:
    token = _ACTIVE.set(recovery)
    try:
        yield
    finally:
        if recovery is not None:
            recovery.closed = True
            recovery.originals.clear()
        _ACTIVE.reset(token)
