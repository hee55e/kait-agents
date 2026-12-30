from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from pathlib import Path
from typing import Any, Literal, TypeAlias

GitDiffKind: TypeAlias = Literal["unstaged", "staged"]
GitChangeKind: TypeAlias = Literal[
    "modified",
    "added",
    "deleted",
    "renamed",
    "copied",
    "untracked",
    "conflicted",
    "binary",
]
GitErrorCode: TypeAlias = Literal[
    "git_not_available",
    "repo_not_found",
    "repo_outside_allowed_roots",
    "filesystem_config_missing",
    "path_outside_repo",
    "path_not_changed",
    "diff_too_large",
    "mutation_rejected",
    "git_command_failed",
    "timeout",
]


class GitServiceError(Exception):
    """Normalized Git viewport/service error.

    The message is safe for UI display. Command arguments and raw stderr are not
    exposed as the public source of truth; details are intentionally compact.
    """

    def __init__(
        self,
        error_code: GitErrorCode,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.details = dict(details or {})

    def to_response(self) -> dict[str, Any]:
        response: dict[str, Any] = {
            "success": False,
            "ok": False,
            "type": "git_error",
            "error_code": self.error_code,
            "message": self.message,
            "error": self.message,
        }
        if self.details:
            response["details"] = dict(self.details)
        return response


@dataclass(frozen=True)
class GitViewportLimits:
    max_repositories: int = 200
    max_repository_scan_depth: int = 4
    max_changed_files: int = 2000
    max_diff_bytes: int = 512_000
    max_files: int = 2000
    max_hunks: int | None = None
    git_command_timeout_seconds: float = 10.0
    repository_discovery_timeout_seconds: float = 45.0
    # Source Control viewport creation must never block the global viewport
    # session manager while repository discovery walks filesystem roots.  The
    # session returns quickly with `discovery_loading=true` and streams results
    # when discovery completes.
    repository_discovery_result_timeout_seconds: float = 0.5

    @classmethod
    def from_config(cls, config: dict[str, Any] | None = None) -> "GitViewportLimits":
        raw = dict(config or {})

        def _int_value(key: str, default: int) -> int:
            try:
                return max(0, int(raw.get(key, default)))
            except (TypeError, ValueError):
                return default

        def _float_value(key: str, default: float) -> float:
            try:
                return max(0.1, float(raw.get(key, default)))
            except (TypeError, ValueError):
                return default

        max_hunks_raw = raw.get("max_hunks", raw.get("maxHunks"))
        try:
            max_hunks = int(max_hunks_raw) if max_hunks_raw is not None else None
            if max_hunks is not None and max_hunks < 0:
                max_hunks = None
        except (TypeError, ValueError):
            max_hunks = None

        return cls(
            max_repositories=_int_value("max_repositories", cls.max_repositories),
            max_repository_scan_depth=_int_value("max_repository_scan_depth", cls.max_repository_scan_depth),
            max_changed_files=_int_value("max_changed_files", cls.max_changed_files),
            max_diff_bytes=_int_value("max_diff_bytes", cls.max_diff_bytes),
            max_files=_int_value("max_files", cls.max_files),
            max_hunks=max_hunks,
            git_command_timeout_seconds=_float_value(
                "git_command_timeout_seconds",
                cls.git_command_timeout_seconds,
            ),
            repository_discovery_timeout_seconds=_float_value(
                "repository_discovery_timeout_seconds",
                cls.repository_discovery_timeout_seconds,
            ),
            repository_discovery_result_timeout_seconds=_float_value(
                "repository_discovery_result_timeout_seconds",
                cls.repository_discovery_result_timeout_seconds,
            ),
        )


@dataclass(frozen=True)
class GitBranchSummary:
    name: str | None = None
    upstream: str | None = None
    ahead: int | None = None
    behind: int | None = None
    head_sha: str | None = None


@dataclass(frozen=True)
class GitStatusCounts:
    staged: int = 0
    unstaged: int = 0
    untracked: int = 0
    conflicted: int = 0
    renamed: int = 0
    deleted: int = 0
    binary: int = 0


@dataclass(frozen=True)
class GitChangedFile:
    repo_id: str
    path: str
    display_path: str
    staged_status: str | None = None
    unstaged_status: str | None = None
    old_path: str | None = None
    conflict_status: str | None = None
    is_untracked: bool = False
    is_renamed: bool = False
    is_deleted: bool = False
    is_binary: bool = False
    language: str | None = None
    additions: int | None = None
    deletions: int | None = None


@dataclass(frozen=True)
class GitStatusSummary:
    repo_id: str
    branch: GitBranchSummary
    counts: GitStatusCounts
    files: list[GitChangedFile]
    is_clean: bool
    has_conflicts: bool
    refreshed_at: str
    truncated: bool = False


@dataclass(frozen=True)
class GitRepositorySummary:
    repo_id: str
    name: str
    root_path: str
    display_path: str
    branch: str | None = None
    head_sha: str | None = None
    is_worktree: bool = False
    is_submodule: bool = False
    is_bare: bool = False
    status_counts: GitStatusCounts | None = None
    last_scanned_at: str = ""


@dataclass(frozen=True)
class GitDiffLimits:
    max_bytes: int
    max_files: int
    max_hunks: int | None = None


@dataclass(frozen=True)
class GitDiffStats:
    additions: int | None = None
    deletions: int | None = None
    hunks: int | None = None


@dataclass(frozen=True)
class GitFileDiffResponse:
    repo_id: str
    path: str
    diff_kind: GitDiffKind
    change_kind: GitChangeKind
    unified_diff: str | None
    is_binary: bool
    is_too_large: bool
    truncated: bool
    limits: GitDiffLimits
    stats: GitDiffStats
    loaded_at: str
    old_path: str | None = None


@dataclass(frozen=True)
class GitMutationResult:
    ok: bool
    repo_id: str
    action: Literal["stage_file", "unstage_file"]
    paths: list[str]
    status: GitStatusSummary
    message: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class GitCommandResult:
    returncode: int
    stdout: str
    stderr: str
    args: tuple[str, ...] = ()


def to_plain_data(value: Any) -> Any:
    """Convert service dataclasses into JSON-serializable dictionaries."""
    if is_dataclass(value):
        return to_plain_data(asdict(value))
    if isinstance(value, dict):
        return {str(key): to_plain_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_plain_data(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value
