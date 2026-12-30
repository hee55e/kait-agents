"""Pure-Python filesystem search backend."""

from __future__ import annotations

from bisect import bisect_right
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
import re
import time
from pathlib import Path
from typing import Any

import anyio

from kait_os_main.core.filesystem import (
    FileService,
    build_exclude_matcher,
    build_workspace_index_policy_fingerprint,
    get_workspace_index_service,
)

from ..core.size_fields import apply_size_fields
from .common import (
    DEFAULT_GREP_MAX_LINE_CHARS,
    ProgressHeartbeat,
    attach_grep_context,
    grep_match_entries,
    matches_name_pattern,
    parse_file_types,
    ScanYielder,
    should_exclude,
    truncate_line_preview,
    workspace_index_exclude_patterns,
    workspace_index_query_exclude_patterns,
)

def _path_sort_key(path_value: Path | str) -> tuple[str, str]:
    normalized = str(path_value).replace("\\", "/")
    return normalized.casefold(), normalized


def _build_allowed_extensions(file_types: Any) -> set[str]:
    exts = parse_file_types(file_types)
    if not exts:
        return set()
    return {f".{ext.lower().lstrip('.')}" for ext in exts if ext}


def _is_time_budget_exceeded(started_at: float, *, time_budget_ms: int | None) -> bool:
    if not time_budget_ms or time_budget_ms <= 0:
        return False
    elapsed_ms = int((time.perf_counter() - started_at) * 1000)
    return elapsed_ms >= time_budget_ms


def _mark_scan_truncated(scan_state: dict[str, Any], reason: str) -> None:
    if not scan_state.get("scan_truncated"):
        scan_state["scan_truncated"] = True
        scan_state["scan_stop_reason"] = reason


async def _prepared_index_candidate_files(
    file_service: FileService,
    *,
    search_path: Path,
    policy_root: Path | None,
    recursive: bool,
    pattern: str | None,
    file_types: Any,
    exclude_patterns: list[str],
    max_scan_nodes: int | None,
    time_budget_ms: int | None,
    scan_state: dict[str, Any],
    max_depth: int | None,
) -> list[Path] | None:
    """Use only an already-fresh shared index; never build in fallback work."""

    query_exclude_patterns = workspace_index_query_exclude_patterns(exclude_patterns)
    query_exclude_matcher = build_exclude_matcher(query_exclude_patterns, policy_root)
    build_exclude_patterns = workspace_index_exclude_patterns(exclude_patterns)
    structural_exclude_matcher = build_exclude_matcher(build_exclude_patterns, policy_root)
    policy_fingerprint = build_workspace_index_policy_fingerprint(
        exclude_patterns=build_exclude_patterns,
        root_quarantine_patterns=getattr(build_exclude_patterns, "root_quarantine_patterns", ()),
        policy_root=policy_root,
    )
    allowed_exts = _build_allowed_extensions(file_types)
    traversal_limit = max(1, int(max_scan_nodes) + 1) if max_scan_nodes else None
    result = await get_workspace_index_service().query(
        file_service=file_service,
        root=search_path,
        policy_fingerprint=policy_fingerprint,
        exclude_predicate=structural_exclude_matcher.matches,
        recursive=recursive,
        max_depth=max_depth,
        include_hidden=True,
        include_files=True,
        include_directories=True,
        validate_file_metadata=False,
        sort_key=lambda entry: (int(entry.depth), str(entry.relative_path)),
        short_circuit_limit=True,
        limit=traversal_limit,
        query_budget_ms=max(1, int(time_budget_ms or 1500)),
        trigger_build=False,
    )
    if not result.usable or result.fallback_reason is not None:
        return None

    candidates: list[Path] = []
    pruned_directories: list[str] = []
    scanned_nodes = 0
    for entry in result.entries:
        relative_path = str(entry.relative_path).replace("\\", "/")
        if any(
            relative_path == prefix or relative_path.startswith(f"{prefix}/")
            for prefix in pruned_directories
        ):
            continue
        scanned_nodes += 1
        if max_scan_nodes and scanned_nodes > int(max_scan_nodes):
            _mark_scan_truncated(scan_state, f"max_scan_nodes_exceeded({max_scan_nodes})")
            break
        if entry.is_dir:
            if query_exclude_matcher.matches_relative(
                relative_path,
                name=str(entry.name),
            ):
                pruned_directories.append(relative_path)
            continue
        if not entry.is_file:
            continue
        if allowed_exts and entry.extension not in allowed_exts:
            continue
        relative_candidate = Path(relative_path)
        if not matches_name_pattern(relative_candidate, search_root=Path("."), pattern=pattern):
            continue
        if query_exclude_matcher.matches_relative(
            relative_path,
            name=str(entry.name),
        ):
            continue
        candidates.append(Path(entry.path))

    scan_state["candidate_source"] = "workspace_index"
    scan_state["scanned_nodes"] = scanned_nodes
    if result.truncated and not scan_state.get("scan_truncated"):
        _mark_scan_truncated(scan_state, f"max_scan_nodes_exceeded({max_scan_nodes})")
    return candidates


