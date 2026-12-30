from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable, Sequence

from kait_os_main.core.runtime.service_ports import load_filesystem_config

from .diff import GitDiffService, parse_git_numstat_z
from .git_cli import GitCliRunner
from .models import (
    GitChangedFile,
    GitDiffKind,
    GitFileDiffResponse,
    GitMutationResult,
    GitRepositorySummary,
    GitServiceError,
    GitStatusSummary,
    GitViewportLimits,
)
from .repository_discovery import GitRepositoryDiscovery, stable_repo_id
from .status import parse_porcelain_v2_status


class GitService:
    """Git Diff Review product service.

    This service owns Git viewport read/mutation behavior. It deliberately does
    not reuse the prompt filesystem git-context filter as a product owner.
    """

    def __init__(
        self,
        *,
        context: dict[str, Any] | None = None,
        allowed_roots: Sequence[str | Path] | None = None,
        unrestricted: bool = False,
        limits: GitViewportLimits | None = None,
        git_executable: str = "git",
    ) -> None:
        self.context = dict(context or {})
        self.limits = limits or GitViewportLimits.from_config(self.context.get("git_viewport_limits"))
        self.runner = GitCliRunner(
            allowed_roots=allowed_roots,
            unrestricted=unrestricted,
            limits=self.limits,
            git_executable=git_executable,
        )
        self.discovery = GitRepositoryDiscovery(self.runner, limits=self.limits)
        self.diff_service = GitDiffService(self.runner, limits=self.limits)
        self._repository_cache: dict[str, GitRepositorySummary] = {}

    def _preferred_repository_candidates(self) -> list[str | Path]:
        """Return cwd/workspace candidates in Codex-style priority order."""
        candidates: list[str | Path] = []
        for key in (
            "initial_repo_root",
            "repo_root",
            "working_directory",
            "workspace_root",
            "root_path",
            "cwd",
        ):
            value = self.context.get(key)
            if isinstance(value, (str, Path)) and str(value).strip():
                candidates.append(value)
        try:
            candidates.append(Path.cwd())
        except OSError:
            pass
        return candidates

    def seed_preferred_repository(
        self,
        candidates: Iterable[str | Path] | None = None,
        *,
        refresh_status_counts: bool = False,
    ) -> GitRepositorySummary | None:
        """Seed the repository cache from current workspace/cwd before broad discovery.

        Codex starts source-control work from the current working directory's Git
        root.  KAIT keeps the same UX affordance while still enforcing the
        Filesystem connector allow-list through ``GitRepositoryDiscovery``.
        Invalid/outside/non-repository candidates are ignored; fatal missing
        filesystem configuration is intentionally surfaced by broad discovery so
        the viewport can render the existing configuration failure state.
        """
        for candidate in candidates if candidates is not None else self._preferred_repository_candidates():
            try:
                summary = self.discovery.build_summary(candidate, refresh_status_counts=refresh_status_counts)
            except GitServiceError:
                continue
            self._repository_cache[summary.repo_id] = summary
            return summary
        return None

    @classmethod
    async def from_context(cls, context: dict[str, Any] | None = None) -> "GitService":
        context_payload = dict(context or {})
        config = await load_filesystem_config(context_payload)
        return cls(
            context=context_payload,
            allowed_roots=list(config.allowed_paths or []),
            unrestricted=bool(config.unrestricted),
            limits=GitViewportLimits.from_config(context_payload.get("git_viewport_limits")),
        )

    @classmethod
    def for_allowed_roots(
        cls,
        allowed_roots: Sequence[str | Path],
        *,
        limits: GitViewportLimits | None = None,
        unrestricted: bool = False,
    ) -> "GitService":
        return cls(allowed_roots=allowed_roots, unrestricted=unrestricted, limits=limits)

    def list_repositories(self, *, refresh: bool = False, cancel_event: object | None = None) -> list[GitRepositorySummary]:
        discovered = self.discovery.discover(refresh_status_counts=refresh, cancel_event=cancel_event)
        merged: dict[str, GitRepositorySummary] = dict(self._repository_cache)
        for repository in discovered:
            merged[repository.repo_id] = repository
        repositories = sorted(merged.values(), key=lambda item: item.display_path.lower())
        self._repository_cache = {repository.repo_id: repository for repository in repositories}
        return repositories

    def resolve_repository(self, repo_id: str) -> GitRepositorySummary:
        normalized = (repo_id or "").strip()
        if not normalized:
            raise GitServiceError("repo_not_found", "Repository id is required.")
        repository = self._repository_cache.get(normalized)
        if repository is not None:
            return repository
        # Cache may be empty at session start or after restart; discovery remains
        # the owner of repo_id -> root mapping instead of trusting public paths.
        self.list_repositories(refresh=False)
        repository = self._repository_cache.get(normalized)
        if repository is None:
            raise GitServiceError("repo_not_found", "Selected Git repository was not found.")
        return repository

    def get_status(self, repo_id: str) -> GitStatusSummary:
        repository = self.resolve_repository(repo_id)
        result = self.runner.run(
            repository.root_path,
            ["status", "--porcelain=v2", "-z", "--branch"],
            check=False,
        )
        if result.returncode != 0:
            raise GitServiceError(
                "git_command_failed",
                "Git status command failed.",
                details={"stderr": result.stderr.strip()[:800], "exit_code": result.returncode},
            )
        status = parse_porcelain_v2_status(
            result.stdout,
            repo_id=repo_id,
            limits=self.limits,
        )
        status = self._enrich_status_diff_stats(repository.root_path, status)
        self._repository_cache[repo_id] = GitRepositorySummary(
            repo_id=repository.repo_id,
            name=repository.name,
            root_path=repository.root_path,
            display_path=repository.display_path,
            branch=status.branch.name or repository.branch,
            head_sha=status.branch.head_sha or repository.head_sha,
            is_worktree=repository.is_worktree,
            is_submodule=repository.is_submodule,
            is_bare=repository.is_bare,
            status_counts=status.counts,
            last_scanned_at=status.refreshed_at,
        )
        return status

    def _read_numstat_by_path(self, repo_root: str | Path, *, staged: bool) -> dict[str, tuple[int | None, int | None, bool]]:
        args = ["diff"]
        if staged:
            args.append("--cached")
        args.extend(["--numstat", "-z", "--"])
        result = self.runner.run(repo_root, args, check=False)
        if result.returncode not in (0, 1):
            return {}
        stats: dict[str, tuple[int | None, int | None, bool]] = {}
        for entry in parse_git_numstat_z(result.stdout):
            stats[entry.path] = (entry.additions, entry.deletions, entry.is_binary)
        return stats

    def _enrich_status_diff_stats(self, repo_root: str | Path, status: GitStatusSummary) -> GitStatusSummary:
        """Attach cheap `git diff --numstat` deltas to status files.

        This keeps the Source Control list/toolbar informative without loading
        full patches.  Untracked files intentionally remain unknown here; full
        untracked file diffing is path-scoped and can be expensive for broad
        worktrees.
        """
        unstaged_stats = self._read_numstat_by_path(repo_root, staged=False)
        staged_stats = self._read_numstat_by_path(repo_root, staged=True)
        if not unstaged_stats and not staged_stats:
            return status

        files: list[GitChangedFile] = []
        for changed in status.files:
            additions = 0
            deletions = 0
            has_known_delta = False
            is_binary = changed.is_binary
            for stats_by_path, enabled in (
                (staged_stats, bool(changed.staged_status)),
                (unstaged_stats, bool(changed.unstaged_status or changed.is_untracked)),
            ):
                if not enabled or changed.path not in stats_by_path:
                    continue
                next_additions, next_deletions, binary = stats_by_path[changed.path]
                is_binary = is_binary or binary
                if next_additions is not None:
                    additions += next_additions
                    has_known_delta = True
                if next_deletions is not None:
                    deletions += next_deletions
                    has_known_delta = True
            files.append(
                replace(
                    changed,
                    additions=additions if has_known_delta else changed.additions,
                    deletions=deletions if has_known_delta else changed.deletions,
                    is_binary=is_binary,
                )
            )
        return replace(status, files=files)

    def get_file_diff(
        self,
        *,
        repo_id: str,
        path: str,
        diff_kind: GitDiffKind = "unstaged",
    ) -> GitFileDiffResponse:
        repository = self.resolve_repository(repo_id)
        status = self.get_status(repo_id)
        return self.diff_service.load_file_diff(
            repo_root=repository.root_path,
            repo_id=repo_id,
            path=path,
            diff_kind=diff_kind,
            status=status,
        )

    def stage_file(self, *, repo_id: str, path: str) -> GitMutationResult:
        repository = self.resolve_repository(repo_id)
        relative_path = self.runner.assert_repo_relative_path(repository.root_path, path)
        result = self.runner.run(repository.root_path, ["add", "--", relative_path], check=False)
        if result.returncode != 0:
            raise GitServiceError(
                "git_command_failed",
                "Git stage command failed.",
                details={"stderr": result.stderr.strip()[:800], "exit_code": result.returncode},
            )
        status = self.get_status(repo_id)
        return GitMutationResult(
            ok=True,
            repo_id=repo_id,
            action="stage_file",
            paths=[relative_path],
            status=status,
            message="File staged.",
        )

    def unstage_file(self, *, repo_id: str, path: str) -> GitMutationResult:
        repository = self.resolve_repository(repo_id)
        relative_path = self.runner.assert_repo_relative_path(repository.root_path, path)
        result = self.runner.run(repository.root_path, ["restore", "--staged", "--", relative_path], check=False)
        if result.returncode != 0:
            # Compatibility fallback for older Git versions; still argument-list
            # based and scoped to the selected repository.
            result = self.runner.run(repository.root_path, ["reset", "HEAD", "--", relative_path], check=False)
        if result.returncode != 0:
            raise GitServiceError(
                "git_command_failed",
                "Git unstage command failed.",
                details={"stderr": result.stderr.strip()[:800], "exit_code": result.returncode},
            )
        status = self.get_status(repo_id)
        return GitMutationResult(
            ok=True,
            repo_id=repo_id,
            action="unstage_file",
            paths=[relative_path],
            status=status,
            message="File unstaged.",
        )


def repo_id_for_path(path: str | Path) -> str:
    return stable_repo_id(path)
