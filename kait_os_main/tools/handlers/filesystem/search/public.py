"""Filesystem search public handlers."""

from __future__ import annotations

import bisect
import fnmatch
import logging
import re
from collections import deque
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, cast

from kait_os_main.core.filesystem import FileService

from ..contracts import attach_contract_meta_with_guard, filesystem_public_handler
from ..core.access import attach_mount_origin
from ..core.errors import FS_INTERNAL_ERROR, FS_INVALID_REGEX, FS_VALIDATION_FAILED
from ..core.limits import build_limit_guard
from ..core.params import coerce_bool
from ..validation_errors import validation_error_payload
from .common import (
    GREP_MAX_CONTEXT_LINES,
    apply_file_type_exclude_overrides,
    expand_glob_braces,
    is_rg_available,
    has_custom_exclude_patterns,
    normalize_exclude_patterns,
    remove_default_grep_log_exclude,
    normalize_search_preset,
    preset_default_max_file_size,
    preset_heartbeat_interval_ms,
    preset_limit_defaults,
    ScanYielder,
    should_exclude,
    to_int,
    trim_collection_with_guard,
)
from .python_backend import grep_python, search_files_python
from .rg_backend import RgRegexParseError, extend_rg_diagnostic_warnings, grep_rg, rg_list_files, search_files_rg
from .runtime import (
    append_cursor_warnings,
    coerce_cursor,
    paginate_items,
    resolve_search_policy_root,
    resolve_search_scope,
    run_with_rg_fallback,
    summarize_error,
)

logger = logging.getLogger(__name__)

_GLOB_META_CHARS = ("*", "?", "[", "]", "{", "}")
_WINDOWS_ABSOLUTE_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
_MAX_PUBLIC_SEARCH_RESULTS = 1000
_DEFAULT_PUBLIC_SEARCH_RESULTS = 100
_GLOB_SORT_MODES = {"path", "modified"}
_GREP_OUTPUT_MODES = {"matches", "files", "count"}

_NON_RESUMABLE_GLOB_TRUNCATION_REASONS = frozenset(
    {
        "internal_scan_cap",
        "time_budget_exceeded",
        "max_nodes_exceeded",
        "max_total_bytes_exceeded",
    }
)


def _has_glob_meta(segment: str) -> bool:
    return any(ch in segment for ch in _GLOB_META_CHARS)


def _is_windows_absolute_path(raw: str) -> bool:
    if not raw:
        return False
    if raw.startswith("\\\\"):
        return True
    return bool(_WINDOWS_ABSOLUTE_PATH_RE.match(raw))


def _split_absolute_glob_pattern(pattern: str) -> tuple[str, str] | None:
    """Split absolute glob into (base_path, relative_pattern).

    Examples:
    - /tmp/work/*.txt -> (/tmp/work, *.txt)
    - D:\\work\\**\\*.py -> (D:\\work, **/*.py)
    - /tmp/file.txt -> (/tmp, file.txt)
    """
    raw = str(pattern or "").strip()
    if not raw:
        return None

    if _is_windows_absolute_path(raw):
        pure_path: PureWindowsPath | PurePosixPath = PureWindowsPath(raw)
        if not pure_path.is_absolute():
            return None
        path_cls: type[PureWindowsPath] | type[PurePosixPath] = PureWindowsPath
    else:
        pure_path = PurePosixPath(raw)
        if not pure_path.is_absolute():
            return None
        path_cls = PurePosixPath

    parts = list(pure_path.parts)
    if not parts:
        return None

    wildcard_idx = next((idx for idx, part in enumerate(parts) if _has_glob_meta(part)), None)

    if wildcard_idx is None:
        if len(parts) == 1:
            base_parts = parts
            rel_parts = ["*"]
        else:
            base_parts = parts[:-1]
            rel_parts = [parts[-1]]
    else:
        base_parts = parts[:wildcard_idx]
        rel_parts = parts[wildcard_idx:]
        if not base_parts:
            base_parts = [parts[0]]

    base_path = str(path_cls(*base_parts))
    rel_pattern = str(path_cls(*rel_parts)).replace("\\", "/")
    if not rel_pattern:
        rel_pattern = "*"
    return base_path, rel_pattern


def _split_relative_glob_pattern(pattern: str) -> tuple[list[str], str] | None:
    """Extract the static path prefix from a relative glob pattern.

    Example:
    - src/components/chat/**/*.tsx -> (["src", "components", "chat"], **/*.tsx)
    - src/components/chat/ChatPanel.tsx -> (["src", "components", "chat"], ChatPanel.tsx)
    """
    raw = str(pattern or "").strip()
    if not raw or raw.startswith("/") or raw.startswith("\\") or _is_windows_absolute_path(raw):
        return None

    parts = [part for part in PurePosixPath(raw.replace("\\", "/")).parts if part not in {"", "."}]
    if not parts:
        return None

    wildcard_idx = next((idx for idx, part in enumerate(parts) if _has_glob_meta(part)), None)
    if wildcard_idx is None:
        if len(parts) <= 1:
            return None
        static_parts = parts[:-1]
        rel_parts = [parts[-1]]
    else:
        if wildcard_idx == 0:
            return None
        static_parts = parts[:wildcard_idx]
        rel_parts = parts[wildcard_idx:]

    rel_pattern = "/".join(rel_parts) or "*"
    return static_parts, rel_pattern


async def _narrow_glob_scope(
    file_service: FileService,
    *,
    base_dir: Path,
    pattern: str,
) -> tuple[Path, str]:
    split_result = _split_relative_glob_pattern(pattern)
    if not split_result:
        return base_dir, pattern

    static_parts, narrowed_pattern = split_result
    candidate_base = base_dir.joinpath(*static_parts)
    try:
        if await file_service.is_dir(candidate_base):
            return candidate_base, narrowed_pattern
    except Exception:
        return base_dir, pattern
    return base_dir, pattern


