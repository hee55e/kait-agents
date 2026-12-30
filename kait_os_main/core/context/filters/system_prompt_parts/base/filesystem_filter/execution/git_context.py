from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Any

from kait_os_main.utils.subprocess_text import run_subprocess_text

from ..contracts.constants import GIT_AB_PATTERN, GIT_CONTEXT_CACHE, GIT_QUERY_KEYWORDS


def is_git_related_query(text: str) -> bool:
    lowered = (text or "").lower()
    if not lowered:
        return False
    return any(keyword in lowered for keyword in GIT_QUERY_KEYWORDS)


def find_git_repo_root(start_path: str) -> str | None:
    try:
        path = Path(start_path).expanduser().resolve()
    except Exception:
        return None

    current = path if path.is_dir() else path.parent
    for candidate in [current, *current.parents]:
        if (candidate / ".git").exists():
            return str(candidate)
    return None


def run_git(cwd: str, args: list[str], *, timeout_seconds: float = 5.0) -> tuple[bool, str]:
    try:
        result = run_subprocess_text(
            ["git", "-C", cwd, *args],
            check=False,
            capture_output=True,
            timeout=timeout_seconds,
        )
    except FileNotFoundError:
        return False, "git_not_installed"
    except subprocess.TimeoutExpired:
        return False, "git_command_timeout"
    except Exception as exc:
        return False, f"git_command_error:{exc}"

    if result.returncode != 0:
        return False, (result.stderr or result.stdout or "git_command_failed").strip()
    return True, result.stdout


def collect_git_minimal(repo_root: str) -> dict[str, Any]:
    minimal: dict[str, Any] = {
        "branch": None,
        "head_oid": None,
        "upstream": None,
        "ahead": 0,
        "behind": 0,
        "staged": 0,
        "unstaged": 0,
        "untracked": 0,
        "dirty": None,
    }

    ok_branch, branch = run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"])
    if ok_branch:
        minimal["branch"] = (branch or "").strip() or None

    ok_head, head = run_git(repo_root, ["rev-parse", "--short=12", "HEAD"])
    if ok_head:
        minimal["head_oid"] = (head or "").strip() or None

    ok_upstream, upstream = run_git(
        repo_root,
        ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"],
    )
    if ok_upstream:
        minimal["upstream"] = (upstream or "").strip() or None

    return minimal


def parse_git_status_output(
    output: str,
    *,
    include_paths: bool = True,
    max_entries: int = 12,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "branch": "unknown",
        "head_oid": None,
        "upstream": None,
        "ahead": 0,
        "behind": 0,
        "staged": 0,
        "unstaged": 0,
        "untracked": 0,
        "dirty": False,
    }
    if include_paths:
        data["worktree"] = {
            "total": 0,
            "staged": 0,
            "unstaged": 0,
            "untracked": 0,
            "entries": [],
            "truncated": False,
        }

    safe_max_entries = max(0, int(max_entries))

    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith("# branch.head "):
            data["branch"] = line.removeprefix("# branch.head ").strip() or "unknown"
            continue
        if line.startswith("# branch.oid "):
            data["head_oid"] = line.removeprefix("# branch.oid ").strip() or None
            continue
        if line.startswith("# branch.upstream "):
            data["upstream"] = line.removeprefix("# branch.upstream ").strip() or None
            continue
        if line.startswith("# branch.ab "):
            match = GIT_AB_PATTERN.search(line)
            if match:
                data["ahead"] = int(match.group(1))
                data["behind"] = int(match.group(2))
            continue

        if line.startswith(("1 ", "2 ", "u ")):
            parts = line.split()
            path_text = ""
            if len(parts) >= 2:
                xy = parts[1]
                if len(xy) >= 2:
                    if xy[0] != ".":
                        data["staged"] += 1
                    if xy[1] != ".":
                        data["unstaged"] += 1
            if len(parts) >= 2:
                path_text = parts[-1]
            if include_paths:
                _append_worktree_entry(
                    data=data,
                    entry_type="change",
                    xy=(parts[1] if len(parts) >= 2 else ".."),
                    path_text=path_text,
                    max_entries=safe_max_entries,
                )
            continue

        if line.startswith("? "):
            data["untracked"] += 1
            if include_paths:
                path_text = line[2:].strip()
                _append_worktree_entry(
                    data=data,
                    entry_type="untracked",
                    xy="??",
                    path_text=path_text,
                    max_entries=safe_max_entries,
                )
            continue

    data["dirty"] = bool(data["staged"] or data["unstaged"] or data["untracked"])
    return data


