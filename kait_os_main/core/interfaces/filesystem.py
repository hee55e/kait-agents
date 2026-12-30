"""
FileSystem Interface (Core contract)

Core/handlers must not depend on concrete filesystem APIs (os/shutil/...).
This contract allows wiring different implementations per runtime profile:
- Client: real local filesystem
- Cloud: restricted/virtual filesystem
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import IO, Any, Mapping, Protocol, TypedDict, runtime_checkable


DEFAULT_FILESYSTEM_MAX_OUTPUT_CHARS = 200_000
MIN_FILESYSTEM_MAX_OUTPUT_CHARS = 1_024
MAX_FILESYSTEM_MAX_OUTPUT_CHARS = 2_000_000


@dataclass(frozen=True)
class FileSystemPolicySnapshot:
    """Immutable, DB-detached filesystem policy for one tool execution.

    Materialize this before filesystem I/O so long scans and mutations do not
    retain a database session merely to remember the user's ACL.
    """

    allowed_paths: tuple[str, ...] = ()
    read_only: bool = False
    unrestricted: bool = False
    dangerous_actions: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    max_output_chars: int | None = None


@dataclass(frozen=True)
class FileSystemConfig:
    """
    Policy/config injected into FileSystem implementations.

    - allowed_paths: roots the filesystem is allowed to access (recursive).
    - read_only: if True, write/mutate operations must be denied.
    - unrestricted: if True, path boundary checks are disabled (allow all paths).
    - dangerous_actions: action-level policy hooks (future Native Connector integration).
    - max_output_chars: default filesystem public-result cap when a tool call
      does not provide an explicit max_output_chars argument.
    """

    allowed_paths: list[str] = field(default_factory=list)
    read_only: bool = False
    unrestricted: bool = False
    dangerous_actions: dict[str, str] = field(default_factory=dict)
    max_output_chars: int | None = None


def filesystem_policy_allows_path(path: Path, config: FileSystemConfig) -> bool:
    """Return whether a path is admitted by the canonical filesystem ACL."""
    try:
        candidate = path.expanduser().resolve(strict=False)
    except Exception:
        return False
    if config.unrestricted is True:
        return True
    for raw_allowed in config.allowed_paths or []:
        try:
            if not isinstance(raw_allowed, str) or not Path(raw_allowed).expanduser().is_absolute():
                continue
            allowed = Path(raw_allowed).expanduser().resolve(strict=False)
            candidate.relative_to(allowed)
            return True
        except (OSError, RuntimeError, TypeError, ValueError):
            continue
    return False


class FileStat(TypedDict):
    size: int
    mtime: float
    ctime: float
    atime: float
    mode: int


class AtomicWriteUnsupportedError(RuntimeError):
    """Raised when a filesystem cannot guarantee the requested atomic commit."""


@runtime_checkable
class FileSystemInterface(Protocol):
    async def allowed_directories(self) -> list[str]: ...

    async def exists(self, path: Path) -> bool: ...

    async def is_file(self, path: Path) -> bool: ...

    async def is_dir(self, path: Path) -> bool: ...

    async def is_symlink(self, path: Path) -> bool: ...

    async def stat(self, path: Path) -> FileStat: ...

    async def read_text(self, path: Path, *, encoding: str = "utf-8", errors: str = "strict") -> str: ...

    async def read_bytes(self, path: Path) -> bytes: ...

    async def open_stream(self, path: Path, mode: str = "rb") -> AsyncIterator[IO[Any]]: ...

    async def write_text(self, path: Path, content: str, *, encoding: str = "utf-8") -> None: ...

    async def write_bytes(self, path: Path, content: bytes) -> None: ...


    async def admit_atomic_write(self, path: Path, *, overwrite: bool) -> Path: ...

    async def write_bytes_atomic(self, path: Path, content: bytes, *, overwrite: bool) -> None: ...

    async def write_bytes_if_unchanged(
        self,
        path: Path,
        *,
        expected: bytes,
        content: bytes,
    ) -> bool: ...

    async def mkdir(self, path: Path, *, parents: bool = True, exist_ok: bool = True) -> None: ...

    async def iterdir(self, path: Path, *, limit: int | None = None) -> list[Path]: ...

    async def glob(self, path: Path, pattern: str, *, recursive: bool = False) -> list[Path]: ...

    async def move(self, source: Path, destination: Path) -> None: ...

    async def copy(self, source: Path, destination: Path) -> None: ...

    async def copytree(self, source: Path, destination: Path) -> None: ...

    async def unlink(self, path: Path) -> None: ...

    async def rmdir(self, path: Path) -> None: ...

    async def rmtree(self, path: Path) -> None: ...