def _matches_glob_candidate(path: Path, *, base_dir: Path, pattern: str) -> bool:
    candidates = _collect_glob_match_patterns([pattern])

    try:
        relative = path.relative_to(base_dir).as_posix()
    except Exception:
        relative = path.as_posix()
    is_direct_child = _is_direct_glob_child(path, base_dir=base_dir)

    seen: set[str] = set()
    for candidate_pattern in candidates:
        if candidate_pattern in seen:
            continue
        seen.add(candidate_pattern)
        if "/" not in candidate_pattern:
            if is_direct_child and fnmatch.fnmatch(path.name, candidate_pattern):
                return True
            continue
        if fnmatch.fnmatch(relative, candidate_pattern):
            return True
    return False


def _collect_glob_match_patterns(patterns: list[str]) -> list[str]:
    candidates: list[str] = []
    for raw_pattern in patterns:
        normalized = str(raw_pattern or "").replace("\\", "/")
        if not normalized:
            continue
        candidates.append(normalized)
        while normalized.startswith("**/"):
            normalized = normalized[3:]
            if normalized:
                candidates.append(normalized)
    return candidates or ["*"]


def _matches_any_glob_candidate(path: Path, *, base_dir: Path, patterns: list[str]) -> bool:
    try:
        relative = path.relative_to(base_dir).as_posix()
    except Exception:
        relative = path.as_posix()
    is_direct_child = _is_direct_glob_child(path, base_dir=base_dir)

    seen: set[str] = set()
    for candidate_pattern in _collect_glob_match_patterns(patterns):
        if candidate_pattern in seen:
            continue
        seen.add(candidate_pattern)
        if "/" not in candidate_pattern:
            if is_direct_child and fnmatch.fnmatch(path.name, candidate_pattern):
                return True
            continue
        if fnmatch.fnmatch(relative, candidate_pattern):
            return True
    return False


def _is_direct_glob_child(path: Path, *, base_dir: Path) -> bool:
    try:
        relative = path.relative_to(base_dir)
    except Exception:
        return False
    return len(relative.parts) == 1


def _normalized_path_sort_key(path_text: str) -> tuple[str, str]:
    normalized = str(path_text).replace("\\", "/")
    return normalized.casefold(), normalized


def _grep_match_sort_key(row: dict[str, Any]) -> tuple[str, str, int, str]:
    path_key_folded, path_key_exact = _normalized_path_sort_key(str(row.get("file") or row.get("path") or ""))
    return (
        path_key_folded,
        path_key_exact,
        to_int(row.get("line_number"), 0, minimum=0),
        str(row.get("content") or ""),
    )


def _resolve_context_side(raw_value: Any, *, default: int) -> int:
    """before_context/after_context override the symmetric context_lines per side."""
    if raw_value is None:
        return default
    return to_int(raw_value, default, minimum=0, maximum=GREP_MAX_CONTEXT_LINES)


def _normalize_choice(raw_value: Any, *, default: str, allowed: set[str]) -> str:
    normalized = str(raw_value or default).strip().lower()
    if normalized in allowed:
        return normalized
    return ""


def _invalid_regex_payload(pattern: Any, error_text: str) -> dict[str, Any]:
    hint = "Escape regex metacharacters like '(' or provide a valid regex."
    return {
        "error": f"Invalid regex pattern: {error_text}",
        "error_code": FS_INVALID_REGEX,
        "hint": hint,
        "detail": {
            "field": "pattern",
            "provided": pattern,
            "reason": "invalid_regex",
            "message": f"Invalid regex pattern: {error_text}",
            "hint": hint,
        },
    }


def _estimate_path_bytes(path_text: str) -> int:
    return len(path_text.encode("utf-8", errors="ignore"))


def _insert_sorted_limited(values: list[str], value: str, *, limit: int) -> bool:
    if len(values) >= limit and value >= values[-1]:
        return True
    bisect.insort(values, value)
    if len(values) > limit:
        values.pop()
        return True
    return False


def _glob_detail_sort_key(*, path_text: str, modified: float, sort_by: str) -> tuple[Any, ...]:
    path_key_folded, path_key_exact = _normalized_path_sort_key(path_text)
    if sort_by == "modified":
        return (-modified, path_key_folded, path_key_exact)
    return (path_key_folded, path_key_exact)


def _classify_glob_truncation(*, guard, page_size: int, next_cursor: int | None) -> tuple[str | None, bool, int | None]:
    internal_cap_hit = False
    for warning in list(getattr(guard, "warnings", []) or []):
        if warning.startswith("max_results exceeded") and int(getattr(guard, "max_results", 0) or 0) > page_size:
            internal_cap_hit = True
            break

    if internal_cap_hit:
        return "internal_scan_cap", True, int(getattr(guard, "max_results", 0) or 0)

    for warning in list(getattr(guard, "warnings", []) or []):
        if warning.startswith("time_budget_ms exceeded"):
            return "time_budget_exceeded", False, None
        if warning.startswith("max_nodes exceeded"):
            return "max_nodes_exceeded", False, None
        if warning.startswith("max_total_bytes exceeded"):
            return "max_total_bytes_exceeded", False, None

    if next_cursor is not None:
        return "page_size_limit", False, None
    return None, False, None


def _normalize_glob_guard_warnings(*, guard, page_size: int) -> list[str]:
    normalized: list[str] = []
    for warning in list(getattr(guard, "warnings", []) or []):
        if warning.startswith("max_results exceeded") and int(getattr(guard, "max_results", 0) or 0) > page_size:
            normalized.append(
                f"internal_scan_cap reached ({int(getattr(guard, 'max_results', 0) or 0)} matches inspected). "
                "Narrow path to count beyond the internal scan cap."
            )
            continue
        normalized.append(warning)
    return normalized



