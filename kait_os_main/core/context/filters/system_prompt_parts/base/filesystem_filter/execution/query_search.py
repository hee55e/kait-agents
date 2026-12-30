from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path
from typing import Any

from kait_os_main.utils.subprocess_text import run_subprocess_text

from ..contracts.constants import (
    QUERY_SEARCH_CACHE,
    QUERY_SEARCH_EXCLUDED_GLOBS,
    RG_LINE_PATTERN,
    SEARCH_INTENT_KEYWORDS,
    SEARCH_STOPWORDS,
)
from ..core.path_helpers import extract_path_tokens, is_path_within_allowed
from .git_context import find_git_repo_root


def is_search_intent_query(text: str) -> bool:
    lowered = (text or "").lower()
    if not lowered:
        return False
    if any(keyword in lowered for keyword in SEARCH_INTENT_KEYWORDS):
        return True
    return bool(extract_path_tokens(lowered))


def collect_query_search_context_sync(
    user_query: str,
    allowed_paths: list[str],
    active_directories: dict[str, Any],
    git_context: dict[str, Any],
    max_results: int,
    max_terms: int,
    timeout_seconds: float,
    max_per_term: int,
    rg_fallback: bool,
    cache_ttl_seconds: float,
) -> dict[str, Any]:
    if not allowed_paths:
        return {"enabled": True, "executed": False, "reason": "no_allowed_paths", "matches": []}

    terms = extract_search_terms(user_query, max_terms=max_terms)
    if not terms:
        return {"enabled": True, "executed": False, "reason": "no_search_terms", "matches": []}

    search_root = choose_query_search_root(
        allowed_paths=allowed_paths,
        active_directories=active_directories,
        git_context=git_context,
    )
    if not search_root:
        return {"enabled": True, "executed": False, "reason": "no_search_root", "matches": []}

    if not Path(search_root).exists():
        return {"enabled": True, "executed": False, "reason": "search_root_not_exists", "matches": []}

    cache_key = (search_root, tuple(terms), max_results, max_per_term)
    now_ts = time.time()
    cached = QUERY_SEARCH_CACHE.get(cache_key)
    if cached and (now_ts - cached[0]) <= cache_ttl_seconds:
        return dict(cached[1])

    repo_root = git_context.get("repo_root")
    if not (isinstance(repo_root, str) and repo_root and Path(repo_root).exists()):
        repo_root = find_git_repo_root(search_root)

    matches: list[dict[str, Any]] = []
    search_error: str | None = None
    if isinstance(repo_root, str) and repo_root:
        matches, search_error = search_with_git_grep(
            repo_root=repo_root,
            search_root=search_root,
            terms=terms,
            max_results=max_results,
            timeout_seconds=timeout_seconds,
        )
    elif rg_fallback:
        matches, search_error = search_with_rg(
            search_root=search_root,
            terms=terms,
            max_results=max_results,
            timeout_seconds=timeout_seconds,
        )
    else:
        return {
            "enabled": True,
            "executed": False,
            "reason": "non_git_root_rg_fallback_disabled",
            "search_root": search_root,
            "terms": terms,
            "matches": [],
        }

    result_payload = {
        "enabled": True,
        "executed": True,
        "search_root": search_root,
        "terms": terms,
        "matches": matches,
        "error": search_error,
    }
    QUERY_SEARCH_CACHE[cache_key] = (now_ts, dict(result_payload))
    return result_payload


def choose_query_search_root(
    *,
    allowed_paths: list[str],
    active_directories: dict[str, Any],
    git_context: dict[str, Any],
) -> str | None:
    repo_root = git_context.get("repo_root")
    if isinstance(repo_root, str) and repo_root and is_path_within_allowed(repo_root, allowed_paths):
        return repo_root

    primary = active_directories.get("primary")
    if isinstance(primary, str) and primary and is_path_within_allowed(primary, allowed_paths):
        return primary

    for root in allowed_paths:
        if root and Path(root).exists():
            return root
    return None


def search_with_git_grep(
    *,
    repo_root: str,
    search_root: str,
    terms: list[str],
    max_results: int,
    timeout_seconds: float,
) -> tuple[list[dict[str, Any]], str | None]:
    git_args = ["git", "-C", repo_root, "grep", "-n", "--no-color", "-I"]
    for term in terms:
        git_args.extend(["-e", term])
    git_args.extend(["--", "."])

    try:
        result = run_subprocess_text(
            git_args,
            check=False,
            capture_output=True,
            timeout=timeout_seconds,
        )
    except FileNotFoundError:
        return [], "git_not_installed"
    except subprocess.TimeoutExpired:
        return [], "search_timeout"
    except Exception as exc:
        return [], f"search_error:{exc}"

    if result.returncode not in (0, 1):
        return [], (result.stderr or result.stdout or "git_grep_failed").strip()
    if result.returncode == 1:
        return [], None

    matches: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, int, str]] = set()
    for line in (result.stdout or "").splitlines():
        parsed = parse_grep_line(line=line, search_root=search_root, repo_root=repo_root)
        if not parsed:
            continue
        key = (parsed["path"], parsed["line"], parsed["snippet"])
        if key in seen_keys:
            continue
        seen_keys.add(key)
        parsed["term"] = match_term_for_snippet(parsed["snippet"], terms)
        matches.append(parsed)
        if len(matches) >= max_results:
            break
    return matches, None


