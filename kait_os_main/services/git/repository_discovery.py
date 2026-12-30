from __future__ import annotations

import hashlib
import os
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

from .git_cli import GitCliRunner, display_path_for, normalize_path, path_is_within
from .models import GitRepositorySummary, GitServiceError, GitStatusCounts, GitViewportLimits

_SKIP_DIR_NAMES = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".hypothesis",
    ".venv",
    "venv",
    "dist",
    "build",
    ".next",
    ".turbo",
    ".kait-runtime",
}


def stable_repo_id(root_path: str | Path) -> str:
    normalized = os.path.normcase(str(normalize_path(root_path)))
    digest = hashlib.sha256(normalized.encode("utf-8", errors="replace")).hexdigest()[:16]
    return f"repo_{digest}"


def is_git_metadata_present(candidate: Path) -> bool:
    git_path = candidate / ".git"
    return git_path.is_dir() or git_path.is_file()


def is_broad_filesystem_root(candidate: str | Path) -> bool:
    """Return True for roots such as ``C:\\`` or POSIX ``/``.

    Git discovery must not treat broad drive roots as ordinary project folders
    when more specific connector roots are available: a Source Control viewport
    should not recursively walk an entire disk just because file tools are
    allowed to access that disk.
    """
    path = normalize_path(candidate)
    return path.parent == path


def normalize_git_scan_roots(roots: Sequence[str | Path]) -> list[Path]:
    """Normalize and bound repository-discovery scan roots.

    FileSystem connector ``allowed_paths`` can contain broad runtime mounts
    (for example ``C:\\``/``D:\\``/``E:\\``) alongside precise project roots.
    Broad roots are useful for filesystem tools, but scanning them for Git
    repositories is too expensive and can make viewport creation hit the
    frontend 60s timeout.  When at least one specific root is present, keep the
    specific roots and drop broad filesystem roots from the discovery traversal.
    """
    normalized: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        try:
            path = normalize_path(root)
        except Exception:
            continue
        key = os.path.normcase(str(path))
        if key in seen:
            continue
        seen.add(key)
        normalized.append(path)

    specific_roots = [root for root in normalized if not is_broad_filesystem_root(root)]
    return specific_roots or normalized


