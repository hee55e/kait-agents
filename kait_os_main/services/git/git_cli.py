from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Iterable, Sequence

from kait_os_main.utils.subprocess_text import run_subprocess_text

from .models import GitCommandResult, GitServiceError, GitViewportLimits


def normalize_path(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def path_is_within(candidate: str | Path, root: str | Path) -> bool:
    candidate_path = normalize_path(candidate)
    root_path = normalize_path(root)
    try:
        candidate_path.relative_to(root_path)
        return True
    except ValueError:
        pass

    try:
        candidate_norm = os.path.normcase(str(candidate_path))
        root_norm = os.path.normcase(str(root_path))
        return os.path.commonpath([candidate_norm, root_norm]) == root_norm
    except (OSError, ValueError):
        return False


def first_containing_root(candidate: str | Path, roots: Iterable[str | Path]) -> Path | None:
    for root in roots:
        try:
            if path_is_within(candidate, root):
                return normalize_path(root)
        except Exception:
            continue
    return None


def display_path_for(candidate: str | Path, roots: Iterable[str | Path]) -> str:
    candidate_path = normalize_path(candidate)
    root = first_containing_root(candidate_path, roots)
    if root is not None:
        try:
            return str(candidate_path.relative_to(root)) or candidate_path.name
        except ValueError:
            pass
    return str(candidate_path)


def sanitize_git_stderr(stderr: str | None, *, limit: int = 800) -> str:
    text = (stderr or "").strip()
    if not text:
        return ""
    # Avoid leaking long command output or credential-bearing remote URLs.
    redacted = text
    if "@" in redacted:
        redacted = redacted.replace("https://", "https://[redacted]@")
        redacted = redacted.replace("http://", "http://[redacted]@")
    if len(redacted) > limit:
        return redacted[:limit].rstrip() + "..."
    return redacted


class GitCliRunner:
    """Argument-list based Git CLI runner with repo/allowed-root guards."""

    def __init__(
        self,
        *,
        allowed_roots: Sequence[str | Path] | None = None,
        unrestricted: bool = False,
        limits: GitViewportLimits | None = None,
        git_executable: str = "git",
    ) -> None:
        self.allowed_roots = [normalize_path(root) for root in (allowed_roots or [])]
        self.unrestricted = bool(unrestricted)
        self.limits = limits or GitViewportLimits()
        self.git_executable = git_executable or "git"

    def assert_path_allowed(self, path: str | Path, *, error_code: str = "repo_outside_allowed_roots") -> Path:
        resolved = normalize_path(path)
        if self.unrestricted:
            return resolved
        if not self.allowed_roots:
            raise GitServiceError(
                "filesystem_config_missing",
                "No allowed filesystem roots are configured for Git operations. Configure the Filesystem connector allowed directories or enable an explicit unrestricted local filesystem policy.",
                details={"reason": "filesystem_config_missing", "allowed_roots_count": 0},
            )
        if first_containing_root(resolved, self.allowed_roots) is None:
            safe_code = "path_outside_repo" if error_code == "path_outside_repo" else "repo_outside_allowed_roots"
            raise GitServiceError(
                safe_code,
                "Requested Git path is outside allowed filesystem roots.",
                details={"display_path": display_path_for(resolved, self.allowed_roots)},
            )
        return resolved

    def assert_repo_allowed(self, repo_root: str | Path) -> Path:
        resolved = self.assert_path_allowed(repo_root, error_code="repo_outside_allowed_roots")
        if not resolved.exists() or not resolved.is_dir():
            raise GitServiceError(
                "repo_not_found",
                "Git repository root does not exist.",
                details={"display_path": display_path_for(resolved, self.allowed_roots)},
            )
        return resolved

    def assert_repo_relative_path(self, repo_root: str | Path, path: str | Path) -> str:
        repo = self.assert_repo_allowed(repo_root)
        raw_path = Path(path)
        candidate = raw_path if raw_path.is_absolute() else repo / raw_path
        resolved = normalize_path(candidate)
        if not path_is_within(resolved, repo):
            raise GitServiceError(
                "path_outside_repo",
                "Requested path is outside the selected Git repository.",
            )
        try:
            relative = resolved.relative_to(repo)
        except ValueError:
            relative = Path(os.path.relpath(resolved, repo))
        normalized = relative.as_posix()
        if normalized in ("", ".") or normalized.startswith("../"):
            raise GitServiceError(
                "path_outside_repo",
                "Requested path is outside the selected Git repository.",
            )
        return normalized

    def run(
        self,
        repo_root: str | Path,
        args: Sequence[str],
        *,
        timeout_seconds: float | None = None,
        check: bool = False,
    ) -> GitCommandResult:
        repo = self.assert_repo_allowed(repo_root)
        command = [self.git_executable, "-C", str(repo), *[str(arg) for arg in args]]
        env = os.environ.copy()
        env.setdefault("GIT_TERMINAL_PROMPT", "0")
        env.setdefault("GCM_INTERACTIVE", "Never")
        try:
            completed = run_subprocess_text(
                command,
                capture_output=True,
                timeout=timeout_seconds or self.limits.git_command_timeout_seconds,
                check=False,
                env=env,
            )
        except FileNotFoundError as exc:
            raise GitServiceError(
                "git_not_available",
                "Git executable is not available on this system.",
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise GitServiceError(
                "timeout",
                "Git command timed out.",
                details={"stderr": sanitize_git_stderr(getattr(exc, "stderr", None))},
            ) from exc

        result = GitCommandResult(
            returncode=int(completed.returncode),
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
            args=tuple(command),
        )
        if check and result.returncode != 0:
            raise GitServiceError(
                "git_command_failed",
                "Git command failed.",
                details={"stderr": sanitize_git_stderr(result.stderr), "exit_code": result.returncode},
            )
        return result

    def run_at_path(
        self,
        path: str | Path,
        args: Sequence[str],
        *,
        timeout_seconds: float | None = None,
        check: bool = False,
    ) -> GitCommandResult:
        candidate = self.assert_path_allowed(path)
        if not candidate.exists() or not candidate.is_dir():
            raise GitServiceError(
                "repo_not_found",
                "Git command path does not exist.",
                details={"display_path": display_path_for(candidate, self.allowed_roots)},
            )
        return self.run(candidate, args, timeout_seconds=timeout_seconds, check=check)