async def _iter_candidate_files(
    file_service: FileService,
    *,
    search_path: Path,
    policy_root: Path | None,
    recursive: bool,
    pattern: str | None,
    file_types: Any,
    exclude_patterns: list[str],
    max_scan_nodes: int | None,
    time_budget_ms: int | None,
    scan_state: dict[str, Any],
    max_depth: int | None = None,
    files_seen: int = 0,
    heartbeat: ProgressHeartbeat | None = None,
):
    allowed_exts = _build_allowed_extensions(file_types)
    yielder = ScanYielder()
    started_at = float(scan_state.setdefault("started_at", time.perf_counter()))
    scan_state.setdefault("candidate_source", "live_filesystem")
    if await file_service.is_file(search_path):
        if allowed_exts and search_path.suffix.lower() not in allowed_exts:
            return
        if not matches_name_pattern(search_path, search_root=search_path.parent, pattern=pattern):
            return
        yield search_path
        return

    indexed_candidates = await _prepared_index_candidate_files(
        file_service,
        search_path=search_path,
        policy_root=policy_root,
        recursive=recursive,
        pattern=pattern,
        file_types=file_types,
        exclude_patterns=exclude_patterns,
        max_scan_nodes=max_scan_nodes,
        time_budget_ms=time_budget_ms,
        scan_state=scan_state,
        max_depth=max_depth,
    )
    if indexed_candidates is not None:
        for candidate in indexed_candidates:
            yield candidate
        return

    dirs_to_visit = deque([(search_path, 1)])
    while dirs_to_visit:
        if _is_time_budget_exceeded(started_at, time_budget_ms=time_budget_ms):
            _mark_scan_truncated(scan_state, f"time_budget_ms_exceeded({time_budget_ms})")
            break

        current_dir, current_depth = dirs_to_visit.popleft()
        try:
            entries = sorted(await file_service.iterdir(current_dir), key=_path_sort_key)
        except Exception:
            continue

        for candidate in entries:
            if _is_time_budget_exceeded(started_at, time_budget_ms=time_budget_ms):
                _mark_scan_truncated(scan_state, f"time_budget_ms_exceeded({time_budget_ms})")
                break

            scan_state["scanned_nodes"] = int(scan_state.get("scanned_nodes", 0)) + 1
            if max_scan_nodes and scan_state["scanned_nodes"] > max_scan_nodes:
                _mark_scan_truncated(scan_state, f"max_scan_nodes_exceeded({max_scan_nodes})")
                break
            if heartbeat is not None:
                heartbeat.maybe_emit(
                    scanned_nodes=int(scan_state.get("scanned_nodes", 0)),
                    files_searched=files_seen,
                )

            await yielder.maybe_yield()

            if should_exclude(candidate, exclude_patterns, policy_root=policy_root):
                continue

            try:
                is_dir = await file_service.is_dir(candidate)
            except Exception:
                continue

            if is_dir:
                if recursive and (max_depth is None or current_depth < max_depth):
                    dirs_to_visit.append((candidate, current_depth + 1))
                continue

            if allowed_exts and candidate.suffix.lower() not in allowed_exts:
                continue
            if not matches_name_pattern(candidate, search_root=search_path, pattern=pattern):
                continue
            yield candidate

        if scan_state.get("scan_truncated"):
            break


def _find_content_matches_sync(content: str, content_pattern: str, case_sensitive: bool) -> int:
    haystack = content if case_sensitive else content.lower()
    needle = content_pattern if case_sensitive else content_pattern.lower()
    return haystack.count(needle)