def _append_worktree_entry(
    *,
    data: dict[str, Any],
    entry_type: str,
    xy: str,
    path_text: str,
    max_entries: int,
) -> None:
    worktree = data.get("worktree")
    if not isinstance(worktree, dict):
        return

    normalized_xy = (xy or "..").strip()
    if len(normalized_xy) < 2:
        normalized_xy = (normalized_xy + "..")[0:2]
    path_value = (path_text or "").strip()
    if " -> " in path_value:
        path_value = path_value.split(" -> ", 1)[1].strip() or path_value

    worktree["total"] = int(worktree.get("total") or 0) + 1
    if entry_type == "untracked":
        worktree["untracked"] = int(worktree.get("untracked") or 0) + 1
    else:
        if normalized_xy[0] != ".":
            worktree["staged"] = int(worktree.get("staged") or 0) + 1
        if normalized_xy[1] != ".":
            worktree["unstaged"] = int(worktree.get("unstaged") or 0) + 1

    entries = worktree.get("entries")
    if not isinstance(entries, list):
        entries = []
        worktree["entries"] = entries

    if len(entries) < max_entries:
        entries.append(
            {
                "path": path_value,
                "xy": normalized_xy,
                "type": entry_type,
            }
        )
    else:
        worktree["truncated"] = True


def collect_git_context(
    *,
    active_directories: dict[str, Any],
    user_query: str,
    timeout_seconds: float,
    cache_ttl_seconds: float,
    query_related_only: bool,
    include_worktree_summary: bool,
    worktree_max_entries: int,
    worktree_include_paths: bool,
) -> dict[str, Any]:
    query_related = is_git_related_query(user_query)
    if query_related_only and not query_related:
        return {"detected": False, "reason": "query_not_git_related", "query_related": False}

    directories = active_directories.get("directories") or []
    repo_root: str | None = None
    source_role = "none"
    source_path: str | None = None

    for item in directories:
        candidate_path = str(item.get("path") or "").strip()
        if not candidate_path:
            continue
        detected_root = find_git_repo_root(candidate_path)
        if not detected_root:
            continue
        repo_root = detected_root
        source_role = str(item.get("role") or "secondary")
        source_path = candidate_path
        break

    if not repo_root:
        return {
            "detected": False,
            "reason": "no_repository_in_active_directories",
            "query_related": query_related,
        }

    cache_key = (
        repo_root,
        query_related,
        bool(include_worktree_summary),
        int(worktree_max_entries),
        bool(worktree_include_paths),
    )
    cached = GIT_CONTEXT_CACHE.get(cache_key)
    now_ts = time.time()
    if cached and (now_ts - cached[0]) <= cache_ttl_seconds:
        cached_value = dict(cached[1])
        cached_value.setdefault("query_related", query_related)
        cached_value.setdefault("detected", True)
        return cached_value

    untracked_mode = "normal" if query_related else "no"
    ok, status_output = run_git(
        repo_root,
        ["status", "--porcelain=2", "--branch", f"--untracked-files={untracked_mode}"],
        timeout_seconds=timeout_seconds,
    )
    if not ok:
        minimal = collect_git_minimal(repo_root)
        fallback = {
            "detected": True,
            "repo_root": repo_root,
            "source_role": source_role,
            "source_path": source_path,
            "status_available": False,
            "error": status_output or "git_status_failed",
            "query_related": query_related,
            **minimal,
        }
        GIT_CONTEXT_CACHE[cache_key] = (now_ts, dict(fallback))
        return fallback

    parsed = parse_git_status_output(
        status_output,
        include_paths=bool(include_worktree_summary and worktree_include_paths),
        max_entries=int(worktree_max_entries),
    )
    if include_worktree_summary and "worktree" not in parsed:
        parsed["worktree"] = {
            "total": 0,
            "staged": 0,
            "unstaged": 0,
            "untracked": 0,
            "entries": [],
            "truncated": False,
        }
    parsed.update(
        {
            "detected": True,
            "repo_root": repo_root,
            "source_role": source_role,
            "source_path": source_path,
            "status_available": True,
            "query_related": query_related,
        }
    )
    GIT_CONTEXT_CACHE[cache_key] = (now_ts, dict(parsed))
    return parsed
