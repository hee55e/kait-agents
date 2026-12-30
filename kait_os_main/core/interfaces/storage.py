"""
Storage Interface (Core contract)

Object-storage style contract for key-based storage backends.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Protocol, TypedDict, runtime_checkable
from contextlib import asynccontextmanager


class StorageStat(TypedDict):
    size: int
    mtime: float
    ctime: float
    etag: str | None


@dataclass(frozen=True)
class StorageLocation:
    domain: str
    provider: str
    root: str | None = None
    options: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class StorageInterface(Protocol):
    async def open_read(self, key: str) -> AsyncIterator[IO[Any]]: ...

    async def open_write(self, key: str, mode: str = "wb") -> AsyncIterator[IO[Any]]: ...

    async def read_bytes(self, key: str) -> bytes: ...

    async def write_bytes(self, key: str, data: bytes) -> None: ...

    async def exists(self, key: str) -> bool: ...

    async def stat(self, key: str) -> StorageStat: ...

    async def list(self, prefix: str = "") -> list[str]: ...

    async def delete(self, key: str) -> None: ...

    @asynccontextmanager
    async def as_local_file(self, key: str) -> AsyncIterator[Path]:
        """
        Provides the resource as a local file path within a context manager.
        - LocalStorage: Yields the existing path directly (zero-copy).
        - RemoteStorage: Downloads to a temp file, yields path, deletes on exit.
        """
        ...
