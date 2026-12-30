"""
Local FileSystem implementation (Client wiring target).

This implementation uses the real OS filesystem via pathlib/shutil.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import stat
import threading
import unicodedata
import weakref
from contextlib import asynccontextmanager
from itertools import islice
from pathlib import Path
from typing import Any

import aiofiles

from kait_os_main.core.common.sensitive_file_source import RECOVERY_DIRECTORY, private_recovery_path
from kait_os_main.core.interfaces.filesystem import AtomicWriteUnsupportedError, FileStat, FileSystemConfig
from kait_os_main.core.system.path_provider import peek_app_data_root
from kait_os_main.services.system.config_provider import load_filesystem_config


def _admit_workspace_tree(source: Path, destination: Path | None = None, *, copying: bool = False) -> None:
    """shutil descends without calling our per-file ACL. Check before any writes.

    The app directory can be an ancestor of the journal even before it exists.
    Short-lived staging files can also be anywhere in a workspace. Never follow
    a nested redirect to enumerate or copy a second tree under the first grant.
    """
    denied = 'Private file recovery storage is not a workspace resource'
    data = peek_app_data_root()
    if data is not None:
        journal = data.resolve() / RECOVERY_DIRECTORY
        if journal.is_relative_to(source) or (destination is not None and journal.is_relative_to(destination)):
            raise PermissionError(denied)
    pending = [source]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if private_recovery_path(entry.name):
                    raise PermissionError(denied)
                if entry.is_symlink() or (os.name == 'nt' and entry.stat(
                        follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    if copying:
                        raise PermissionError('Recursive workspace copy cannot follow links')
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)


def _unicode_normalize(text: str) -> str:
    """Apply Unicode NFC normalization to stabilize path comparison.

    NFC (Canonical Decomposition followed by Canonical Composition) ensures
    that composed and decomposed forms of the same character compare equal.
    This prevents false negatives when the same path is typed with different
    Unicode normalization forms (common on macOS HFS+ / APFS and when mixing
    keyboard inputs for CJK characters).
    """
    return unicodedata.normalize("NFC", text)


_managed_files_root_cache: tuple[str, Path | None] | None = None


def _managed_files_root() -> Path | None:
    """Resolve the KAIT-owned asset root, memoized per configured value.

    This is called for every filesystem admission check. Resolving the path
    re-stats each component, and a gallery listing performs thousands of
    admission checks, so an uncached resolve became pure event-loop CPU cost
    (~0.25ms x 7k calls) that no amount of concurrency could hide. The raw
    configured string is the cache key, so a config change still re-resolves.
    """
    global _managed_files_root_cache
    try:
        from kait_os_main.core.config import Config as CoreConfig

        raw = str(CoreConfig.FILES_DIR)
    except Exception:
        return None

    cached = _managed_files_root_cache
    if cached is not None and cached[0] == raw:
        return cached[1]

    try:
        resolved: Path | None = Path(raw).resolve()
    except Exception:
        resolved = None
    _managed_files_root_cache = (raw, resolved)
    return resolved


def _is_managed_files_root(path: Path) -> bool:
    """KAIT-owned storage is not a user ACL concern.

    CoreConfig.FILES_DIR is the application's own asset store, served at
    /files. It must stay writable no matter which user directories are
    allowed: otherwise assets silently lose their canonical_url on installs
    whose allowed_paths do not happen to contain the runtime data root.
    """
    root = _managed_files_root()
    if root is None:
        return False
    try:
        candidate = path.resolve()
    except Exception:
        return False
    try:
        candidate.relative_to(root)
        return True
    except ValueError:
        return False


def _cleanup_atomic_paths(*paths: Path, operation: str) -> BaseException | None:
    first_failure: tuple[BaseException, BaseException] | None = None
    for path in paths:
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        except PermissionError as exc:
            if first_failure is None:
                first_failure = (PermissionError(f"{operation} cleanup denied"), exc)
        except OSError as exc:
            if first_failure is None:
                first_failure = (OSError(f"{operation} cleanup failed"), exc)
    if first_failure is None:
        return None
    sanitized, original = first_failure
    sanitized.__cause__ = original
    return sanitized


def _raise_cleanup_failure_or_note(primary_error: BaseException | None, cleanup_error: BaseException | None) -> None:
    if cleanup_error is None:
        return
    if primary_error is None:
        raise cleanup_error
    add_note = getattr(primary_error, "add_note", None)
    if callable(add_note):
        add_note(str(cleanup_error))


_WRITE_LOCKS_GUARD = threading.Lock()
_WRITE_LOCKS: weakref.WeakValueDictionary[str, threading.RLock] = weakref.WeakValueDictionary()


def _write_lock_for(path: Path) -> threading.RLock:
    key = os.path.normcase(str(path))
    with _WRITE_LOCKS_GUARD:
        lock = _WRITE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _WRITE_LOCKS[key] = lock
        return lock


def _write_bytes_atomic_resolved(
    resolved: Path,
    temporary: Path,
    content: bytes,
    *,
    overwrite: bool,
) -> None:
    primary_error: BaseException | None = None
    try:
        try:
            with temporary.open("xb") as file_obj:
                file_obj.write(content)
                file_obj.flush()
                os.fsync(file_obj.fileno())
            if overwrite:
                os.replace(temporary, resolved)
            else:
                try:
                    os.link(temporary, resolved)
                except FileExistsError:
                    raise
                except PermissionError as exc:
                    raise PermissionError("Atomic write permission denied") from exc
                except (OSError, NotImplementedError) as exc:
                    raise AtomicWriteUnsupportedError(
                        "Filesystem does not support atomic no-replace commits for this destination"
                    ) from exc
        except BaseException as exc:
            primary_error = exc
            raise
    finally:
        cleanup_error = _cleanup_atomic_paths(temporary, operation="Atomic write temporary file")
        _raise_cleanup_failure_or_note(primary_error, cleanup_error)


class LocalFileSystem:
    def __init__(
        self,
        config: FileSystemConfig | None = None,
        *,
        context: dict[str, Any] | None = None,
    ) -> None:
        self._provided_config = config
        self._context: dict[str, Any] = context or {}
        self._resolved_config: FileSystemConfig | None = None
        self._allowed_dirs_cache: list[str] | None = None

    @property
    def injected_policy(self) -> FileSystemConfig | None:
        return self._provided_config

    async def admit_recovery_discard(self, path: Path) -> None:
        await self._assert_not_protected(path)

    async def allowed_directories(self) -> list[str]:
        if self._allowed_dirs_cache is not None:
            return list(self._allowed_dirs_cache)

        config = await self._get_config()
        if bool(getattr(config, "unrestricted", False)):
            self._allowed_dirs_cache = []
            return []

        allowed = list(config.allowed_paths)

        normalized: list[str] = []
        for entry in allowed:
            try:
                normalized.append(_unicode_normalize(str(Path(entry).resolve())))
            except Exception:
                continue

        seen: set[str] = set()
        deduped: list[str] = []
        for entry in normalized:
            if entry in seen:
                continue
            seen.add(entry)
            deduped.append(entry)

        self._allowed_dirs_cache = deduped
        return list(deduped)

    async def _get_config(self) -> FileSystemConfig:
        if self._provided_config is not None:
            return self._provided_config

        if self._resolved_config is None:
            self._resolved_config = await load_filesystem_config(self._context)
        return self._resolved_config

    async def _assert_allowed(self, path: Path, operation: str) -> Path:
        resolved = await self._resolve_allowed(path, operation)
        if private_recovery_path(path) or private_recovery_path(resolved):
            raise PermissionError('Private file recovery storage is not a workspace resource')
        return resolved

    async def _resolve_allowed(self, path: Path, operation: str) -> Path:
        config = await self._get_config()
        if bool(getattr(config, "unrestricted", False)):
            return path.resolve()

        if _is_managed_files_root(path):
            return path.resolve()

        allowed_dirs = await self.allowed_directories()

        # Check if path is relative (including ".")
        original_path_str = str(path)
        is_relative = not path.is_absolute()

        if not allowed_dirs:
            raise PermissionError(
                "No allowed directories configured. Set FILESYSTEM_ALLOWED_DIRECTORIES or configure a Native Connector."
            )

        def _is_within_allowed(candidate: Path) -> bool:
            """Check if candidate is within any allowed directory using NFC-normalized comparison."""
            candidate_nfc = _unicode_normalize(str(candidate))
            for allowed_dir in allowed_dirs:
                # allowed_dirs cache already stores resolved + NFC-normalized strings
                allowed_nfc = _unicode_normalize(allowed_dir)
                # Exact match (path IS the allowed directory itself)
                if candidate_nfc == allowed_nfc:
                    return True
                # Prefix match with separator (path is under the allowed directory)
                # Use os.sep for platform-correct separator
                sep = "\\" if "\\" in allowed_nfc else "/"
                if candidate_nfc.startswith(allowed_nfc + sep):
                    return True
                # Case-insensitive fallback for Windows drive letter differences
                try:
                    allowed_path = Path(allowed_dir)
                    if hasattr(candidate, "is_relative_to"):
                        if candidate.is_relative_to(allowed_path):
                            return True
                    else:
                        candidate.relative_to(allowed_path)
                        return True
                except (ValueError, TypeError):
                    continue
            return False

        def _build_suggestion() -> str:
            if not allowed_dirs:
                return ""
            allowed_list = ", ".join(allowed_dirs[:3])
            if len(allowed_dirs) > 3:
                allowed_list += f" ... ({len(allowed_dirs)} total)"
            return f" Allowed directories: [{allowed_list}]."

        # Handle relative paths specially to avoid CWD resolution confusion
        if is_relative:
            # If path is "." or empty-like, guide user to use allowed directories
            if original_path_str in (".", "", "./"):
                raise PermissionError(
                    f"Relative path '{original_path_str}' cannot be used directly. "
                    f"Please use an absolute path from allowed directories.{_build_suggestion()} "
                    "Call list_allowed_directories tool first to see all permitted paths."
                )

            # For other relative paths, try to resolve within first allowed directory
            first_allowed = Path(allowed_dirs[0])
            candidate = (first_allowed / path).resolve()

            if _is_within_allowed(candidate):
                return candidate

            # Relative path doesn't resolve to allowed directory
            raise PermissionError(
                f"Relative path '{original_path_str}' not found in allowed directories. "
                f"Use absolute paths.{_build_suggestion()} "
                "Call list_allowed_directories tool to see permitted paths."
            )

        # Absolute path check
        resolved = path.resolve()

        if _is_within_allowed(resolved):
            return resolved

        raise PermissionError(
            f"Access denied for '{resolved}' ({operation}): not in allowed directories."
            f"{_build_suggestion()} "
            "Use list_allowed_directories to see permitted paths."
        )


    async def _assert_writable(self, operation: str) -> None:
        config = await self._get_config()
        if config.read_only:
            raise PermissionError(f"Filesystem is read-only: {operation} denied")

    async def _assert_not_protected(self, path: Path) -> None:
        resolved = path.resolve()
        protected_patterns = [
            "/",
            "C:\\",
            "C:/",
            "/home",
            "/usr",
            "/etc",
            "/var",
            "Windows",
            "Program Files",
            "System32",
        ]
        path_str = str(resolved)
        for pattern in protected_patterns:
            if path_str.endswith(pattern) or path_str == pattern:
                raise PermissionError(f"Cannot delete protected path: {resolved}")

    async def admit_path(self, path: Path, *, operation: str = "read") -> Path:
        normalized = str(operation or "read").strip().lower()
        if normalized in {"write", "create", "overwrite", "delete", "move", "copy"}:
            await self._assert_writable(normalized)
        return await self._assert_allowed(path, normalized)

    # Local disk syscalls are blocking. Running them directly inside an async
    # method stalls the whole event loop, so every probe/read below is handed to
    # a worker thread. A gallery grid issues one probe per tile and one read per
    # thumbnail; without this the loop serialises them and unrelated requests
    # (health, stats, delete) queue behind image work.
    async def exists(self, path: Path) -> bool:
        resolved = await self._assert_allowed(path, "exists")
        return await asyncio.to_thread(resolved.exists)

    async def is_file(self, path: Path) -> bool:
        resolved = await self._assert_allowed(path, "is_file")
        return await asyncio.to_thread(resolved.is_file)

    async def is_dir(self, path: Path) -> bool:
        resolved = await self._assert_allowed(path, "is_dir")
        return await asyncio.to_thread(resolved.is_dir)

    async def is_symlink(self, path: Path) -> bool:
        resolved = await self._assert_allowed(path, "is_symlink")
        return await asyncio.to_thread(resolved.is_symlink)

    async def stat(self, path: Path) -> FileStat:
        resolved = await self._assert_allowed(path, "stat")
        st = await asyncio.to_thread(resolved.stat)
        return {
            "size": int(st.st_size),
            "mtime": float(st.st_mtime),
            "ctime": float(st.st_ctime),
            "atime": float(st.st_atime),
            "mode": int(st.st_mode),
        }

    async def read_text(self, path: Path, *, encoding: str = "utf-8", errors: str = "strict") -> str:
        resolved = await self._assert_allowed(path, "read_text")
        return await asyncio.to_thread(resolved.read_text, encoding=encoding, errors=errors)

    async def read_bytes(self, path: Path) -> bytes:
        resolved = await self._assert_allowed(path, "read_bytes")
        return await asyncio.to_thread(resolved.read_bytes)

    @asynccontextmanager
    async def open_stream(self, path: Path, mode: str = "rb"):
        if any(flag in mode for flag in ("w", "a", "x", "+")):
            await self._assert_writable("open_stream")
        resolved = await self._assert_allowed(path, "open_stream")
        async with aiofiles.open(resolved, mode) as stream:
            yield stream

    async def write_text(self, path: Path, content: str, *, encoding: str = "utf-8") -> None:
        await self._assert_writable("write_text")
        resolved = await self._assert_allowed(path, "write_text")

        # Cross-platform deterministic newline policy:
        # keep caller-provided "\n" as-is instead of OS-dependent translation.
        # The write lock is a threading lock, so it must be taken inside the
        # worker thread; holding it on the event loop would block every other
        # coroutine while a concurrent writer finishes.
        def _write() -> None:
            with _write_lock_for(resolved):
                with resolved.open("w", encoding=encoding, newline="\n") as file_obj:
                    file_obj.write(content)

        await asyncio.to_thread(_write)

    async def write_bytes(self, path: Path, content: bytes) -> None:
        await self._assert_writable("write_bytes")
        resolved = await self._assert_allowed(path, "write_bytes")

        def _write() -> None:
            with _write_lock_for(resolved):
                resolved.write_bytes(content)

        await asyncio.to_thread(_write)


    async def admit_atomic_write(self, path: Path, *, overwrite: bool) -> Path:
        await self._assert_writable("admit_atomic_write")
        resolved = await self._assert_allowed(path, "admit_atomic_write")
        if overwrite:
            return resolved

        probe_parent = resolved.parent
        while not probe_parent.exists() and probe_parent != probe_parent.parent:
            probe_parent = probe_parent.parent
        probe_parent = await self._assert_allowed(probe_parent, "admit_atomic_write(probe_parent)")
        probe_source = probe_parent / f".atomic-write-probe-{os.urandom(8).hex()}"
        probe_link = probe_parent / f".atomic-write-probe-{os.urandom(8).hex()}"
        probe_source = await self._assert_allowed(probe_source, "admit_atomic_write(probe_source)")
        probe_link = await self._assert_allowed(probe_link, "admit_atomic_write(probe_link)")
        primary_error: BaseException | None = None
        try:
            try:
                with probe_source.open("xb") as file_obj:
                    file_obj.write(b"atomic-write-probe")
                    file_obj.flush()
                    os.fsync(file_obj.fileno())
                os.link(probe_source, probe_link)
            except PermissionError as exc:
                raise PermissionError("Atomic write permission denied") from exc
            except (OSError, NotImplementedError) as exc:
                raise AtomicWriteUnsupportedError(
                    "Filesystem does not support atomic no-replace commits for this destination"
                ) from exc
        except BaseException as exc:
            primary_error = exc
            raise
        finally:
            cleanup_error = _cleanup_atomic_paths(probe_link, probe_source, operation="Atomic write probe")
            _raise_cleanup_failure_or_note(primary_error, cleanup_error)
        return resolved

    async def write_bytes_atomic(self, path: Path, content: bytes, *, overwrite: bool) -> None:
        await self._assert_writable("write_bytes_atomic")
        resolved = await self._assert_allowed(path, "write_bytes_atomic")
        temporary = resolved.with_name(f".{resolved.name}.tmp-{os.urandom(8).hex()}")
        await self._assert_allowed(temporary, "write_bytes_atomic(temp)")
        with _write_lock_for(resolved):
            _write_bytes_atomic_resolved(resolved, temporary, content, overwrite=overwrite)

    async def write_bytes_if_unchanged(
        self,
        path: Path,
        *,
        expected: bytes,
        content: bytes,
    ) -> bool:
        await self._assert_writable("write_bytes_if_unchanged")
        resolved = await self._assert_allowed(path, "write_bytes_if_unchanged")
        temporary = resolved.with_name(f".{resolved.name}.tmp-{os.urandom(8).hex()}")
        await self._assert_allowed(temporary, "write_bytes_if_unchanged(temp)")
        with _write_lock_for(resolved):
            try:
                current = resolved.read_bytes()
            except FileNotFoundError:
                return False
            if current != expected:
                return False
            _write_bytes_atomic_resolved(resolved, temporary, content, overwrite=True)
            return True

    async def mkdir(self, path: Path, *, parents: bool = True, exist_ok: bool = True) -> None:
        await self._assert_writable("mkdir")
        resolved = await self._assert_allowed(path, "mkdir")
        resolved.mkdir(parents=parents, exist_ok=exist_ok)

    async def iterdir(self, path: Path, *, limit: int | None = None) -> list[Path]:
        resolved = await self._assert_allowed(path, "iterdir")

        def _read_directory() -> list[Path]:
            if limit is None:
                return [p for p in resolved.iterdir() if not private_recovery_path(p.name)]
            children = (p for p in resolved.iterdir() if not private_recovery_path(p.name))
            return list(islice(children, max(0, int(limit))))

        # Directory enumeration is blocking host I/O. A broad Python search
        # fallback must not stall the worker event loop (and therefore lease
        # heartbeats / DB commits) while one directory is slow to enumerate.
        return await asyncio.to_thread(_read_directory)

    async def glob(self, path: Path, pattern: str, *, recursive: bool = False) -> list[Path]:
        resolved = await self._assert_allowed(path, "glob")
        if recursive:
            candidates = list(resolved.rglob(pattern))
        else:
            candidates = list(resolved.glob(pattern))

        results: list[Path] = []
        for candidate in candidates:
            try:
                await self._assert_allowed(candidate, "glob result")
                results.append(candidate)
            except PermissionError:
                continue
        return results

    async def move(self, source: Path, destination: Path) -> None:
        await self._assert_writable("move")
        src = await self._assert_allowed(source, "move(source)")
        dst = await self._assert_allowed(destination, "move(destination)")
        if dst.is_dir():
            await self._assert_allowed(dst / src.name, 'move(target)')
        if src.is_dir():
            target = dst / src.name if dst.is_dir() else dst
            await asyncio.to_thread(_admit_workspace_tree, src, target)
        shutil.move(str(src), str(dst))

    async def copy(self, source: Path, destination: Path) -> None:
        await self._assert_writable("copy")
        src = await self._assert_allowed(source, "copy(source)")
        dst = await self._assert_allowed(destination, "copy(destination)")
        if dst.is_dir():
            await self._assert_allowed(dst / src.name, 'copy(target)')
        shutil.copy2(str(src), str(dst))

    async def copytree(self, source: Path, destination: Path) -> None:
        await self._assert_writable("copytree")
        src = await self._assert_allowed(source, "copytree(source)")
        dst = await self._assert_allowed(destination, "copytree(destination)")
        await asyncio.to_thread(_admit_workspace_tree, src, dst, copying=True)
        shutil.copytree(str(src), str(dst))

    async def unlink(self, path: Path) -> None:
        await self._assert_writable("unlink")
        resolved = await self._assert_allowed(path, "unlink")
        await self._assert_not_protected(resolved)
        resolved.unlink()

    async def rmdir(self, path: Path) -> None:
        await self._assert_writable("rmdir")
        resolved = await self._assert_allowed(path, "rmdir")
        await self._assert_not_protected(resolved)
        resolved.rmdir()

    async def rmtree(self, path: Path) -> None:
        await self._assert_writable("rmtree")
        resolved = await self._assert_allowed(path, "rmtree")
        await self._assert_not_protected(resolved)
        await asyncio.to_thread(_admit_workspace_tree, resolved)
        shutil.rmtree(str(resolved))