class GitRepositoryDiscovery:
    def __init__(
        self,
        runner: GitCliRunner,
        *,
        scan_roots: Sequence[str | Path] | None = None,
        limits: GitViewportLimits | None = None,
    ) -> None:
        self.runner = runner
        self.scan_roots = normalize_git_scan_roots(scan_roots or runner.allowed_roots)
        self._scan_root_keys = {os.path.normcase(str(root)) for root in self.scan_roots}
        self.limits = limits or runner.limits

    def discover(
        self,
        *,
        refresh_status_counts: bool = False,
        cancel_event: Any | None = None,
    ) -> list[GitRepositorySummary]:
        discovered: dict[str, GitRepositorySummary] = {}
        processed_candidates: set[str] = set()
        deadline = self._discovery_deadline()
        if not self.runner.unrestricted and not self.scan_roots:
            raise GitServiceError(
                "filesystem_config_missing",
                "No allowed filesystem roots are configured for Git operations. Configure the Filesystem connector allowed directories or enable an explicit unrestricted local filesystem policy.",
                details={"reason": "filesystem_config_missing", "allowed_roots_count": 0},
            )
        for root in self.scan_roots:
            self._raise_if_discovery_stopped(deadline, cancel_event, discovered_count=len(discovered), scan_root=root)
            try:
                root_path = self.runner.assert_path_allowed(root)
            except GitServiceError:
                continue
            if not root_path.exists() or not root_path.is_dir():
                continue
            for candidate in self._iter_candidate_repo_roots(root_path, deadline=deadline, cancel_event=cancel_event):
                self._raise_if_discovery_stopped(deadline, cancel_event, discovered_count=len(discovered), scan_root=root_path)
                candidate_key = os.path.normcase(str(normalize_path(candidate)))
                if candidate_key in processed_candidates:
                    continue
                processed_candidates.add(candidate_key)
                try:
                    summary = self.build_summary(candidate, refresh_status_counts=refresh_status_counts)
                except GitServiceError as exc:
                    if exc.error_code == "timeout":
                        raise
                    continue
                discovered.setdefault(summary.repo_id, summary)
                if len(discovered) >= self.limits.max_repositories:
                    return sorted(discovered.values(), key=lambda item: item.display_path.lower())
        return sorted(discovered.values(), key=lambda item: item.display_path.lower())

    def resolve_repository_root(self, repo_root: str | Path) -> Path:
        candidate = self.runner.assert_path_allowed(repo_root)
        result = self.runner.run_at_path(candidate, ["rev-parse", "--show-toplevel"], check=False)
        if result.returncode != 0:
            raise GitServiceError(
                "repo_not_found",
                "Path is not inside a Git repository.",
                details={"display_path": display_path_for(candidate, self.runner.allowed_roots)},
            )
        resolved = normalize_path(result.stdout.strip())
        self.runner.assert_repo_allowed(resolved)
        return resolved

    def _iter_candidate_repo_roots(
        self,
        scan_root: Path,
        *,
        deadline: float | None = None,
        cancel_event: Any | None = None,
    ) -> Iterable[Path]:
        scan_root_key = os.path.normcase(str(scan_root))
        queue: deque[tuple[Path, int]] = deque([(scan_root, 0)])
        seen: set[str] = set()
        while queue:
            self._raise_if_discovery_stopped(
                deadline,
                cancel_event,
                scanned_directory_count=len(seen),
                scan_root=scan_root,
            )
            current, depth = queue.popleft()
            key = os.path.normcase(str(current))
            if key in seen:
                continue
            seen.add(key)
            if not path_is_within(current, scan_root):
                continue
            if is_git_metadata_present(current):
                yield current
            if depth >= self.limits.max_repository_scan_depth:
                continue
            try:
                children = list(current.iterdir())
            except (OSError, PermissionError):
                continue
            for child in children:
                if not child.is_dir():
                    continue
                if child.name in _SKIP_DIR_NAMES:
                    continue
                if child.name.startswith(".") and child.name not in {".config"}:
                    continue
                child_key = os.path.normcase(str(normalize_path(child)))
                if child_key != scan_root_key and child_key in self._scan_root_keys:
                    # Another explicit connector root owns that subtree. Scanning
                    # it here as well duplicates directory traversal and Git CLI
                    # calls; the explicit root pass will preserve coverage.
                    continue
                queue.append((child, depth + 1))

    def _discovery_deadline(self) -> float | None:
        timeout_seconds = self.limits.repository_discovery_timeout_seconds
        if timeout_seconds <= 0:
            return None
        return time.monotonic() + timeout_seconds

    def _raise_if_discovery_stopped(
        self,
        deadline: float | None,
        cancel_event: Any | None,
        *,
        scanned_directory_count: int | None = None,
        discovered_count: int | None = None,
        scan_root: str | Path | None = None,
    ) -> None:
        cancelled = bool(cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)())
        timed_out = bool(deadline is not None and time.monotonic() >= deadline)
        if not cancelled and not timed_out:
            return
        details: dict[str, object] = {
            "reason": "repository_discovery_cancelled" if cancelled else "repository_discovery_timeout",
            "timeout_seconds": self.limits.repository_discovery_timeout_seconds,
        }
        if scanned_directory_count is not None:
            details["scanned_directory_count"] = scanned_directory_count
        if discovered_count is not None:
            details["discovered_count"] = discovered_count
        if scan_root is not None:
            details["scan_root"] = display_path_for(scan_root, self.runner.allowed_roots)
        raise GitServiceError(
            "timeout",
            "Git repository discovery was cancelled." if cancelled else "Git repository discovery exceeded the configured time budget.",
            details=details,
        )

    def build_summary(self, candidate: str | Path, *, refresh_status_counts: bool = False) -> GitRepositorySummary:
        """Build a repository summary for a candidate path within a Git repo.

        This is intentionally public for cwd/preferred-repository bootstrap. The
        same allowed-root and ``rev-parse --show-toplevel`` guards used by broad
        discovery are applied here, keeping Codex-style cwd-first startup inside
        KAIT's filesystem policy boundary.
        """
        repo_root = self.resolve_repository_root(candidate)
        repo_id = stable_repo_id(repo_root)
        branch = self._read_optional_git_value(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"])
        if branch == "HEAD":
            branch = None
        metadata_values = self._read_git_metadata_batch(repo_root)
        head_sha = metadata_values.get("head_sha")
        is_bare_text = metadata_values.get("is_bare")
        common_dir = metadata_values.get("common_dir")
        git_dir = metadata_values.get("git_dir")
        is_worktree = bool(common_dir and git_dir and normalize_path(repo_root / common_dir) != normalize_path(repo_root / git_dir))
        status_counts = self._read_status_counts(repo_root) if refresh_status_counts else None
        return GitRepositorySummary(
            repo_id=repo_id,
            name=repo_root.name or str(repo_root),
            root_path=str(repo_root),
            display_path=display_path_for(repo_root, self.runner.allowed_roots),
            branch=branch,
            head_sha=head_sha,
            is_worktree=is_worktree,
            is_submodule=(repo_root / ".git").is_file(),
            is_bare=(is_bare_text == "true"),
            status_counts=status_counts,
            last_scanned_at=datetime.now(UTC).isoformat(),
        )

    def _read_optional_git_value(self, repo_root: Path, args: Sequence[str]) -> str | None:
        result = self.runner.run(repo_root, args, check=False)
        if result.returncode != 0:
            return None
        value = result.stdout.strip()
        return value or None

    def _read_git_metadata_batch(self, repo_root: Path) -> dict[str, str | None]:
        """Read repository metadata with one safe rev-parse invocation.

        ``--short=12`` is intentionally omitted from this combined call because
        ``git rev-parse --show-toplevel --abbrev-ref HEAD --short=12 HEAD ...``
        applies ``--short`` to every printed object-ish token and can corrupt
        branch/toplevel parsing.  Keeping branch in its own command and deriving
        the short SHA locally preserves correctness while avoiding four extra
        subprocesses per repository on the viewport hot path.
        """
        result = self.runner.run(
            repo_root,
            [
                "rev-parse",
                "HEAD",
                "--is-bare-repository",
                "--git-common-dir",
                "--git-dir",
            ],
            check=False,
        )
        if result.returncode != 0:
            return {"head_sha": None, "is_bare": None, "common_dir": None, "git_dir": None}
        values = [line.strip() or None for line in result.stdout.splitlines()]
        full_head_sha = values[0] if len(values) > 0 else None
        return {
            "head_sha": full_head_sha[:12] if full_head_sha else None,
            "is_bare": values[1] if len(values) > 1 else None,
            "common_dir": values[2] if len(values) > 2 else None,
            "git_dir": values[3] if len(values) > 3 else None,
        }

    def _read_status_counts(self, repo_root: Path) -> GitStatusCounts | None:
        result = self.runner.run(repo_root, ["status", "--porcelain=v2", "-z", "--branch"], check=False)
        if result.returncode != 0:
            return None
        from .status import parse_porcelain_v2_status

        summary = parse_porcelain_v2_status(
            result.stdout,
            repo_id=stable_repo_id(repo_root),
            limits=self.limits,
        )
        return summary.counts