def _mark_non_resumable_glob_scan_stop(payload: dict[str, Any], *, truncation_reason: str | None) -> None:
    """Do not present result pagination as filesystem-scan continuation.

    A cursor can only page a completed, repeatable result window. Guard stops end
    traversal before the search scope is exhausted, so replaying the numeric
    cursor does not preserve the unvisited filesystem position.
    """

    if truncation_reason not in _NON_RESUMABLE_GLOB_TRUNCATION_REASONS:
        return

    pagination = payload.get("pagination")
    if isinstance(pagination, dict):
        normalized_pagination = dict(pagination)
        normalized_pagination["next_cursor"] = None
        normalized_pagination["has_more"] = False
        normalized_pagination["continuation_available"] = False
        normalized_pagination["continuation_reason"] = "scan_stop_not_resumable"
        payload["pagination"] = normalized_pagination

    payload["result_exhaustive"] = False
    payload["absence_proven"] = False
    payload["partial_reason"] = f"{truncation_reason}_before_exhaustive_scan"
    payload["next_action"] = (
        "narrow_search_scope_or_retry_with_larger_time_budget"
        if truncation_reason == "time_budget_exceeded"
        else "partition_search_scope_by_child_directory"
    )


def _insert_sorted_detail_limited(
    values: list[tuple[tuple[Any, ...], dict[str, Any]]],
    row: dict[str, Any],
    *,
    limit: int,
    sort_by: str,
) -> bool:
    key = _glob_detail_sort_key(
        path_text=str(row.get("path") or ""),
        modified=float(row.get("modified") or 0.0),
        sort_by=sort_by,
    )
    if len(values) >= limit and key >= values[-1][0]:
        return True
    bisect.insort(values, (key, row))
    if len(values) > limit:
        values.pop()
        return True
    return False


def _guard_params_for_search(params: dict[str, Any], *, preset: str) -> dict[str, Any]:
    """Keep resolved preset visible in limits metadata while avoiding duplicate scaling."""
    guard_params = dict(params)
    if guard_params.get("profile") is None:
        guard_params["profile"] = preset
    return guard_params


def _resolve_search_io_limits(params: dict[str, Any], *, preset: str) -> tuple[int, int]:
    default_max_file_size = preset_default_max_file_size(preset, 5 * 1024 * 1024)
    max_file_size = to_int(params.get("max_file_size_bytes", default_max_file_size), default_max_file_size, minimum=1)
    heartbeat_interval_ms = to_int(
        params.get("heartbeat_interval_ms", preset_heartbeat_interval_ms(preset)),
        preset_heartbeat_interval_ms(preset),
        minimum=2000,
        maximum=3000,
    )
    return max_file_size, heartbeat_interval_ms


def _validate_public_max_results(params: dict[str, Any], *, action: str) -> dict[str, Any] | None:
    raw = params.get("max_results")
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        return validation_error_payload(
            message=f"{action} max_results must be an integer between 1 and {_MAX_PUBLIC_SEARCH_RESULTS}.",
            detail={
                "field": "max_results",
                "action": action,
                "provided": raw,
                "minimum": 1,
                "maximum": _MAX_PUBLIC_SEARCH_RESULTS,
            },
            hint=f"Use max_results=1..{_MAX_PUBLIC_SEARCH_RESULTS}.",
        )
    if raw < 1 or raw > _MAX_PUBLIC_SEARCH_RESULTS:
        return validation_error_payload(
            message=f"{action} max_results must be between 1 and {_MAX_PUBLIC_SEARCH_RESULTS}.",
            detail={
                "field": "max_results",
                "action": action,
                "provided": raw,
                "minimum": 1,
                "maximum": _MAX_PUBLIC_SEARCH_RESULTS,
            },
            hint=f"Use max_results=1..{_MAX_PUBLIC_SEARCH_RESULTS}.",
        )
    return None


def _resolve_paged_scan_limits(
    *,
    cursor_raw: Any,
    max_results_raw: Any,
    guard_max_results: int,
    default_max_results: int,
) -> tuple[int, str | None, int, int, int]:
    cursor, cursor_error = coerce_cursor(cursor_raw)
    requested_max_results = to_int(
        max_results_raw,
        default_max_results,
        minimum=1,
    )
    page_size = min(requested_max_results, guard_max_results)
    scan_limit = min(max(1, cursor + page_size), guard_max_results)
    return cursor, cursor_error, requested_max_results, page_size, scan_limit


def _paged_limits_payload(
    guard,
    *,
    requested_max_results: int,
    page_size: int,
    scan_limit: int,
    include_time_budget: bool = True,
) -> dict[str, Any]:
    limits = dict(guard.limits_payload())
    if not include_time_budget:
        limits.pop("time_budget_ms", None)
    limits["max_results"] = page_size
    limits["requested_max_results"] = requested_max_results
    limits["page_size"] = page_size
    limits["scan_limit"] = scan_limit
    limits["internal_max_results"] = int(getattr(guard, "max_results", scan_limit) or scan_limit)
    return limits