async def search_files_python(
    *,
    file_service: FileService,
    search_path: Path,
    policy_root: Path | None = None,
    pattern: str | None,
    content_pattern: str | None,
    case_sensitive: bool,
    max_results: int,
    max_file_size: int,
    exclude_patterns: list[str],
    include_all: bool,
    max_scan_nodes: int | None = None,
    time_budget_ms: int | None = None,
    heartbeat_interval_ms: int = 2500,
    max_depth: int | None = None,
) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    files_scanned = 0
    skipped_large_files = 0
    scan_state: dict[str, Any] = {
        "scanned_nodes": 0,
        "scan_truncated": False,
        "scan_stop_reason": None,
    }
    heartbeat = ProgressHeartbeat(interval_ms=heartbeat_interval_ms)

    total_found = 0
    async for file_path in _iter_candidate_files(
        file_service,
        search_path=search_path,
        policy_root=policy_root,
        recursive=True,
        pattern=pattern,
        file_types=None,
        exclude_patterns=exclude_patterns,
        max_scan_nodes=max_scan_nodes,
        time_budget_ms=time_budget_ms,
        scan_state=scan_state,
        files_seen=files_scanned,
        heartbeat=heartbeat,
        max_depth=max_depth,
    ):
        try:
            stat = await file_service.stat(file_path)
            files_scanned += 1
            heartbeat.maybe_emit(scanned_nodes=int(scan_state.get("scanned_nodes", 0)), files_searched=files_scanned)
        except Exception:
            continue

        if not content_pattern:
            total_found += 1
            if len(results) < max_results:
                results.append(
                    apply_size_fields(
                        {
                            "path": str(file_path),
                            "name": file_path.name,
                        },
                        on_disk_bytes=int(stat["size"]),
                        normalized_utf8_bytes=int(stat["size"]),
                    )
                )
            continue

        if stat["size"] > max_file_size:
            skipped_large_files += 1
            continue

        try:
            content = await file_service.read_text(file_path, encoding="utf-8", errors="ignore")
        except (OSError, UnicodeDecodeError, PermissionError):
            continue

        match_count = await anyio.to_thread.run_sync(
            _find_content_matches_sync,
            content,
            content_pattern,
            case_sensitive,
        )
        if match_count > 0:
            total_found += 1
            if len(results) < max_results:
                results.append(
                    apply_size_fields(
                        {
                            "path": str(file_path),
                            "name": file_path.name,
                            "matches": match_count,
                        },
                        on_disk_bytes=int(stat["size"]),
                        normalized_utf8_bytes=int(stat["size"]),
                    )
                )

    truncated = total_found > len(results) or bool(scan_state.get("scan_truncated"))
    progress_heartbeats = heartbeat.finalize(
        scanned_nodes=int(scan_state.get("scanned_nodes", 0)),
        files_searched=files_scanned,
    )
    payload = {
        "search_path": str(search_path),
        "pattern": pattern,
        "content_pattern": content_pattern,
        "results": results,
        "total_found": total_found,
        "files_scanned": files_scanned,
        "scanned_nodes": int(scan_state.get("scanned_nodes", 0)),
        "candidate_source": str(scan_state.get("candidate_source") or "live_filesystem"),
        "skipped_large_files": skipped_large_files,
        "truncated": truncated,
        "excluded_patterns": exclude_patterns if exclude_patterns and not include_all else None,
        "progress_heartbeats": progress_heartbeats,
        "heartbeat_interval_ms": heartbeat.interval_ms,
        "elapsed_ms": heartbeat.elapsed_ms(),
    }
    if scan_state.get("scan_truncated"):
        payload["scan_stop_reason"] = scan_state.get("scan_stop_reason")
    return payload


@dataclass(frozen=True, slots=True)
class _GrepMatcher:
    regex: re.Pattern[str]
    multiline: bool
    only_matching: bool
    before_context: int
    after_context: int
    max_line_chars: int


