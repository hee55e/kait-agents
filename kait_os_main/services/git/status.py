from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from .models import (
    GitBranchSummary,
    GitChangedFile,
    GitStatusCounts,
    GitStatusSummary,
    GitViewportLimits,
)

_STATUS_MAP = {
    "M": "modified",
    "A": "added",
    "D": "deleted",
    "R": "renamed",
    "C": "copied",
    "U": "conflicted",
    "?": "untracked",
    "!": "ignored",
}

_LANGUAGE_BY_SUFFIX = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascriptreact",
    ".ts": "typescript",
    ".tsx": "typescriptreact",
    ".json": "json",
    ".md": "markdown",
    ".html": "html",
    ".css": "css",
    ".scss": "scss",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".xml": "xml",
    ".sql": "sql",
    ".sh": "shell",
    ".ps1": "powershell",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "c",
    ".hpp": "cpp",
    ".rb": "ruby",
    ".php": "php",
    ".toml": "toml",
}


def normalize_git_status_code(code: str | None) -> str | None:
    if not code or code == ".":
        return None
    return _STATUS_MAP.get(code, code.lower())


def detect_language(path: str) -> str | None:
    name = Path(path).name.lower()
    if name == "dockerfile":
        return "dockerfile"
    if name == "makefile":
        return "makefile"
    return _LANGUAGE_BY_SUFFIX.get(Path(path).suffix.lower())


def _parse_branch_line(line: str, branch: dict[str, object]) -> None:
    if line.startswith("# branch.oid "):
        value = line.removeprefix("# branch.oid ").strip()
        branch["head_sha"] = None if value == "(initial)" else value
    elif line.startswith("# branch.head "):
        value = line.removeprefix("# branch.head ").strip()
        branch["name"] = None if value == "(detached)" else value
    elif line.startswith("# branch.upstream "):
        value = line.removeprefix("# branch.upstream ").strip()
        branch["upstream"] = value or None
    elif line.startswith("# branch.ab "):
        for token in line.removeprefix("# branch.ab ").split():
            if token.startswith("+"):
                try:
                    branch["ahead"] = int(token[1:])
                except ValueError:
                    branch["ahead"] = None
            elif token.startswith("-"):
                try:
                    branch["behind"] = int(token[1:])
                except ValueError:
                    branch["behind"] = None


def _count_files(files: list[GitChangedFile]) -> GitStatusCounts:
    staged = 0
    unstaged = 0
    untracked = 0
    conflicted = 0
    renamed = 0
    deleted = 0
    binary = 0
    for changed in files:
        if changed.is_untracked:
            untracked += 1
        if changed.staged_status:
            staged += 1
        if changed.unstaged_status and not changed.is_untracked:
            unstaged += 1
        if changed.conflict_status or changed.staged_status == "conflicted" or changed.unstaged_status == "conflicted":
            conflicted += 1
        if changed.is_renamed:
            renamed += 1
        if changed.is_deleted or changed.staged_status == "deleted" or changed.unstaged_status == "deleted":
            deleted += 1
        if changed.is_binary:
            binary += 1
    return GitStatusCounts(
        staged=staged,
        unstaged=unstaged,
        untracked=untracked,
        conflicted=conflicted,
        renamed=renamed,
        deleted=deleted,
        binary=binary,
    )


def _split_porcelain_z(stdout: str) -> list[str]:
    if "\0" not in stdout:
        return [line for line in stdout.splitlines() if line]
    return [entry for entry in stdout.split("\0") if entry]


def _parse_tracked_entry(entry: str, repo_id: str) -> GitChangedFile | None:
    parts = entry.split(" ", 8)
    if len(parts) < 9:
        return None
    xy = parts[1]
    if len(xy) < 2:
        return None
    path = parts[8]
    staged_status = normalize_git_status_code(xy[0])
    unstaged_status = normalize_git_status_code(xy[1])
    conflict_status = "".join(code for code in xy if code == "U") or None
    return GitChangedFile(
        repo_id=repo_id,
        path=path,
        display_path=path,
        staged_status=staged_status,
        unstaged_status=unstaged_status,
        conflict_status=conflict_status,
        is_deleted=staged_status == "deleted" or unstaged_status == "deleted",
        language=detect_language(path),
    )