async def _collect_glob_matches_streaming(
    file_service: FileService,
    *,
    base_dir: Path,
    patterns: list[str],
    recursive: bool,
    include_details: bool,
    sort_by: str,
    limit: int,
    exclude_patterns: list[str],
    guard,
    policy_root: Path | None = None,
    max_depth: int | None = None,
) -> tuple[list[str], list[dict[str, Any]] | None, bool, int]:
    dirs_to_visit = deque([(base_dir, 1)])
    stat_error_count = 0
    total_matches = 0
    overflow = False
    yielder = ScanYielder()

    if include_details:
        detail_rows: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    else:
        detail_rows = []
    match_paths: list[str] = []

    while dirs_to_visit and guard.can_continue() and not guard.truncated:
        current_dir, current_depth = dirs_to_visit.popleft()
        try:
            entries = await file_service.iterdir(current_dir)
        except Exception:
            continue

        for candidate in entries:
            if guard.truncated or not guard.can_continue():
                break

            await yielder.maybe_yield()

            if should_exclude(candidate, exclude_patterns, policy_root=policy_root):
                continue
            if not guard.try_consume(add_nodes=1):
                break

            try:
                is_dir = await file_service.is_dir(candidate)
            except Exception:
                continue

            if is_dir:
                if recursive and (max_depth is None or current_depth < max_depth):
                    dirs_to_visit.append((candidate, current_depth + 1))
                continue

            if not _matches_any_glob_candidate(candidate, base_dir=base_dir, patterns=patterns):
                continue

            path_text = str(candidate)
            total_matches += 1

            if include_details:
                try:
                    stat = await file_service.stat(candidate)
                    size = int(stat["size"])
                    mtime = float(stat["mtime"])
                except Exception:
                    stat_error_count += 1
                    size = 0
                    mtime = 0.0

                if not guard.try_consume(add_results=1, add_bytes=max(1, _estimate_path_bytes(path_text) + 32)):
                    break

                overflow = _insert_sorted_detail_limited(
                    detail_rows,
                    {
                        "path": path_text,
                        "size": size,
                        "size_bytes_on_disk": size,
                        "size_bytes_normalized_utf8": size,
                        "modified": mtime,
                    },
                    limit=limit,
                    sort_by=sort_by,
                ) or overflow
            else:
                if not guard.try_consume(add_results=1, add_bytes=max(1, _estimate_path_bytes(path_text))):
                    break
                if _insert_sorted_limited(match_paths, path_text, limit=limit):
                    overflow = True

    truncated = bool(guard.truncated) or overflow or total_matches > limit

    if include_details:
        details = [row for _, row in detail_rows]
        matches = [str(row.get("path") or "") for row in details]
    else:
        matches = list(match_paths)
        details = None

    if stat_error_count > 0:
        guard.mark_truncated(
            "Some files could not be stat'ed during glob detail collection; partial metadata returned.",
        )
        truncated = True

    return matches, details, truncated, total_matches


def _build_glob_result_payload(
    *,
    matches: list[str],
    details: list[dict[str, Any]] | None,
    cursor: int,
    page_size: int,
    scan_limit: int,
    pattern: str,
    sort_by: str,
    base_path: str,
    total_matches: int,
    truncated: bool,
    scan_scope: Path,
) -> dict[str, Any]:
    paged_matches, next_cursor = paginate_items(
        matches,
        cursor=cursor,
        page_size=page_size,
        truncated=truncated,
    )
    paged_details = details[cursor : cursor + page_size] if isinstance(details, list) else None
    has_more = next_cursor is not None
    effective_truncated = bool(truncated) or has_more
    payload: dict[str, Any] = {
        "matches": paged_matches,
        "count": len(paged_matches),
        "pattern": pattern,
        "sort_by": sort_by,
        "base_path": base_path,
        "total_matches_seen": total_matches,
        "truncated": effective_truncated,
        "scan_scope": str(scan_scope),
        "pagination": {
            "cursor": cursor,
            "page_size": page_size,
            "next_cursor": next_cursor,
            "has_more": has_more,
            "scan_limit": scan_limit,
        },
    }
    truncation_reason = "page_size_limit" if has_more else None
    if truncation_reason is not None:
        payload["truncation_reason"] = truncation_reason
    if paged_details is not None:
        payload["details"] = paged_details
    return payload


async def _glob_python_backend(
    *,
    file_service: FileService,
    base_dir: Path,
    pattern: str,
    patterns: list[str],
    recursive: bool,
    include_details: bool,
    sort_by: str,
    scan_limit: int,
    exclude_patterns: list[str],
    guard,
    cursor: int,
    page_size: int,
    base_path: str,
    policy_root: Path | None = None,
    max_depth: int | None = None,
) -> dict[str, Any]:
    matches, details, truncated, total_matches = await _collect_glob_matches_streaming(
        file_service,
        base_dir=base_dir,
        patterns=patterns,
        recursive=recursive,
        include_details=include_details,
        sort_by=sort_by,
        limit=scan_limit,
        exclude_patterns=exclude_patterns,
        guard=guard,
        policy_root=policy_root,
        max_depth=max_depth,
    )
    payload = _build_glob_result_payload(
        matches=matches,
        details=details if include_details else None,
        cursor=cursor,
        page_size=page_size,
        scan_limit=scan_limit,
        pattern=pattern,
        sort_by=sort_by,
        base_path=base_path,
        total_matches=total_matches,
        truncated=bool(truncated),
        scan_scope=base_dir,
    )
    if include_details and "details" not in payload:
        payload["details"] = []
    return payload


async def _glob_rg_backend(
    *,
    file_service: FileService,
    base_dir: Path,
    pattern: str,
    exclude_patterns: list[str],
    include_all: bool,
    guard,
    cursor: int,
    page_size: int,
    scan_limit: int,
    sort_by: str,
    base_path: str,
    policy_root: Path | None = None,
    max_depth: int | None = None,
) -> dict[str, Any]:
    rg_candidates = await rg_list_files(
        file_service=file_service,
        search_path=base_dir,
        pattern=pattern,
        exclude_patterns=exclude_patterns,
        include_all=include_all,
        time_budget_ms=guard.time_budget_ms,
        verify_is_file=False,
        recursive=True,
        max_depth=max_depth,
        policy_root=policy_root,
    )
    matches: list[str] = []
    total_matches = 0
    yielder = ScanYielder()
    for candidate in rg_candidates:
        await yielder.maybe_yield()

        if should_exclude(candidate, exclude_patterns, policy_root=policy_root):
            continue
        if not _matches_glob_candidate(candidate, base_dir=base_dir, pattern=pattern):
            continue
        path_text = str(candidate)
        total_matches += 1
        if not guard.try_consume(
            add_nodes=1,
            add_results=1,
            add_bytes=max(1, _estimate_path_bytes(path_text)),
        ):
            break
        if len(matches) < scan_limit:
            matches.append(path_text)
    matches.sort(key=_normalized_path_sort_key)
    rg_truncated = bool(guard.truncated) or total_matches > len(matches)
    return _build_glob_result_payload(
        matches=matches,
        details=None,
        cursor=cursor,
        page_size=page_size,
        scan_limit=scan_limit,
        pattern=pattern,
        sort_by=sort_by,
        base_path=base_path,
        total_matches=total_matches,
        truncated=rg_truncated,
        scan_scope=base_dir,
    )


