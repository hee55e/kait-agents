"""Local storage provider (parity with local filesystem semantics)."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from collections.abc import AsyncIterator

from kait_os_main.core.interfaces.filesystem import FileSystemConfig, FileSystemInterface
from kait_os_main.core.interfaces.storage import StorageInterface, StorageLocation, StorageStat
from kait_os_main.core.runtime.service_ports import get_filesystem
from kait_os_main.core.storage.registry import StorageProviderBase


class LocalStorageProvider(StorageProviderBase):
    def create(self, location: StorageLocation, context: dict[str, Any] | None = None) -> StorageInterface:
        if not location.root:
            raise ValueError("LocalStorageProvider requires a root path")
        root = Path(location.root).expanduser().resolve()
        scoped_config = FileSystemConfig(allowed_paths=[str(root)])
        if location.domain == "assets":
            # Managed image storage uses server-configured roots and relative asset
            # keys, not the caller's project filesystem. Keep the root fence.
            fs_context = {
                "filesystem_config": scoped_config,
                "_skip_category_filesystem_scope": True,
            }
        else:
            fs_context = {"filesystem_config": scoped_config, **(context or {})}
        fs = get_filesystem(context=fs_context)
        return LocalStorage(root=root, fs=fs)


class LocalStorage(StorageInterface):
    def __init__(self, root: Path, fs: FileSystemInterface) -> None:
        self._root = root
        self._fs = fs
        self._root_ready = False

    async def _ensure_root(self) -> None:
        if self._root_ready:
            return
        await self._fs.mkdir(self._root, parents=True, exist_ok=True)
        self._root_ready = True

    def _normalize_key(self, key: str) -> str:
        cleaned = key.replace("\\", "/").lstrip("/")
        parts = [part for part in cleaned.split("/") if part]
        if ".." in parts:
            raise ValueError("Storage key may not contain '..'")
        return "/".join(parts)

    def _resolve_key(self, key: str) -> Path:
        normalized = self._normalize_key(key)
        if not normalized:
            return self._root
        return self._root / normalized

    @asynccontextmanager
    async def as_local_file(self, key: str) -> AsyncIterator[Path]:
        """
        Implementation of as_local_file for LocalStorage.
        Since files are already local, we just yield the path after verification.
        """
        await self._ensure_root()
        path = self._resolve_key(key)
        
        # Check existence using filesystem abstraction
        if not await self._fs.exists(path):
             # Some consumers might expect the file to be created, 
             # but strictly speaking 'as_local_file' implies access to a resource.
             # If writing is intended, open_write should be used.
             # However, for consistency with 'downloading' a remote file,
             # we generally expect the file to exist for reading.
             # If the intent is to get a path to WRITE to, that's a different pattern.
             # For now, we assume this is primarily for consumption (FFmpeg input, etc).
             pass 

        yield path

    @asynccontextmanager
    async def open_read(self, key: str):
        await self._ensure_root()
        path = self._resolve_key(key)
        async with self._fs.open_stream(path, "rb") as stream:
            yield stream

    @asynccontextmanager
    async def open_write(self, key: str, mode: str = "wb"):
        await self._ensure_root()
        path = self._resolve_key(key)
        await self._fs.mkdir(path.parent, parents=True, exist_ok=True)
        async with self._fs.open_stream(path, mode) as stream:
            yield stream

    async def read_bytes(self, key: str) -> bytes:
        await self._ensure_root()
        path = self._resolve_key(key)
        return await self._fs.read_bytes(path)

    async def write_bytes(self, key: str, data: bytes) -> None:
        await self._ensure_root()
        path = self._resolve_key(key)
        await self._fs.mkdir(path.parent, parents=True, exist_ok=True)
        await self._fs.write_bytes(path, data)

    async def exists(self, key: str) -> bool:
        await self._ensure_root()
        path = self._resolve_key(key)
        return await self._fs.exists(path)

    async def stat(self, key: str) -> StorageStat:
        await self._ensure_root()
        path = self._resolve_key(key)
        stat = await self._fs.stat(path)
        return {
            "size": stat["size"],
            "mtime": stat["mtime"],
            "ctime": stat["ctime"],
            "etag": None,
        }

    async def list(self, prefix: str = "") -> list[str]:
        await self._ensure_root()
        normalized = self._normalize_key(prefix)
        base = self._resolve_key(normalized)

        if normalized and not await self._fs.exists(base):
            return []

        if normalized and not await self._fs.is_dir(base):
            return [normalized]

        candidates = await self._fs.glob(base, "*", recursive=True)
        keys: list[str] = []
        for candidate in candidates:
            if not await self._fs.is_file(candidate):
                continue
            key = str(candidate.relative_to(self._root)).replace("\\", "/")
            keys.append(key)

        return sorted(keys)

    async def scan_with_sizes(self, prefix: str = "") -> dict[str, int] | None:
        """Return {key: size} for one directory read, or None if unsupported.

        Callers that need existence plus size for many keys would otherwise pay
        two admission checks and two syscalls per key. A single directory scan
        answers both at once. Returning None (rather than raising) keeps this an
        optional capability: providers without cheap enumeration fall back to
        the per-key path.
        """
        await self._ensure_root()
        normalized = self._normalize_key(prefix)
        base = self._resolve_key(normalized)

        def _scan() -> dict[str, int]:
            found: dict[str, int] = {}
            with os.scandir(base) as entries:
                for entry in entries:
                    try:
                        if not entry.is_file():
                            continue
                        found[entry.name] = entry.stat().st_size
                    except OSError:
                        continue
            return found

        try:
            return await asyncio.to_thread(_scan)
        except (FileNotFoundError, NotADirectoryError):
            return {}
        except OSError:
            return None

    async def delete(self, key: str) -> None:
        await self._ensure_root()
        path = self._resolve_key(key)
        await self._fs.unlink(path)