def _compile_grep_matcher(
    *,
    pattern: str,
    fixed_string: bool,
    case_sensitive: bool,
    multiline: bool,
    only_matching: bool,
    before_context: int,
    after_context: int,
    max_line_chars: int,
) -> _GrepMatcher:
    flags = 0 if case_sensitive else re.IGNORECASE
    if multiline:
        # rg -U --multiline-dotall: anchors stay line-scoped and '.' crosses newlines.
        flags |= re.MULTILINE | re.DOTALL
    source = re.escape(pattern) if fixed_string else pattern
    return _GrepMatcher(
        regex=re.compile(source, flags),
        multiline=multiline,
        only_matching=only_matching,
        before_context=max(0, int(before_context)),
        after_context=max(0, int(after_context)),
        max_line_chars=max_line_chars,
    )


def _iter_match_groups(
    content: str,
    lines: list[str],
    matcher: _GrepMatcher,
) -> Iterator[tuple[int, int, list[tuple[int, str]]]]:
    """Yield ``(start_line, end_line, occurrences)`` in file order, 1-based.

    Line mode matches each line on its own. Multiline mode matches the whole
    text and merges matches that share a line into one group, which is how rg
    reports multiline matches. ``occurrences`` is only filled for only_matching.
    """
    regex = matcher.regex
    if not matcher.multiline:
        for line_num, line in enumerate(lines, 1):
            if matcher.only_matching:
                found = [(line_num, match.group(0)) for match in regex.finditer(line)]
                if found:
                    yield line_num, line_num, found
            elif regex.search(line):
                yield line_num, line_num, []
        return

    line_starts: list[int] = []
    offset = 0
    for raw_line in content.splitlines(True):
        line_starts.append(offset)
        offset += len(raw_line)
    group: tuple[int, int, list[tuple[int, str]]] | None = None
    for match in regex.finditer(content):
        start_line = max(1, bisect_right(line_starts, match.start()))
        end_line = max(start_line, bisect_right(line_starts, max(match.start(), match.end() - 1)))
        if group is not None and start_line <= group[1]:
            group[2].append((start_line, match.group(0)))
            group = (group[0], max(group[1], end_line), group[2])
            continue
        if group is not None:
            yield group
        group = (start_line, end_line, [(start_line, match.group(0))])
    if group is not None:
        yield group


def _scan_file_matches_sync(
    content: str,
    matcher: _GrepMatcher,
    file_path_str: str,
    skip_matches: int,
    collect_limit: int,
) -> tuple[list[dict[str, Any]], int]:
    """Collect result rows after skipping ``skip_matches``; also return rows seen."""
    lines = content.splitlines()
    wants_context = matcher.before_context > 0 or matcher.after_context > 0
    matches: list[dict[str, Any]] = []
    seen = 0
    for start_line, end_line, occurrences in _iter_match_groups(content, lines, matcher):
        for entry in grep_match_entries(
            file=file_path_str,
            start_line=start_line,
            end_line=end_line,
            text="\n".join(lines[start_line - 1 : end_line]),
            occurrences=occurrences,
            only_matching=matcher.only_matching,
            max_line_chars=matcher.max_line_chars,
        ):
            seen += 1
            if seen <= skip_matches:
                continue
            if len(matches) >= collect_limit:
                return matches, seen
            if wants_context:
                attach_grep_context(
                    entry,
                    lines,
                    before_context=matcher.before_context,
                    after_context=matcher.after_context,
                    max_line_chars=matcher.max_line_chars,
                )
            matches.append(entry)
    return matches, seen


def _count_file_matches_sync(content: str, matcher: _GrepMatcher) -> int:
    return sum(1 for _group in _iter_match_groups(content, content.splitlines(), matcher))