@filesystem_public_handler(default_view="compact")
async def search_files(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    """파일 검색 (이름 또는 내용으로)."""
    file_service = FileService.from_context(context)
    path = params.get("path", ".")
    requested_path = str(path)
    preset = normalize_search_preset(
        params.get("search_preset") if params.get("search_preset") is not None else params.get("profile")
    )
    pattern = params.get("pattern")
    content_pattern = params.get("content_pattern")
    case_sensitive = coerce_bool(params.get("case_sensitive", True), True)
    max_depth = (
        to_int(params.get("max_depth"), 0, minimum=1, maximum=10)
        if params.get("max_depth") is not None
        else None
    )
    max_results_error = _validate_public_max_results(params, action="search_files")
    if max_results_error:
        return max_results_error
    guard = build_limit_guard(
        _guard_params_for_search(params, preset=preset),
        tool_name="search_files",
        defaults=preset_limit_defaults(preset),
        apply_profile=False,
    )
    requested_max_results = to_int(
        params.get("max_results", _DEFAULT_PUBLIC_SEARCH_RESULTS),
        _DEFAULT_PUBLIC_SEARCH_RESULTS,
        minimum=1,
    )
    max_results = min(requested_max_results, guard.max_results)
    max_file_size, heartbeat_interval_ms = _resolve_search_io_limits(params, preset=preset)
    allow_root_search = coerce_bool(params.get("allow_root_search", False), False)
    include_all = coerce_bool(params.get("include_all", False), False)
    exclude_patterns = normalize_exclude_patterns(include_all, params.get("exclude_patterns", []))
    warnings: list[str] = []

    try:
        search_path, scope_error = await resolve_search_scope(
            file_service,
            path=path,
            allow_root_search=allow_root_search,
        )
        if scope_error:
            return cast(dict[str, Any], scope_error)
        assert search_path is not None
        mount_origin = await file_service.resolve_mount_metadata(requested_path, capability="read")
        policy_root = await resolve_search_policy_root(
            file_service,
            search_path=search_path,
            requested_path=requested_path,
            context=context,
            mount_origin=mount_origin,
        )

        search_result, early_response = await run_with_rg_fallback(
            op_name="search_files",
            guard=guard,
            warnings=warnings,
            rg_available=is_rg_available,
            run_rg=lambda: search_files_rg(
                file_service=file_service,
                search_path=search_path,
                pattern=pattern,
                content_pattern=content_pattern,
                case_sensitive=case_sensitive,
                max_results=max_results,
                max_file_size=max_file_size,
                exclude_patterns=exclude_patterns,
                include_all=include_all,
                time_budget_ms=guard.time_budget_ms,
                policy_root=policy_root,
                max_depth=max_depth,
            ),
            run_python=lambda: search_files_python(
                file_service=file_service,
                search_path=search_path,
                policy_root=policy_root,
                pattern=pattern,
                content_pattern=content_pattern,
                case_sensitive=case_sensitive,
                max_results=max_results,
                max_file_size=max_file_size,
                exclude_patterns=exclude_patterns,
                include_all=include_all,
                max_scan_nodes=guard.max_nodes,
                time_budget_ms=guard.time_budget_ms,
                heartbeat_interval_ms=heartbeat_interval_ms,
                max_depth=max_depth,
            ),
        )
        if early_response:
            return cast(dict[str, Any], early_response)
        assert search_result is not None

        result_rows = list(search_result.get("results") or [])
        if exclude_patterns and not include_all:
            result_rows = [
                row
                for row in result_rows
                if not should_exclude(
                    Path(str(row.get("path") or "")),
                    exclude_patterns,
                    policy_root=policy_root,
                )
            ]
        total_found = search_result.get("total_found")
        if isinstance(total_found, bool) or not isinstance(total_found, int) or total_found < len(result_rows):
            total_found = len(result_rows)
        trimmed_rows, trimmed = trim_collection_with_guard(result_rows, guard)
        if trimmed:
            warnings.append("Search output exceeded guard limits; partial result returned.")
        search_result["results"] = trimmed_rows
        search_result["total_found"] = total_found
        search_result["truncated"] = bool(search_result.get("truncated")) or trimmed or guard.truncated
        search_result.setdefault("scan_scope", str(search_path))
        return cast(
            dict[str, Any],
            attach_contract_meta_with_guard(
                search_result,
                guard=guard,
                warnings=warnings,
                max_results=max_results,
            ),
        )
    except Exception as e:
        logger.error("Error searching files: %s", e)
        return {"error": str(e), "error_code": FS_INTERNAL_ERROR}


@filesystem_public_handler(default_view="compact")
async def grep(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    """파일 내용에서 정규표현식 패턴 검색."""
    pattern = params.get("pattern")
    path = params.get("path", ".")
    requested_path = str(path)
    preset = normalize_search_preset(params.get("search_preset"))
    case_sensitive = coerce_bool(params.get("case_sensitive", True), True)
    fixed_string = coerce_bool(params.get("fixed_string", False), False)
    recursive = coerce_bool(params.get("recursive", True), True)
    output_mode = _normalize_choice(params.get("output_mode"), default="matches", allowed=_GREP_OUTPUT_MODES)
    file_types = params.get("file_types")
    name_pattern = str(params.get("name_pattern") or "").strip() or None
    multiline = coerce_bool(params.get("multiline", False), False)
    only_matching = coerce_bool(params.get("only_matching", False), False)
    context_lines = to_int(params.get("context_lines", 0), 0, minimum=0, maximum=GREP_MAX_CONTEXT_LINES)
    before_context = _resolve_context_side(params.get("before_context"), default=context_lines)
    after_context = _resolve_context_side(params.get("after_context"), default=context_lines)
    max_depth = (
        to_int(params.get("max_depth"), 0, minimum=1, maximum=10)
        if params.get("max_depth") is not None
        else None
    )
    max_results_error = _validate_public_max_results(params, action="grep")
    if max_results_error:
        return max_results_error
    guard_params = _guard_params_for_search(params, preset=preset)
    guard_params.pop("max_results", None)
    guard = build_limit_guard(
        guard_params,
        tool_name="grep",
        defaults={
            **preset_limit_defaults(preset),
            "max_results": _MAX_PUBLIC_SEARCH_RESULTS,
        },
        apply_profile=False,
    )
    cursor, cursor_error, requested_max_results, page_size, scan_limit = _resolve_paged_scan_limits(
        cursor_raw=params.get("cursor"),
        max_results_raw=params.get("max_results", _DEFAULT_PUBLIC_SEARCH_RESULTS),
        guard_max_results=guard.max_results,
        default_max_results=_DEFAULT_PUBLIC_SEARCH_RESULTS,
    )
    if cursor_error:
        return {
            "error": cursor_error,
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "cursor", "provided": params.get("cursor")},
        }
    if not output_mode:
        return {
            "error": "output_mode must be one of: matches, files, count",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "output_mode", "provided": params.get("output_mode")},
        }
    max_file_size, heartbeat_interval_ms = _resolve_search_io_limits(params, preset=preset)
    allow_root_search = coerce_bool(params.get("allow_root_search", False), False)
    include_all = coerce_bool(params.get("include_all", False), False)
    exclude_patterns = normalize_exclude_patterns(include_all, params.get("exclude_patterns", []))
    exclude_patterns, log_override_applied = apply_file_type_exclude_overrides(exclude_patterns, file_types)
    exclude_patterns = remove_default_grep_log_exclude(exclude_patterns)
    warnings: list[str] = []

    if output_mode != "count":
        append_cursor_warnings(warnings=warnings, cursor=cursor, max_results=guard.max_results)
    if log_override_applied:
        warnings.append("log file excludes were removed because file_types includes 'log'.")
    if not pattern:
        return {
            "error": "Pattern is required",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "pattern", "expected": "non-empty string"},
        }

    # The pattern is rg syntax. Python's `re` only rejects it up front when Python
    # is the engine; with rg available, rg judges it and a pattern only rg rejects
    # (look-around, backreferences) still runs on the Python fallback.
    python_regex_error: str | None = None
    if not fixed_string:
        try:
            re.compile(pattern)
        except re.error as e:
            python_regex_error = str(e)
            if not is_rg_available():
                return _invalid_regex_payload(pattern, python_regex_error)

    def _on_rg_error(rg_error: Exception) -> dict[str, Any] | None:
        if python_regex_error is None:
            return None
        if isinstance(rg_error, RgRegexParseError):
            return _invalid_regex_payload(pattern, str(rg_error))
        return {
            "error": (
                f"ripgrep failed ({summarize_error(rg_error)}) and the Python fallback cannot "
                f"compile this pattern: {python_regex_error}"
            ),
            "error_code": FS_INTERNAL_ERROR,
            "detail": {"field": "pattern", "provided": pattern, "reason": "regex_engine_unavailable"},
        }

    file_service = FileService.from_context(context)
    try:
        search_path, scope_error = await resolve_search_scope(
            file_service,
            path=path,
            allow_root_search=allow_root_search,
        )
        if scope_error:
            return cast(dict[str, Any], scope_error)
        assert search_path is not None
        mount_origin = await file_service.resolve_mount_metadata(requested_path, capability="read")
        policy_root = await resolve_search_policy_root(
            file_service,
            search_path=search_path,
            requested_path=requested_path,
            context=context,
            mount_origin=mount_origin,
        )

        def _grep_backend_kwargs() -> dict[str, Any]:
            # Built at call time: the guard budget may be adjusted for queue wait first.
            return {
                "file_service": file_service,
                "search_path": search_path,
                "policy_root": policy_root,
                "pattern": pattern,
                "case_sensitive": case_sensitive,
                "recursive": recursive,
                "file_types": file_types,
                "before_context": before_context,
                "after_context": after_context,
                "multiline": multiline,
                "only_matching": only_matching,
                "max_results": page_size + 1 if output_mode == "matches" else guard.max_results,
                "result_offset": cursor if output_mode == "matches" else 0,
                "result_limit": page_size + 1 if output_mode == "matches" else None,
                "max_file_size": max_file_size,
                "exclude_patterns": exclude_patterns,
                "include_all": include_all,
                "time_budget_ms": guard.time_budget_ms,
                "output_mode": output_mode,
                "fixed_string": fixed_string,
                "max_depth": max_depth,
                "name_pattern": name_pattern,
            }

        grep_result, early_response = await run_with_rg_fallback(
            op_name="grep",
            guard=guard,
            warnings=warnings,
            rg_available=is_rg_available,
            run_rg=lambda: grep_rg(**_grep_backend_kwargs()),
            run_python=lambda: grep_python(
                **_grep_backend_kwargs(),
                max_scan_nodes=guard.max_nodes,
                heartbeat_interval_ms=heartbeat_interval_ms,
            ),
            on_rg_error=_on_rg_error,
        )
        if early_response:
            return cast(dict[str, Any], early_response)
        assert grep_result is not None

        effective_truncated = bool(grep_result.get("truncated")) or guard.truncated
        limits_scan_limit = guard.max_results
        if output_mode == "matches":
            matches = sorted(list(grep_result.get("matches") or []), key=_grep_match_sort_key)
            result_windowed = bool(grep_result.pop("_result_windowed", False))
            backend_has_more = bool(grep_result.pop("_result_has_more", False))
            if result_windowed:
                paged_matches = matches[:page_size]
                has_more = backend_has_more or len(matches) > page_size
                next_cursor = cursor + len(paged_matches) if paged_matches and has_more else None
                trimmed = False
            else:
                trimmed_matches, trimmed = trim_collection_with_guard(matches, guard)
                if trimmed:
                    warnings.append("Grep output exceeded guard limits; partial result returned.")
                paged_matches, next_cursor = paginate_items(
                    trimmed_matches,
                    cursor=cursor,
                    page_size=page_size,
                    truncated=bool(grep_result.get("truncated")),
                )
                has_more = next_cursor is not None
            effective_truncated = effective_truncated or trimmed or has_more
            if effective_truncated and not paged_matches:
                scan_stop_reason = str(grep_result.get("scan_stop_reason") or "").strip()
                if scan_stop_reason:
                    warnings.append(
                        "incomplete scan: guard limits were reached before any match could be returned "
                        f"({scan_stop_reason}); absence of returned matches does not prove absence in scope; "
                        "narrow path or increase time_budget_ms/max_nodes."
                    )
                else:
                    warnings.append(
                        "incomplete scan: guard limits were reached before any match could be returned; "
                        "absence of returned matches does not prove absence in scope; "
                        "narrow path or increase time_budget_ms/max_nodes."
                    )
            grep_result["matches"] = paged_matches
            grep_result["match_count"] = len(paged_matches)
            grep_result["file_count"] = len(
                {str(row.get("file") or "") for row in paged_matches if isinstance(row, dict) and row.get("file")}
            )
            if has_more:
                grep_result["truncation_reason"] = "page_size_limit"
            limits_scan_limit = cursor + page_size + 1 if result_windowed else scan_limit
            grep_result["pagination"] = {
                "cursor": cursor,
                "page_size": page_size,
                "next_cursor": next_cursor,
                "has_more": has_more,
                "scan_limit": limits_scan_limit,
            }
        elif output_mode == "files":
            files = sorted(list(grep_result.get("files") or []), key=_normalized_path_sort_key)
            paged_files, next_cursor = paginate_items(
                files,
                cursor=cursor,
                page_size=page_size,
                truncated=bool(grep_result.get("truncated")),
            )
            grep_result.pop("matches", None)
            grep_result["files"] = paged_files
            grep_result["file_count"] = len(paged_files)
            grep_result["count"] = to_int(
                grep_result.get("total_matched_files"),
                len(files),
                minimum=0,
            )
            has_more = next_cursor is not None
            if has_more:
                effective_truncated = True
                grep_result["truncation_reason"] = "page_size_limit"
            grep_result["pagination"] = {
                "cursor": cursor,
                "page_size": page_size,
                "next_cursor": next_cursor,
                "has_more": has_more,
                "scan_limit": guard.max_results,
            }
        else:
            grep_result.pop("matches", None)
            grep_result.pop("files", None)
            grep_result.pop("pagination", None)
            grep_result["match_count"] = to_int(grep_result.get("total_matches_seen"), 0, minimum=0)
            grep_result["file_count"] = to_int(
                grep_result.get("total_matched_files"),
                grep_result.get("file_count"),
                minimum=0,
            )
        diagnostics = grep_result.get("diagnostics") if isinstance(grep_result, dict) else None
        if isinstance(diagnostics, dict):
            extend_rg_diagnostic_warnings(warnings, diagnostics)
        grep_result["output_mode"] = output_mode
        grep_result["truncated"] = effective_truncated
        grep_result.setdefault("scan_scope", str(search_path))
        return cast(
            dict[str, Any],
            attach_contract_meta_with_guard(
                grep_result,
                guard=guard,
                warnings=warnings,
                limits=(
                    _paged_limits_payload(
                        guard,
                        requested_max_results=requested_max_results,
                        page_size=page_size,
                        scan_limit=limits_scan_limit,
                        include_time_budget=(
                            params.get("time_budget_ms") is not None or params.get("search_preset") is not None
                        ),
                    )
                    if output_mode != "count"
                    else None
                ),
            ),
        )
    except Exception as e:
        logger.error("Error in grep search: %s", e)
        return {"error": str(e), "error_code": FS_INTERNAL_ERROR}


