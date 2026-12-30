from __future__ import annotations

import asyncio
from collections import deque
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..contracts.constants import (
    DEFAULT_CONTEXT_DOTFILE_ALLOWLIST,
    DEFAULT_CONTEXT_DOTFILE_PREFIXES,
    DEFAULT_EXCLUDED_DIRS,
    DEFAULT_EXCLUDED_FILE_NAMES,
    DEFAULT_EXCLUDED_FILE_SUFFIXES,
    RECENT_FILES_CACHE,
)
from .git_context import find_git_repo_root, run_git


async def collect_recent_files(
    *,
    allowed_paths: list[str],
    max_depth: int,
    max_scan_files_per_root: int,
    recent_files_limit: int,
    excluded_dirs: set[str],
    max_roots: int,
    cache_ttl_seconds: float,
    scan_timeout_seconds: float,
    max_scan_dirs_per_root: int,
    fallback_scan: bool,
) -> list[dict[str, Any]]:
    if not allowed_paths or recent_files_limit <= 0:
        return []

    selected_roots = tuple(allowed_paths[:max_roots])
    cache_key = (
        selected_roots,
        max_depth,
        max_scan_files_per_root,
        recent_files_limit,
        tuple(sorted(excluded_dirs)),
        round(scan_timeout_seconds, 3),
        max_scan_dirs_per_root,
        bool(fallback_scan),
    )

    now_ts = time.time()
    cached = RECENT_FILES_CACHE.get(cache_key)
    if cached and (now_ts - cached[0]) <= cache_ttl_seconds:
        return list(cached[1])

    git_snapshot = collect_recent_files_from_git(
        roots=list(selected_roots),
        recent_files_limit=recent_files_limit,
        timeout_seconds=max(0.08, scan_timeout_seconds),
        excluded_dirs=excluded_dirs,
    )
    if git_snapshot:
        RECENT_FILES_CACHE[cache_key] = (now_ts, list(git_snapshot))
        return git_snapshot

    if not fallback_scan:
        RECENT_FILES_CACHE[cache_key] = (now_ts, [])
        return []

    scanned = await asyncio.to_thread(
        scan_recent_files_sync,
        list(selected_roots),
        max_depth,
        max_scan_files_per_root,
        excluded_dirs,
        scan_timeout_seconds,
        max_scan_dirs_per_root,
    )

    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in scanned:
        path = item["path"]
        if path in seen:
            continue
        seen.add(path)
        deduped.append(item)
        if len(deduped) >= recent_files_limit:
            break

    RECENT_FILES_CACHE[cache_key] = (now_ts, list(deduped))
    return deduped


def collect_recent_files_from_git(
    *,
    roots: list[str],
    recent_files_limit: int,
    timeout_seconds: float,
    excluded_dirs: set[str] | None = None,
) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    excluded_dir_names = _normalize_excluded_dirs(excluded_dirs)

    for root in roots:
        repo_root = find_git_repo_root(root)
        if not repo_root:
            continue

        ok, output = run_git(
            repo_root,
            ["status", "--porcelain", "--untracked-files=all"],
            timeout_seconds=timeout_seconds,
        )
        if not ok:
            continue

        for raw_line in (output or "").splitlines():
            line = raw_line.rstrip()
            if len(line) < 4:
                continue

            raw_path = line[3:].strip()
            if not raw_path:
                continue
            if " -> " in raw_path:
                raw_path = raw_path.split(" -> ", 1)[1].strip()
            raw_path = raw_path.strip('"')
            if not raw_path:
                continue

            relative_path = Path(raw_path)
            if any(_is_excluded_directory(part, excluded_dir_names) for part in relative_path.parts[:-1]):
                continue
            if _is_noise_file_name(relative_path.name):
                continue

            file_path = (Path(repo_root) / raw_path).resolve(strict=False)
            key = str(file_path)
            if key in seen_paths:
                continue
            seen_paths.add(key)

            try:
                if not file_path.is_file():
                    continue
                stat = file_path.stat()
            except Exception:
                continue

            collected.append(
                {
                    "path": key,
                    "mtime_epoch": float(stat.st_mtime),
                    "mtime": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                }
            )
            if len(collected) >= recent_files_limit:
                break

        if len(collected) >= recent_files_limit:
            break

    collected.sort(key=lambda item: item["mtime_epoch"], reverse=True)
    return collected[:recent_files_limit]


