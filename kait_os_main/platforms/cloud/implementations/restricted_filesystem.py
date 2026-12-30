"""
Restricted FileSystem implementation (Cloud wiring target).

Intentionally denies all operations. Used for cloud_strict profile or as a safe default.
"""

from __future__ import annotations

from pathlib import Path

from kait_os_main.core.interfaces.filesystem import FileStat


class RestrictedFileSystem:
    async def allowed_directories(self) -> list[str]:
        return []

    def _deny(self, operation: str, path: Path | None = None) -> PermissionError:
        target = f" ({path})" if path is not None else ""
        return PermissionError(f"Filesystem access denied: {operation}{target}")

    async def admit_path(self, path: Path, *, operation: str = "read") -> Path:
        raise self._deny(operation, path)

    async def exists(self, path: Path) -> bool:
        raise self._deny("exists", path)

    async def is_file(self, path: Path) -> bool:
        raise self._deny("is_file", path)

    async def is_dir(self, path: Path) -> bool:
        raise self._deny("is_dir", path)

    async def is_symlink(self, path: Path) -> bool:
        raise self._deny("is_symlink", path)

    async def stat(self, path: Path) -> FileStat:
        raise self._deny("stat", path)

    async def read_text(self, path: Path, *, encoding: str = "utf-8", errors: str = "strict") -> str:
        raise self._deny("read_text", path)

    async def read_bytes(self, path: Path) -> bytes:
        raise self._deny("read_bytes", path)

    async def open_stream(self, path: Path, mode: str = "rb"):
        raise self._deny("open_stream", path)

    async def write_text(self, path: Path, content: str, *, encoding: str = "utf-8") -> None:
        raise self._deny("write_text", path)

    async def write_bytes(self, path: Path, content: bytes) -> None:
        raise self._deny("write_bytes", path)


    async def admit_atomic_write(self, path: Path, *, overwrite: bool) -> Path:
        del overwrite
        raise self._deny("admit_atomic_write", path)

    async def write_bytes_atomic(self, path: Path, content: bytes, *, overwrite: bool) -> None:
        del content, overwrite
        raise self._deny("write_bytes_atomic", path)

    async def write_bytes_if_unchanged(
        self,
        path: Path,
        *,
        expected: bytes,
        content: bytes,
    ) -> bool:
        del expected, content
        raise self._deny("write_bytes_if_unchanged", path)

    async def mkdir(self, path: Path, *, parents: bool = True, exist_ok: bool = True) -> None:
        raise self._deny("mkdir", path)

    async def iterdir(self, path: Path, *, limit: int | None = None) -> list[Path]:
        raise self._deny("iterdir", path)

    async def glob(self, path: Path, pattern: str, *, recursive: bool = False) -> list[Path]:
        raise self._deny("glob", path)

    async def move(self, source: Path, destination: Path) -> None:
        raise self._deny("move", source)

    async def copy(self, source: Path, destination: Path) -> None:
        raise self._deny("copy", source)

    async def copytree(self, source: Path, destination: Path) -> None:
        raise self._deny("copytree", source)

    async def unlink(self, path: Path) -> None:
        raise self._deny("unlink", path)

    async def rmdir(self, path: Path) -> None:
        raise self._deny("rmdir", path)

    async def rmtree(self, path: Path) -> None:
        raise self._deny("rmtree", path)