@filesystem_public_handler(schema_aliases=("glob",), default_view="compact")
async def glob_files(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Glob 패턴으로 파일 검색."""
    pattern = params.get("pattern")
    base_path = params.get("path", ".")
    requested_path = str(base_path)
    preset = normalize_search_preset(params.get("search_preset"))
    recursive = coerce_bool(params.get("recursive", True), True)
    max_depth = (
        to_int(params.get("max_depth"), 0, minimum=1, maximum=10)
        if params.get("max_depth") is not None
        else None
    )
    include_details = coerce_bool(params.get("include_details", False), False)
    sort_by = _normalize_choice(params.get("sort_by"), default="path", allowed=_GLOB_SORT_MODES)
    allow_root_search = coerce_bool(params.get("allow_root_search", False), False)
    include_all = coerce_bool(params.get("include_all", False), False)
    raw_exclude_patterns = params.get("exclude_patterns", [])
    custom_excludes_applied = has_custom_exclude_patterns(raw_exclude_patterns)
    exclude_patterns = normalize_exclude_patterns(include_all, raw_exclude_patterns)
    max_results_error = _validate_public_max_results(params, action="glob")
    if max_results_error:
        return max_results_error

    guard_params = _guard_params_for_search(params, preset=preset)
    guard_params.pop("max_results", None)
    preset_defaults = preset_limit_defaults(preset)
    guard = build_limit_guard(
        guard_params,
        tool_name="glob",
        defaults={
            **preset_defaults,
            "max_results": 1000,
            "max_nodes": max(4000, int(preset_defaults.get("max_nodes", 0) or 0)),
        },
        apply_profile=False,
    )
    cursor, cursor_error, requested_max_results, page_size, scan_limit = _resolve_paged_scan_limits(
        cursor_raw=params.get("cursor"),
        max_results_raw=params.get("max_results", guard.max_results),
        guard_max_results=guard.max_results,
        default_max_results=1000,
    )
    if cursor_error:
        return {
            "error": cursor_error,
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "cursor", "provided": params.get("cursor")},
        }
    if not sort_by:
        return {
            "error": "sort_by must be one of: path, modified",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "sort_by", "provided": params.get("sort_by")},
        }
    if sort_by == "modified" and not include_details:
        return {
            "error": "sort_by=modified requires include_details=true",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "sort_by", "provided": params.get("sort_by")},
        }

    if not pattern:
        return {
            "error": "pattern is required",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "pattern", "expected": "non-empty string"},
        }

    try:
        split_result = _split_absolute_glob_pattern(str(pattern))
        if split_result:
            base_path, pattern = split_result

        file_service = FileService.from_context(context)
        base_dir, scope_error = await resolve_search_scope(
            file_service,
            path=base_path,
            allow_root_search=allow_root_search,
            require_dir=True,
        )
        if scope_error:
            return cast(dict[str, Any], scope_error)
        assert base_dir is not None
        mount_origin = await file_service.resolve_mount_metadata(requested_path, capability="read")
        policy_root = await resolve_search_policy_root(
            file_service,
            search_path=base_dir,
            requested_path=requested_path,
            context=context,
            mount_origin=mount_origin,
        )
        base_dir, pattern = await _narrow_glob_scope(
            file_service,
            base_dir=base_dir,
            pattern=str(pattern),
        )
        base_path = str(base_dir)
        expanded_patterns = expand_glob_braces(str(pattern))

        warnings: list[str] = []
        append_cursor_warnings(warnings=warnings, cursor=cursor, max_results=guard.max_results)
        if include_all:
            warnings.append("include_all=true: default excludes are disabled.")
        if len(expanded_patterns) > 1:
            warnings.append(f"Expanded brace pattern into {len(expanded_patterns)} glob variants.")
        result_payload_raw, early_response = await run_with_rg_fallback(
            op_name="glob",
            guard=guard,
            warnings=warnings,
            rg_available=lambda: recursive and (not include_details) and sort_by == "path" and len(expanded_patterns) == 1 and is_rg_available(),
            run_rg=lambda: _glob_rg_backend(
                file_service=file_service,
                base_dir=base_dir,
                pattern=str(pattern),
                exclude_patterns=exclude_patterns,
                include_all=include_all,
                guard=guard,
                cursor=cursor,
                page_size=page_size,
                scan_limit=scan_limit,
                sort_by=sort_by,
                base_path=base_path,
                policy_root=policy_root,
                max_depth=max_depth,
            ),
            run_python=lambda: _glob_python_backend(
                file_service=file_service,
                base_dir=base_dir,
                pattern=str(pattern),
                patterns=expanded_patterns,
                recursive=recursive,
                include_details=include_details,
                sort_by=sort_by,
                scan_limit=scan_limit,
                exclude_patterns=exclude_patterns,
                guard=guard,
                cursor=cursor,
                page_size=page_size,
                base_path=base_path,
                policy_root=policy_root,
                max_depth=max_depth,
            ),
        )
        if early_response:
            return cast(dict[str, Any], early_response)
        assert result_payload_raw is not None
        result_payload = result_payload_raw
        pagination = result_payload.get("pagination") if isinstance(result_payload, dict) else None
        next_cursor = pagination.get("next_cursor") if isinstance(pagination, dict) else None
        truncation_reason, internal_cap_hit, internal_cap = _classify_glob_truncation(
            guard=guard,
            page_size=page_size,
            next_cursor=next_cursor if isinstance(next_cursor, int) else None,
        )
        if truncation_reason is not None:
            result_payload["truncation_reason"] = truncation_reason
        if internal_cap_hit:
            result_payload["internal_cap_hit"] = True
            result_payload["internal_cap"] = internal_cap

        _mark_non_resumable_glob_scan_stop(
            result_payload,
            truncation_reason=truncation_reason,
        )
        normalized_guard_warnings = _normalize_glob_guard_warnings(guard=guard, page_size=page_size)
        if next_cursor is not None and truncation_reason == "page_size_limit":
            warnings.append(f"page_size_limit reached ({page_size}). Use next_cursor to continue.")
        if custom_excludes_applied and int(result_payload.get("total_matches_seen") or 0) == 0:
            warnings.append(
                "No matches were returned with custom exclude_patterns applied. "
                "If this is unexpected, retry once without those custom exclude_patterns to verify filtering."
            )
        elif (not include_all) and int(result_payload.get("total_matches_seen") or 0) == 0:
            warnings.append(
                "No matches were returned with default broad-discovery excludes enabled. "
                "If dependency/generated directories are relevant, retry with include_all=true."
            )

        return cast(
            dict[str, Any],
            attach_mount_origin(
                attach_contract_meta_with_guard(
                    result_payload,
                    guard=guard,
                    warnings=[*warnings, *normalized_guard_warnings],
                    limits=_paged_limits_payload(
                        guard,
                        requested_max_results=requested_max_results,
                        page_size=page_size,
                        scan_limit=scan_limit,
                        include_time_budget=(
                            params.get("time_budget_ms") is not None or params.get("search_preset") is not None
                        ),
                    ),
                    include_guard_warnings=False,
                ),
                mount_origin,
            ),
        )
    except Exception as e:
        logger.error("Error in glob search: %s", e)
        return {"error": str(e), "error_code": FS_INTERNAL_ERROR}


__all__ = [
    "glob_files",
    "grep",
    "search_files",
]