def scan_recent_files_sync(
    allowed_paths: list[str],
    max_depth: int,
    max_scan_files_per_root: int,
    excluded_dirs: set[str],
    scan_timeout_seconds: float,
    max_scan_dirs_per_root: int,
) -> list[dict[str, Any]]:
    all_files: list[dict[str, Any]] = []
    deadline = time.perf_counter() + max(0.03, scan_timeout_seconds)
    excluded_dir_names = _normalize_excluded_dirs(excluded_dirs)

    for root in allowed_paths:
        if time.perf_counter() >= deadline:
            break

        root_path = Path(root)
        if not root_path.exists() or not root_path.is_dir():
            continue

        scanned_count = 0
        scanned_dirs = 0
        queue: deque[tuple[Path, int]] = deque([(root_path, 0)])

        while queue:
            if time.perf_counter() >= deadline:
                break
            if scanned_count >= max_scan_files_per_root:
                break
            if scanned_dirs >= max_scan_dirs_per_root:
                break

            current_path, depth = queue.popleft()
            scanned_dirs += 1

            try:
                with os.scandir(current_path) as entries:
                    for entry in entries:
                        if time.perf_counter() >= deadline:
                            break
                        name = entry.name
                        if not name:
                            continue

                        if entry.is_dir(follow_symlinks=False):
                            if depth + 1 < max_depth and not _is_excluded_directory(name, excluded_dir_names):
                                queue.append((Path(entry.path), depth + 1))
                            continue

                        if not entry.is_file(follow_symlinks=False):
                            continue
                        if _is_noise_file_name(name):
                            continue

                        try:
                            stat = entry.stat(follow_symlinks=False)
                        except Exception:
                            continue

                        scanned_count += 1
                        all_files.append(
                            {
                                "path": str(Path(entry.path).resolve(strict=False)),
                                "mtime_epoch": float(stat.st_mtime),
                                "mtime": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                            }
                        )
                        if scanned_count >= max_scan_files_per_root:
                            break
            except Exception:
                continue

        if time.perf_counter() >= deadline:
            break

    all_files.sort(key=lambda item: item["mtime_epoch"], reverse=True)
    return all_files


def _normalize_excluded_dirs(excluded_dirs: set[str] | None) -> set[str]:
    normalized: set[str] = set()
    for raw in tuple(DEFAULT_EXCLUDED_DIRS) + tuple(excluded_dirs or ()):
        token = str(raw or "").strip().strip("/\\").lower()
        if token:
            normalized.add(token)
    return normalized


def _is_excluded_directory(name: str, excluded_dirs: set[str]) -> bool:
    token = str(name or "").strip().strip("/\\").lower()
    if not token:
        return False
    return token in excluded_dirs


def _is_allowed_context_dotfile(name: str) -> bool:
    lowered = str(name or "").strip().lower()
    if not lowered:
        return False
    if any(lowered.startswith(prefix) for prefix in DEFAULT_CONTEXT_DOTFILE_PREFIXES):
        return True
    return lowered in DEFAULT_CONTEXT_DOTFILE_ALLOWLIST


def _is_noise_file_name(name: str) -> bool:
    lowered = str(name or "").strip().lower()
    if not lowered:
        return True
    if lowered in DEFAULT_EXCLUDED_FILE_NAMES:
        return True
    if lowered.startswith(".") and not _is_allowed_context_dotfile(lowered):
        return True
    return any(lowered.endswith(suffix) for suffix in DEFAULT_EXCLUDED_FILE_SUFFIXES)
