"""
FileService

Thin service layer for filesystem handlers.
Centralizes path resolution and filesystem access so handlers share one path.
"""

from __future__ import annotations

import os
from errno import ENOENT
from pathlib import Path
from typing import Any

from kait_os_main.core.runtime.mounts import resolve_mount_path, runtime_mounts_from_context
from kait_os_main.core.runtime.service_ports import get_filesystem

from kait_os_main.core.interfaces.filesystem import AtomicWriteUnsupportedError
from .path_normalization import canonicalize_filesystem_path


class FileService:
    """Filesystem facade used by tool handlers."""

    def __init__(self, *, context: dict[str, Any] | None = None) -> None:
        self._context: dict[str, Any] = context or {}
        self._fs = get_filesystem(self._context)

    @classmethod
    def from_context(cls, context: dict[str, Any] | None = None) -> "FileService":
        return cls(context=context)

    @property
    def fs(self):
        return self._fs

    async def allowed_directories(self) -> list[str]:
        return await self._fs.allowed_directories()

    def _worker_worktree_root(self) -> str | None:
        """Checkout of a worktree-isolated subagent worker, or None for every other turn.

        The key-presence guard comes FIRST so an ordinary filesystem call never
        imports a subagent module (mixed-version hot reload safety).
        """
        context = self._context
        if not isinstance(context, dict) or context.get("subagent_worker") is None:
            return None
        from kait_os_main.core.agents.worker_filesystem_scope import worker_worktree_root

        return worker_worktree_root(context)

    def _confine_to_worktree(
        self,
        resolved: Any,
        *,
        worktree_root: str,
        capability: str,
        raw_path: str,
        already_physical: bool,
    ) -> Path:
        from kait_os_main.core.agents.worker_filesystem_scope import confine_worker_path

        return confine_worker_path(
            resolved,
            worktree_root=worktree_root,
            capability=capability,
            mounts=runtime_mounts_from_context(self._context),
            key=raw_path,
            already_physical=already_physical,
        )

    def _bench_workspace_root(self) -> str | None:
        """Host mirror of the task container's root, when a Harbor bridge is active.

        Under the benchmark adapter the task tree lives in a Linux container, but
        KAIT's file tools run on this host. The adapter pulls that tree into a
        host workspace and pushes back only what changed, so container-absolute
        paths must resolve to that mirror. Without this, ``/app/vllm`` loses its
        leading slash on Windows (``Path('/app/vllm').is_absolute()`` is False
        without a drive) and is silently joined onto the first allowed root,
        which edits an unrelated directory and leaves the graded tree untouched.

        Guarded by the bridge env var so ordinary operation is untouched.
        """
        if not os.environ.get("KAIT_BENCH_BRIDGE_PORT", "").strip().isdigit():
            return None
        root = os.environ.get("KAIT_BENCH_WORKSPACE", "").strip()
        return root or None

    def _map_bench_container_path(self, path_str: str) -> Path | None:
        """Map a container-absolute path onto the host workspace mirror."""
        bench_root = self._bench_workspace_root()
        if bench_root is None:
            return None
        container_root = (
            os.environ.get("KAIT_BENCH_CONTAINER_ROOT", "/app").strip() or "/app"
        ).rstrip("/")
        candidate = path_str.strip().replace("\\", "/")
        if candidate == container_root:
            return Path(bench_root).resolve()
        prefix = container_root + "/"
        if not candidate.startswith(prefix):
            return None
        suffix = candidate[len(prefix) :].lstrip("/")
        if not suffix:
            return Path(bench_root).resolve()
        return (Path(bench_root) / suffix).resolve()

    def _refuse_bench_foreign_container_path(self, path_str: str) -> None:
        """Fail closed on container paths the host mirror does not represent.

        The adapter mirrors only ``KAIT_BENCH_CONTAINER_ROOT`` (``/app``). Any
        other container-absolute path -- ``/tmp_vllm``, ``/vllm_work``, ``/root``
        -- has no host counterpart, and Windows then drops the leading slash, so
        the first allowed root swallows it and a whole scratch tree is written
        to the drive root (2,253 files at ``E:\vllm_work``, 2,277 at
        ``E:\tmp_vllm``). Refusing is the honest outcome: the write never lands
        in the graded tree either way, and a clear error lets the caller use the
        bridge shell, which really does reach the container.
        """
        if self._bench_workspace_root() is None:
            return
        candidate = path_str.strip().replace("\\", "/")
        if not candidate.startswith("/"):
            return
        container_root = (
            os.environ.get("KAIT_BENCH_CONTAINER_ROOT", "/app").strip() or "/app"
        ).rstrip("/")
        if candidate == container_root or candidate.startswith(container_root + "/"):
            return
        raise ValueError(
            f"Container path {path_str!r} is outside the mirrored root "
            f"{container_root!r}. The benchmark adapter mirrors only "
            f"{container_root}, so file_ops cannot reach {path_str!r} and must "
            f"not write it onto the host. Use the shell tool (bridge) for "
            f"container paths outside {container_root}."
        )

    async def resolve_path(
        self,
        path_str: str,
        *,
        default_to_allowed: bool = True,
        operation: str = "read",
        capability: str | None = None,
    ) -> Path:
        if not path_str:
            raise ValueError("Path is required")

        mapped = self._map_bench_container_path(path_str)
        if mapped is not None:
            return mapped
        self._refuse_bench_foreign_container_path(path_str)

        requested_capability = capability or operation or "read"
        # A worktree-isolated worker is confined HERE, at the final physical
        # target: mount aliases have been resolved by the mount owner below,
        # relative paths are based on the checkout instead of the first broad
        # allowed root, and an escape is refused rather than admitted by the
        # wider parent ACL. Ordinary turns keep the untouched behaviour.
        worktree_root = self._worker_worktree_root()
        mounted = resolve_mount_path(
            path_str,
            runtime_mounts_from_context(self._context),
            capability=requested_capability,
        )
        if mounted is not None:
            if worktree_root is not None:
                return self._confine_to_worktree(
                    mounted.physical_path,
                    worktree_root=worktree_root,
                    capability=requested_capability,
                    raw_path=path_str,
                    already_physical=True,
                )
            return mounted.physical_path

        canonical = canonicalize_filesystem_path(path_str)
        path = Path(canonical).expanduser()

        if worktree_root is not None:
            return self._confine_to_worktree(
                "" if (default_to_allowed and canonical in (".", "./", "")) else canonical,
                worktree_root=worktree_root,
                capability=requested_capability,
                raw_path=path_str,
                already_physical=False,
            )

        if default_to_allowed and canonical in (".", "./", ""):
            allowed = await self.allowed_directories()
            if allowed:
                return Path(allowed[0]).resolve()
            return Path(".").resolve()

        if not path.is_absolute():
            allowed = await self.allowed_directories()
            if allowed:
                resolved_roots = [Path(item).resolve() for item in allowed]
                path_parts = path.parts
                if path_parts:
                    requested_root_name = path_parts[0].casefold()
                    matching_roots = [
                        root
                        for root in resolved_roots
                        if root.name and root.name.casefold() == requested_root_name
                    ]
                    if len(matching_roots) == 1:
                        return matching_roots[0].joinpath(*path_parts[1:]).resolve()
                return (resolved_roots[0] / path).resolve()
            return path.resolve()

        return path.resolve()

    async def resolve_mount_metadata(self, path_str: str, *, capability: str = "read") -> dict[str, Any] | None:
        mounted = resolve_mount_path(
            path_str,
            runtime_mounts_from_context(self._context),
            capability=capability,
        )
        return mounted.as_metadata() if mounted is not None else None

    async def resolve_path_checked(
        self,
        path_str: str,
        *,
        default_to_allowed: bool = True,
        require_exists: bool = False,
        require_file: bool = False,
        require_dir: bool = False,
        operation: str = "read",
        capability: str | None = None,
    ) -> Path:
        """Resolve path and validate existence/type through the same filesystem ACL path."""
        resolved = await self.resolve_path(
            path_str,
            default_to_allowed=default_to_allowed,
            operation=operation,
            capability=capability,
        )

        if require_exists and not await self.exists(resolved):
            raise FileNotFoundError(ENOENT, "Path does not exist", str(resolved))
        if require_file and not await self.is_file(resolved):
            raise IsADirectoryError(f"Path is not a file: {resolved}")
        if require_dir and not await self.is_dir(resolved):
            raise NotADirectoryError(f"Path is not a directory: {resolved}")

        return resolved

    async def admit_path(
        self,
        path_str: str,
        *,
        default_to_allowed: bool = False,
        operation: str = "read",
    ) -> Path:
        """Resolve and prove ACL admission without performing the requested mutation."""

        resolved = await self.resolve_path(
            path_str,
            default_to_allowed=default_to_allowed,
            operation=operation,
        )
        admit = getattr(self._fs, "admit_path", None)
        if callable(admit):
            return await admit(resolved, operation=operation)
        # Compatibility fallback: filesystem implementations already enforce
        # ACL on metadata reads. Existence is irrelevant; only denial matters.
        await self._fs.exists(resolved)
        return resolved

    async def exists(self, path: Path) -> bool:
        return await self._fs.exists(path)

    async def is_file(self, path: Path) -> bool:
        return await self._fs.is_file(path)

    async def is_dir(self, path: Path) -> bool:
        return await self._fs.is_dir(path)

    async def is_symlink(self, path: Path) -> bool:
        return await self._fs.is_symlink(path)

    async def stat(self, path: Path):
        return await self._fs.stat(path)

    async def read_text(self, path: Path, *, encoding: str = "utf-8", errors: str = "strict") -> str:
        return await self._fs.read_text(path, encoding=encoding, errors=errors)

    async def read_bytes(self, path: Path) -> bytes:
        return await self._fs.read_bytes(path)

    async def write_text(self, path: Path, content: str, *, encoding: str = "utf-8") -> None:
        await self._fs.write_text(path, content, encoding=encoding)

    async def write_bytes(self, path: Path, content: bytes) -> None:
        await self._fs.write_bytes(path, content)


    async def admit_atomic_write(self, path: Path, *, overwrite: bool) -> Path:
        admit = getattr(self._fs, "admit_atomic_write", None)
        if not callable(admit):
            raise AtomicWriteUnsupportedError("Filesystem backend does not declare atomic byte commit capability")
        try:
            return await admit(path, overwrite=overwrite)
        except NotImplementedError as exc:
            raise AtomicWriteUnsupportedError("Filesystem backend does not support atomic byte commits") from exc

    async def write_bytes_atomic(self, path: Path, content: bytes, *, overwrite: bool) -> None:
        writer = getattr(self._fs, "write_bytes_atomic", None)
        if not callable(writer):
            raise AtomicWriteUnsupportedError("Filesystem backend does not support atomic byte commits")
        try:
            await writer(path, content, overwrite=overwrite)
        except NotImplementedError as exc:
            raise AtomicWriteUnsupportedError("Filesystem backend does not support atomic byte commits") from exc

    async def write_bytes_if_unchanged(
        self,
        path: Path,
        *,
        expected: bytes,
        content: bytes,
    ) -> bool:
        writer = getattr(self._fs, "write_bytes_if_unchanged", None)
        if not callable(writer):
            raise AtomicWriteUnsupportedError("Filesystem backend does not support conditional byte commits")
        try:
            return bool(await writer(path, expected=expected, content=content))
        except NotImplementedError as exc:
            raise AtomicWriteUnsupportedError("Filesystem backend does not support conditional byte commits") from exc

    async def mkdir(self, path: Path, *, parents: bool = True, exist_ok: bool = True) -> None:
        await self._fs.mkdir(path, parents=parents, exist_ok=exist_ok)

    async def iterdir(self, path: Path, *, limit: int | None = None) -> list[Path]:
        return await self._fs.iterdir(path, limit=limit)

    async def glob(self, path: Path, pattern: str, *, recursive: bool = False) -> list[Path]:
        return await self._fs.glob(path, pattern, recursive=recursive)

    async def move(self, source: Path, destination: Path) -> None:
        await self._fs.move(source, destination)

    async def copy(self, source: Path, destination: Path) -> None:
        await self._fs.copy(source, destination)

    async def copytree(self, source: Path, destination: Path) -> None:
        await self._fs.copytree(source, destination)

    async def unlink(self, path: Path) -> None:
        await self._fs.unlink(path)

    async def rmdir(self, path: Path) -> None:
        await self._fs.rmdir(path)

    async def rmtree(self, path: Path) -> None:
        await self._fs.rmtree(path)
