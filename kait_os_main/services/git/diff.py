from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .git_cli import GitCliRunner
from .models import (
    GitChangeKind,
    GitDiffKind,
    GitDiffLimits,
    GitDiffStats,
    GitFileDiffResponse,
    GitServiceError,
    GitViewportLimits,
)
from .models import GitChangedFile, GitStatusSummary


_BINARY_MARKERS = (
    "Binary files ",
    "GIT binary patch",
    "Binary file ",
)


@dataclass(frozen=True)
class GitNumstatEntry:
    path: str
    additions: int | None
    deletions: int | None
    is_binary: bool = False
    old_path: str | None = None


def _parse_numstat_count(value: str) -> int | None:
    if value == "-":
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return None


def parse_git_numstat_z(stdout: str | None) -> list[GitNumstatEntry]:
    """Parse `git diff --numstat -z` output.

    The Source Control sidebar needs line deltas without loading full patches.
    `--numstat -z` keeps paths machine-readable, including spaces and rename
    records (`add\tdel\t\0old\0new\0`).  Binary files use `-` counts.
    """
    if not stdout:
        return []
    records = stdout.split("\0") if "\0" in stdout else stdout.splitlines()
    entries: list[GitNumstatEntry] = []
    index = 0
    while index < len(records):
        record = records[index]
        index += 1
        if not record:
            continue
        parts = record.split("\t", 2)
        if len(parts) < 3:
            continue
        additions_raw, deletions_raw, path = parts
        old_path: str | None = None
        if path == "":
            old_path = records[index] if index < len(records) else None
            index += 1
            path = records[index] if index < len(records) else ""
            index += 1
        if not path:
            continue
        additions = _parse_numstat_count(additions_raw)
        deletions = _parse_numstat_count(deletions_raw)
        entries.append(
            GitNumstatEntry(
                path=Path(path).as_posix(),
                old_path=Path(old_path).as_posix() if old_path else None,
                additions=additions,
                deletions=deletions,
                is_binary=additions_raw == "-" or deletions_raw == "-",
            )
        )
    return entries


def count_diff_hunks(unified_diff: str | None) -> int | None:
    if unified_diff is None:
        return None
    return sum(1 for line in unified_diff.splitlines() if line.startswith("@@"))


def calculate_diff_stats(unified_diff: str | None) -> GitDiffStats:
    if not unified_diff:
        return GitDiffStats(additions=None, deletions=None, hunks=count_diff_hunks(unified_diff))
    additions = 0
    deletions = 0
    for line in unified_diff.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            additions += 1
        elif line.startswith("-"):
            deletions += 1
    return GitDiffStats(additions=additions, deletions=deletions, hunks=count_diff_hunks(unified_diff))


def is_binary_diff(unified_diff: str | None) -> bool:
    if not unified_diff:
        return False
    return any(marker in unified_diff for marker in _BINARY_MARKERS)


def infer_change_kind(changed_file: GitChangedFile | None, diff_kind: GitDiffKind) -> GitChangeKind:
    if changed_file is None:
        return "modified"
    if changed_file.is_binary:
        return "binary"
    if changed_file.conflict_status:
        return "conflicted"
    if changed_file.is_untracked:
        return "untracked"
    if changed_file.is_renamed:
        return "renamed"
    status = changed_file.staged_status if diff_kind == "staged" else changed_file.unstaged_status
    if status == "added":
        return "added"
    if status == "deleted" or changed_file.is_deleted:
        return "deleted"
    if status == "renamed":
        return "renamed"
    if status == "copied":
        return "copied"
    if status == "conflicted":
        return "conflicted"
    return "modified"


def find_changed_file(status: GitStatusSummary, path: str) -> GitChangedFile | None:
    normalized = Path(path).as_posix()
    for changed_file in status.files:
        if changed_file.path == normalized or changed_file.old_path == normalized:
            return changed_file
    return None


class GitDiffService:
    def __init__(self, runner: GitCliRunner, *, limits: GitViewportLimits | None = None) -> None:
        self.runner = runner
        self.limits = limits or runner.limits

    def load_file_diff(
        self,
        *,
        repo_root: str | Path,
        repo_id: str,
        path: str,
        diff_kind: GitDiffKind,
        status: GitStatusSummary,
    ) -> GitFileDiffResponse:
        if diff_kind not in ("unstaged", "staged"):
            raise GitServiceError("git_command_failed", "diff_kind must be 'unstaged' or 'staged'.")

        relative_path = self.runner.assert_repo_relative_path(repo_root, path)
        changed_file = find_changed_file(status, relative_path)
        if changed_file is None:
            raise GitServiceError(
                "path_not_changed",
                "Requested path is not reported as changed in the selected Git repository.",
            )

        args = self._diff_args(changed_file, relative_path, diff_kind)
        result = self.runner.run(repo_root, args, check=False)
        # git diff --no-index returns 1 when differences exist; regular diff can
        # also return 0 for existing diffs. Treat >1 as command failure.
        if result.returncode not in (0, 1):
            raise GitServiceError(
                "git_command_failed",
                "Git diff command failed.",
                details={"stderr": result.stderr.strip()[:800], "exit_code": result.returncode},
            )

        stdout = result.stdout or ""
        encoded_size = len(stdout.encode("utf-8", errors="replace"))
        too_large = encoded_size > self.limits.max_diff_bytes
        binary = changed_file.is_binary or is_binary_diff(stdout)
        unified_diff = None if binary or too_large else stdout
        stats = calculate_diff_stats(unified_diff)
        return GitFileDiffResponse(
            repo_id=repo_id,
            path=relative_path,
            old_path=changed_file.old_path,
            diff_kind=diff_kind,
            change_kind="binary" if binary else infer_change_kind(changed_file, diff_kind),
            unified_diff=unified_diff,
            is_binary=binary,
            is_too_large=too_large,
            truncated=too_large,
            limits=GitDiffLimits(
                max_bytes=self.limits.max_diff_bytes,
                max_files=self.limits.max_files,
                max_hunks=self.limits.max_hunks,
            ),
            stats=stats,
            loaded_at=datetime.now(UTC).isoformat(),
        )

    def _diff_args(self, changed_file: GitChangedFile, relative_path: str, diff_kind: GitDiffKind) -> list[str]:
        if changed_file.is_untracked:
            if diff_kind == "staged":
                raise GitServiceError(
                    "path_not_changed",
                    "Untracked files do not have a staged diff until they are added.",
                )
            # Git for Windows accepts /dev/null in git-diff --no-index. This is
            # covered by the Windows verification item in the implementation spec.
            return ["diff", "--no-index", "--", "/dev/null", relative_path]
        if diff_kind == "staged":
            if not changed_file.staged_status:
                raise GitServiceError("path_not_changed", "No staged diff exists for the selected path.")
            return ["diff", "--cached", "--", relative_path]
        if not changed_file.unstaged_status:
            raise GitServiceError("path_not_changed", "No unstaged diff exists for the selected path.")
        return ["diff", "--", relative_path]