def _parse_renamed_entry(entry: str, old_path: str | None, repo_id: str) -> GitChangedFile | None:
    parts = entry.split(" ", 9)
    if len(parts) < 10:
        return None
    xy = parts[1]
    if len(xy) < 2:
        return None
    path = parts[9]
    staged_status = normalize_git_status_code(xy[0])
    unstaged_status = normalize_git_status_code(xy[1])
    return GitChangedFile(
        repo_id=repo_id,
        path=path,
        old_path=old_path,
        display_path=path,
        staged_status=staged_status,
        unstaged_status=unstaged_status,
        is_renamed=True,
        is_deleted=staged_status == "deleted" or unstaged_status == "deleted",
        language=detect_language(path),
    )


def _parse_unmerged_entry(entry: str, repo_id: str) -> GitChangedFile | None:
    parts = entry.split(" ", 10)
    if len(parts) < 11:
        return None
    xy = parts[1]
    path = parts[10]
    return GitChangedFile(
        repo_id=repo_id,
        path=path,
        display_path=path,
        staged_status=normalize_git_status_code(xy[0] if xy else "U"),
        unstaged_status=normalize_git_status_code(xy[1] if len(xy) > 1 else "U"),
        conflict_status=xy,
        is_deleted="D" in xy,
        language=detect_language(path),
    )


def parse_porcelain_v2_status(
    stdout: str,
    *,
    repo_id: str,
    refreshed_at: str | None = None,
    limits: GitViewportLimits | None = None,
) -> GitStatusSummary:
    """Parse `git status --porcelain=v2 -z --branch` output.

    This parser is deliberately independent from the prompt git-context filter;
    the viewport product service owns this read model.
    """
    limit = limits or GitViewportLimits()
    branch_payload: dict[str, object] = {
        "name": None,
        "upstream": None,
        "ahead": None,
        "behind": None,
        "head_sha": None,
    }
    files: list[GitChangedFile] = []
    entries = _split_porcelain_z(stdout or "")
    idx = 0
    truncated = False
    while idx < len(entries):
        entry = entries[idx]
        idx += 1
        if not entry:
            continue
        if entry.startswith("# "):
            _parse_branch_line(entry, branch_payload)
            continue
        if len(files) >= limit.max_changed_files:
            truncated = True
            continue
        if entry.startswith("? "):
            path = entry[2:]
            files.append(
                GitChangedFile(
                    repo_id=repo_id,
                    path=path,
                    display_path=path,
                    unstaged_status="untracked",
                    is_untracked=True,
                    language=detect_language(path),
                )
            )
            continue
        if entry.startswith("1 "):
            parsed = _parse_tracked_entry(entry, repo_id)
            if parsed is not None:
                files.append(parsed)
            continue
        if entry.startswith("2 "):
            old_path = entries[idx] if idx < len(entries) else None
            if old_path is not None:
                idx += 1
            parsed = _parse_renamed_entry(entry, old_path, repo_id)
            if parsed is not None:
                files.append(parsed)
            continue
        if entry.startswith("u "):
            parsed = _parse_unmerged_entry(entry, repo_id)
            if parsed is not None:
                files.append(parsed)
            continue

    counts = _count_files(files)
    refreshed = refreshed_at or datetime.now(UTC).isoformat()
    return GitStatusSummary(
        repo_id=repo_id,
        branch=GitBranchSummary(
            name=branch_payload.get("name") if isinstance(branch_payload.get("name"), str) else None,
            upstream=branch_payload.get("upstream") if isinstance(branch_payload.get("upstream"), str) else None,
            ahead=branch_payload.get("ahead") if isinstance(branch_payload.get("ahead"), int) else None,
            behind=branch_payload.get("behind") if isinstance(branch_payload.get("behind"), int) else None,
            head_sha=branch_payload.get("head_sha") if isinstance(branch_payload.get("head_sha"), str) else None,
        ),
        counts=counts,
        files=files,
        is_clean=not files,
        has_conflicts=counts.conflicted > 0,
        refreshed_at=refreshed,
        truncated=truncated,
    )