def search_with_rg(
    *,
    search_root: str,
    terms: list[str],
    max_results: int,
    timeout_seconds: float,
) -> tuple[list[dict[str, Any]], str | None]:
    rg_args: list[str] = [
        "rg",
        "--no-heading",
        "--line-number",
        "--color",
        "never",
        "--max-count",
        str(max_results),
        "--max-columns",
        "240",
        "--max-columns-preview",
        "-F",
    ]
    for glob_pattern in QUERY_SEARCH_EXCLUDED_GLOBS:
        rg_args.extend(["-g", f"!{glob_pattern}"])
    for term in terms:
        rg_args.extend(["-e", term])
    rg_args.extend(["--", search_root])

    try:
        result = run_subprocess_text(
            rg_args,
            check=False,
            capture_output=True,
            timeout=timeout_seconds,
        )
    except FileNotFoundError:
        return [], "rg_not_available"
    except subprocess.TimeoutExpired:
        return [], "search_timeout"
    except Exception as exc:
        return [], f"search_error:{exc}"

    if result.returncode not in (0, 1):
        return [], (result.stderr or result.stdout or "rg_failed").strip()
    if result.returncode == 1:
        return [], None

    matches: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, int, str]] = set()
    for line in (result.stdout or "").splitlines():
        parsed = parse_rg_line(line=line, search_root=search_root)
        if not parsed:
            continue
        key = (parsed["path"], parsed["line"], parsed["snippet"])
        if key in seen_keys:
            continue
        seen_keys.add(key)
        parsed["term"] = match_term_for_snippet(parsed["snippet"], terms)
        matches.append(parsed)
        if len(matches) >= max_results:
            break
    return matches, None


def extract_search_terms(user_query: str, *, max_terms: int) -> list[str]:
    text = (user_query or "").strip()
    if not text:
        return []

    candidates: list[str] = []
    for quoted in re.findall(r"[\"'`]{1}([^\"'`]{2,120})[\"'`]{1}", text):
        token = quoted.strip()
        if token:
            candidates.append(token)

    path_tokens = extract_path_tokens(text)
    candidates.extend(path_tokens[:2])

    word_tokens = re.findall(r"[A-Za-z0-9_./\\-]{2,120}|[가-힣]{2,40}", text)
    candidates.extend(word_tokens)

    deduped: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        token = raw.strip().strip(".,:;!?()[]{}")
        if not token:
            continue
        lowered = token.lower()
        if lowered in SEARCH_STOPWORDS:
            continue
        if len(token) < 2:
            continue
        if lowered in seen:
            continue
        seen.add(lowered)
        deduped.append(token)
        if len(deduped) >= max_terms:
            break
    return deduped


def match_term_for_snippet(snippet: str, terms: list[str]) -> str:
    lowered = (snippet or "").lower()
    for term in terms:
        if term.lower() in lowered:
            return term
    return terms[0] if terms else ""


def parse_grep_line(*, line: str, search_root: str, repo_root: str) -> dict[str, Any] | None:
    if not line:
        return None
    parts = line.split(":", 2)
    if len(parts) != 3:
        return None

    rel_path = parts[0].strip()
    raw_line_no = parts[1].strip()
    snippet = parts[2].strip()
    if not rel_path or not raw_line_no:
        return None

    try:
        line_no = int(raw_line_no)
    except Exception:
        return None

    try:
        abs_path = (Path(repo_root) / rel_path).resolve(strict=False)
        rel_from_search = str(abs_path.relative_to(Path(search_root).resolve(strict=False)))
    except Exception:
        rel_from_search = rel_path

    return {
        "path": rel_from_search,
        "line": line_no,
        "snippet": snippet,
    }


def parse_rg_line(*, line: str, search_root: str) -> dict[str, Any] | None:
    match = RG_LINE_PATTERN.match(line or "")
    if not match:
        return None

    raw_path = match.group(1).strip()
    raw_line = match.group(2).strip()
    snippet = match.group(3).strip()
    if not raw_path or not raw_line:
        return None

    try:
        line_no = int(raw_line)
    except Exception:
        return None

    try:
        abs_path = str(Path(raw_path).resolve(strict=False))
    except Exception:
        abs_path = raw_path

    rel_path = abs_path
    try:
        rel_path = str(Path(abs_path).resolve(strict=False).relative_to(Path(search_root).resolve(strict=False)))
    except Exception:
        pass

    return {
        "path": rel_path,
        "line": line_no,
        "snippet": snippet,
    }