async def grep_python(
    *,
    file_service: FileService,
    search_path: Path,
    policy_root: Path | None = None,
    pattern: str,
    case_sensitive: bool,
    recursive: bool,
    file_types: Any,
    max_results: int,
    max_file_size: int,
    exclude_patterns: list[str],
    include_all: bool,
    before_context: int = 0,
    after_context: int = 0,
    multiline: bool = False,
    only_matching: bool = False,
    max_scan_nodes: int | None = None,
    time_budget_ms: int | None = None,
    heartbeat_interval_ms: int = 2500,
    output_mode: str = "matches",
    max_line_chars: int = DEFAULT_GREP_MAX_LINE_CHARS,
    fixed_string: bool = False,
    max_depth: int | None = None,
    name_pattern: str | None = None,
    result_offset: int = 0,
    result_limit: int | None = None,
) -> dict[str, Any]:
    matcher = _compile_grep_matcher(
        pattern=pattern,
        fixed_string=fixed_string,
        case_sensitive=case_sensitive,
        multiline=multiline,
        only_matching=only_matching,
        before_context=before_context,
        after_context=after_context,
        max_line_chars=max_line_chars,
    )

    matches: list[dict[str, Any]] = []
    matched_files: list[str] = []
    total_matches = 0
    files_searched = 0
    scan_state: dict[str, Any] = {
        "scanned_nodes": 0,
        "scan_truncated": False,
        "scan_stop_reason": None,
    }
    heartbeat = ProgressHeartbeat(interval_ms=heartbeat_interval_ms)

    windowed_matches = output_mode == "matches" and result_limit is not None
    collect_limit = max(1, int(result_limit or max_results))
    result_offset = max(0, int(result_offset or 0))

    async for file_path in _iter_candidate_files(
        file_service,
        search_path=search_path,
        policy_root=policy_root,
        recursive=recursive,
        pattern=name_pattern,
        file_types=file_types,
        exclude_patterns=exclude_patterns,
        max_scan_nodes=max_scan_nodes,
        time_budget_ms=time_budget_ms,
        scan_state=scan_state,
        max_depth=max_depth,
        files_seen=files_searched,
        heartbeat=heartbeat,
    ):
        if output_mode == "matches" and len(matches) >= collect_limit:
            break
        try:
            if (await file_service.stat(file_path))["size"] > max_file_size:
                continue
            content = await file_service.read_text(file_path, encoding="utf-8", errors="ignore")
            files_searched += 1
            heartbeat.maybe_emit(scanned_nodes=int(scan_state.get("scanned_nodes", 0)), files_searched=files_searched)
        except (OSError, PermissionError):
            continue

        if output_mode == "matches":
            if windowed_matches:
                skip_in_file = max(0, result_offset - total_matches)
                remaining_collect = max(0, collect_limit - len(matches))
            else:
                skip_in_file = 0
                remaining_collect = max(0, max_results - len(matches))
            typed_file_matches, seen_in_file = await anyio.to_thread.run_sync(
                _scan_file_matches_sync,
                content,
                matcher,
                str(file_path),
                skip_in_file,
                remaining_collect,
            )
            total_matches += seen_in_file if windowed_matches else len(typed_file_matches)
            if typed_file_matches:
                matched_files.append(str(file_path))
            matches.extend(typed_file_matches)
            continue

        file_match_count = await anyio.to_thread.run_sync(_count_file_matches_sync, content, matcher)
        total_matches += file_match_count
        if file_match_count > 0:
            matched_files.append(str(file_path))

    result: dict[str, Any] = {
        "pattern": pattern,
        "path": str(search_path),
        "output_mode": output_mode,
        "files_searched": files_searched,
        "scanned_nodes": int(scan_state.get("scanned_nodes", 0)),
        "candidate_source": str(scan_state.get("candidate_source") or "live_filesystem"),
        "total_matches_seen": total_matches,
        "total_files_seen": files_searched,
        "truncated": (len(matches) >= collect_limit if output_mode == "matches" else False)
        or bool(scan_state.get("scan_truncated")),
        "progress_heartbeats": heartbeat.finalize(
            scanned_nodes=int(scan_state.get("scanned_nodes", 0)),
            files_searched=files_searched,
        ),
        "heartbeat_interval_ms": heartbeat.interval_ms,
        "elapsed_ms": heartbeat.elapsed_ms(),
    }
    if windowed_matches:
        result["_result_windowed"] = True
        result["_result_has_more"] = len(matches) >= collect_limit

    if output_mode != "matches":
        result["total_matched_files"] = len(set(matched_files))

    if output_mode == "matches":
        result["matches"] = matches
        result["match_count"] = len(matches)
    elif output_mode == "files":
        result["files"] = matched_files
        result["file_count"] = len(matched_files)
    else:
        result["match_count"] = total_matches
        result["file_count"] = len(matched_files)
    if scan_state.get("scan_truncated"):
        result["scan_stop_reason"] = scan_state.get("scan_stop_reason")

    if exclude_patterns and not include_all:
        result["excluded_patterns"] = exclude_patterns
        result["hint"] = "Use include_all=true to search all files including venv, node_modules, etc."

    return result


__all__ = [
    "grep_python",
    "search_files_python",
]
