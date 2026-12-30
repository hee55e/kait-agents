"""ripgrep 기반 filesystem search backend."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import re
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from kait_os_main.core.common.sensitive_file_source import RECOVERY_DIRECTORY, private_recovery_path
from kait_os_main.core.filesystem import FileService

from ..core.size_fields import apply_size_fields
from .common import (
    DEFAULT_GREP_MAX_LINE_CHARS,
    RG_OK_EXIT_CODES,
    attach_grep_context,
    build_rg_exclude_globs,
    extract_event_path,
    extract_searched_file_count,
    grep_match_entries,
    iter_rg_events,
    matches_name_pattern,
    parse_file_types,
    should_exclude,
    to_int,
)

_RG_CWD: ContextVar[str | None] = ContextVar("filesystem_search_rg_cwd", default=None)
logger = logging.getLogger(__name__)


class RgRegexParseError(RuntimeError):
    """ripgrep rejected the pattern itself, as opposed to failing the scan."""


def _is_rg_regex_parse_error(stderr: str) -> bool:
    lowered = str(stderr or "").lower()
    return "regex parse error" in lowered or "error compiling pattern" in lowered


def _apply_owned_ignore_policy(args: list[str]) -> None:
    """Keep KAIT exclude globs authoritative over ambient VCS ignore files.

    ``exclude_patterns`` already encodes the public ``include_all`` choice and
    the default quarantine policy.  Letting ripgrep additionally consult a
    repository's ignore files would silently add a second, caller-invisible
    exclusion layer, so every filesystem-search invocation disables it.
    """

    args.append("--no-ignore")


def _prepare_rg_execution(search_path: Path, policy_root: Path | None) -> tuple[str, Path | None]:
    if policy_root is None:
        return str(search_path), None
    try:
        resolved_root = policy_root.expanduser().resolve()
        resolved_search = search_path.expanduser().resolve()
        relative_search = resolved_search.relative_to(resolved_root)
    except (OSError, RuntimeError, ValueError):
        return str(search_path), None
    return relative_search.as_posix() or ".", resolved_root


def _absolute_rg_path(path_value: str, execution_root: Path | None) -> Path:
    candidate = Path(path_value)
    if execution_root is not None and not candidate.is_absolute():
        return (execution_root / candidate).resolve()
    return candidate


def _absolutize_rg_events(events: list[dict[str, Any]], execution_root: Path | None) -> list[dict[str, Any]]:
    if execution_root is None:
        return events
    for event in events:
        data = event.get("data")
        if not isinstance(data, dict):
            continue
        path_payload = data.get("path")
        if isinstance(path_payload, dict):
            for key in ("text", "bytes"):
                raw_path = path_payload.get(key)
                if isinstance(raw_path, str) and raw_path:
                    path_payload[key] = str(_absolute_rg_path(raw_path, execution_root))
                    break
        elif isinstance(path_payload, str) and path_payload:
            data["path"] = str(_absolute_rg_path(path_payload, execution_root))
    return events


def _filter_rg_events_by_exclude_policy(
    events: list[dict[str, Any]],
    *,
    exclude_patterns: list[str],
    policy_root: Path | None,
) -> list[dict[str, Any]]:
    filtered: list[dict[str, Any]] = []
    for event in events:
        data = event.get("data")
        event_path = extract_event_path(data) if isinstance(data, dict) else None
        if event_path and should_exclude(Path(event_path), exclude_patterns, policy_root=policy_root):
            continue
        filtered.append(event)
    return filtered


def _filter_rg_events_by_file_types(
    events: list[dict[str, Any]],
    *,
    file_types: Any,
) -> list[dict[str, Any]]:
    allowed = {f".{ext.lower().lstrip('.')}" for ext in parse_file_types(file_types) if ext}
    if not allowed:
        return events
    filtered: list[dict[str, Any]] = []
    for event in events:
        data = event.get("data")
        event_path = extract_event_path(data) if isinstance(data, dict) else None
        if event_path and Path(event_path).suffix.lower() not in allowed:
            continue
        filtered.append(event)
    return filtered


def _filter_rg_events_by_name_pattern(
    events: list[dict[str, Any]],
    *,
    name_pattern: str | None,
    search_path: Path,
) -> list[dict[str, Any]]:
    if not str(name_pattern or "").strip():
        return events
    filtered: list[dict[str, Any]] = []
    for event in events:
        data = event.get("data")
        event_path = extract_event_path(data) if isinstance(data, dict) else None
        if not event_path or matches_name_pattern(Path(event_path), search_root=search_path, pattern=name_pattern):
            filtered.append(event)
    return filtered


async def _run_rg_scoped(
    args: list[str],
    *,
    timeout_ms: int | None,
    execution_root: Path | None,
) -> tuple[int, str, str, bool, int]:
    # All three builders put the sole search root last. Explicit roots can
    # override globs, and caller --glob values can override earlier exclusions.
    # Enforce private storage here, after those values and before spawning rg.
    root = Path(args[-1])
    if execution_root is not None:
        root = execution_root / root
    if private_recovery_path(root) or private_recovery_path(root.resolve()):
        raise PermissionError('Private file recovery storage is not searchable')
    args = [*args[:-1], '--iglob', f'!{RECOVERY_DIRECTORY}',
            '--iglob', f'!{RECOVERY_DIRECTORY}-' + '[0-9a-f]' * 32, '--', args[-1]]
    token = _RG_CWD.set(str(execution_root) if execution_root is not None else None)
    try:
        return await run_rg(args, timeout_ms=timeout_ms)
    finally:
        _RG_CWD.reset(token)


async def _run_rg_once(args: list[str], *, timeout_ms: int | None = None) -> tuple[int, str, str, bool, int]:
    started_at = time.perf_counter()
    try:
        proc = await asyncio.create_subprocess_exec(
            "rg",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=_RG_CWD.get(),
        )
    except FileNotFoundError:
        elapsed = max(0, int((time.perf_counter() - started_at) * 1000))
        return 127, "", "rg not found", False, elapsed

    timed_out = False
    try:
        if timeout_ms and timeout_ms > 0:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_ms / 1000)
        else:
            stdout, stderr = await proc.communicate()
    except asyncio.TimeoutError:
        timed_out = True
        # Prefer graceful shutdown first. Deep filesystem walks may still ignore
        # SIGTERM/TerminateProcess, so keep a bounded kill escalation path.
        try:
            proc.terminate()
        except ProcessLookupError:
            pass
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=5)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            stdout, stderr = await proc.communicate()
    elapsed = max(0, int((time.perf_counter() - started_at) * 1000))
    returncode = proc.returncode if proc.returncode is not None else 0
    return (
        124 if timed_out else returncode,
        stdout.decode("utf-8", errors="replace"),
        stderr.decode("utf-8", errors="replace").strip(),
        timed_out,
        elapsed,
    )


async def run_rg(args: list[str], *, timeout_ms: int | None = None) -> tuple[int, str, str, bool, int]:
    """Run ripgrep once with a bounded timeout."""

    return await _run_rg_once(args, timeout_ms=timeout_ms)


async def rg_list_files(
    file_service: FileService,
    *,
    search_path: Path,
    pattern: str | None,
    exclude_patterns: list[str],
    include_all: bool = False,
    time_budget_ms: int | None = None,
    verify_is_file: bool = False,
    recursive: bool = True,
    max_depth: int | None = None,
    policy_root: Path | None = None,
) -> list[Path]:
    args: list[str] = ["--files", "--hidden"]
    _apply_owned_ignore_policy(args)
    if max_depth is not None:
        args.extend(["--max-depth", str(max_depth)])
    elif not recursive:
        args.extend(["--max-depth", "1"])
    for glob_pattern in build_rg_exclude_globs(exclude_patterns, policy_root=policy_root):
        args.extend(["--glob", glob_pattern])
    if pattern:
        args.extend(["--glob", pattern])
    search_argument, execution_root = _prepare_rg_execution(search_path, policy_root)
    args.append(search_argument)

    return_code, stdout, stderr, timed_out, _elapsed_ms = await _run_rg_scoped(
        args,
        timeout_ms=time_budget_ms,
        execution_root=execution_root,
    )
    if timed_out:
        raise TimeoutError(f"rg --files timed out after {time_budget_ms}ms")
    if return_code not in RG_OK_EXIT_CODES and not _is_permission_limited_partial_result(
        return_code,
        stderr,
    ):
        raise RuntimeError(stderr or f"rg --files failed with exit code {return_code}")
    if return_code not in RG_OK_EXIT_CODES:
        diagnostics = _summarize_rg_stderr(stderr)
        denied_count = int(
            (diagnostics.get("access_denied") or {}).get("count") or 0
        )
        logger.warning(
            "ripgrep file listing returned a permission-limited partial result "
            "(access_denied=%d); skipping Python fallback",
            denied_count,
        )

    results: list[Path] = []
    seen: set[str] = set()
    for line in stdout.splitlines():
        value = line.strip()
        if not value:
            continue
        file_path = _absolute_rg_path(value, execution_root)
        if should_exclude(file_path, exclude_patterns, policy_root=policy_root):
            continue
        key = str(file_path)
        if key in seen:
            continue
        seen.add(key)
        if verify_is_file:
            try:
                if not await file_service.is_file(file_path):
                    continue
            except OSError as exc:
                logger.debug("Skipping unreadable rg candidate %s: %s", file_path, type(exc).__name__)
                continue
        results.append(file_path)
    results.sort(key=lambda candidate: _path_sort_key(str(candidate)))
    return results


def _path_sort_key(path_text: str) -> tuple[str, str]:
    normalized = str(path_text).replace("\\", "/")
    return normalized.casefold(), normalized


def _grep_event_sort_key(event: dict[str, Any]) -> tuple[tuple[str, str], int, int]:
    data = event.get("data")
    if not isinstance(data, dict):
        return (("", ""), 2, 0)
    event_path = extract_event_path(data)
    if not event_path:
        return (("", ""), 2, 0)
    event_type_rank = 0 if event.get("type") == "begin" else 1
    return (_path_sort_key(event_path), event_type_rank, to_int(data.get("line_number"), 0, minimum=0))


def _append_explicit_pattern_arg(args: list[str], pattern: str) -> None:
    args.extend(["-e", pattern])

_RG_ACCESS_DENIED_RE = re.compile(r"^rg:\s+(?P<path>.*?):\s+(?:Access is denied|액세스가 거부되었습니다)\.", re.IGNORECASE)


def _summarize_rg_stderr(stderr: str) -> dict[str, Any]:
    """Return structured, compact diagnostics from ripgrep stderr."""
    diagnostics: dict[str, Any] = {}
    access_denied_paths: list[str] = []
    other_lines: list[str] = []
    for raw_line in str(stderr or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _RG_ACCESS_DENIED_RE.match(line)
        if match:
            path_text = match.group("path").strip()
            if path_text and path_text not in access_denied_paths:
                access_denied_paths.append(path_text)
            continue
        other_lines.append(line)

    if access_denied_paths:
        diagnostics["access_denied"] = {
            "count": len(access_denied_paths),
            "paths": access_denied_paths[:20],
            "truncated": len(access_denied_paths) > 20,
        }
    if other_lines:
        diagnostics["stderr_preview"] = other_lines[:20]
        diagnostics["stderr_truncated"] = len(other_lines) > 20
    return diagnostics


def _is_permission_limited_partial_result(return_code: int, stderr: str) -> bool:
    """Accept rg's readable stdout when only inaccessible paths caused exit 2.

    On Windows a broad search commonly encounters protected directories.  rg
    still emits valid results for the readable portion of the tree, but exits
    with code 2.  Treating that as a backend crash starts a second, much slower
    Python traversal over the same protected scope while retaining the shared
    search slot.  Only the fully-classified access-denied case is recoverable;
    parse errors and every other stderr line remain hard failures.
    """

    if return_code in RG_OK_EXIT_CODES:
        return False
    diagnostics = _summarize_rg_stderr(stderr)
    return bool(diagnostics.get("access_denied")) and not diagnostics.get(
        "stderr_preview"
    )


def extend_rg_diagnostic_warnings(warnings: list[str], diagnostics: dict[str, Any]) -> None:
    access_denied = diagnostics.get("access_denied") if isinstance(diagnostics, dict) else None
    if isinstance(access_denied, dict) and int(access_denied.get("count") or 0) > 0:
        warnings.append(f"access_denied: {int(access_denied.get('count') or 0)} path(s) could not be scanned.")


async def _build_name_only_results(
    file_service: FileService,
    *,
    sorted_files: list[Path],
    max_results: int,
) -> tuple[list[dict[str, Any]], int, bool, int]:
    results: list[dict[str, Any]] = []
    files_scanned = 0
    truncated = False
    total_found = len(sorted_files)

    for file_path in sorted_files:
        if len(results) >= max_results:
            truncated = True
            break
        try:
            stat = await file_service.stat(file_path)
        except OSError as exc:
            logger.debug("Skipping unstatable rg candidate %s: %s", file_path, type(exc).__name__)
            continue
        files_scanned += 1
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

    return results, files_scanned, truncated, total_found


async def _build_content_match_results(
    file_service: FileService,
    *,
    search_path: Path,
    pattern: str | None,
    content_pattern: str,
    case_sensitive: bool,
    max_results: int,
    max_file_size: int,
    exclude_patterns: list[str],
    include_all: bool,
    time_budget_ms: int | None = None,
    policy_root: Path | None = None,
    max_depth: int | None = None,
) -> tuple[list[dict[str, Any]], int, int, bool, int]:
    args: list[str] = [
        "-c",
        "--with-filename",
        "--no-heading",
        "--hidden",
        "--max-filesize",
        str(max_file_size),
        "-F",
    ]
    _apply_owned_ignore_policy(args)
    if not case_sensitive:
        args.append("-i")
    if max_depth is not None:
        args.extend(["--max-depth", str(max_depth)])
    for glob_pattern in build_rg_exclude_globs(exclude_patterns, policy_root=policy_root):
        args.extend(["--glob", glob_pattern])
    if pattern:
        args.extend(["--glob", pattern])
    _append_explicit_pattern_arg(args, content_pattern)
    search_argument, execution_root = _prepare_rg_execution(search_path, policy_root)
    args.append(search_argument)

    return_code, stdout, stderr, timed_out, _elapsed_ms = await _run_rg_scoped(
        args,
        timeout_ms=time_budget_ms,
        execution_root=execution_root,
    )
    if timed_out:
        raise TimeoutError(f"rg search timed out after {time_budget_ms}ms")
    if return_code not in RG_OK_EXIT_CODES and not _is_permission_limited_partial_result(
        return_code,
        stderr,
    ):
        raise RuntimeError(stderr or f"rg search failed with exit code {return_code}")
    match_counts: list[tuple[Path, int]] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        path_text, sep, count_text = line.rpartition(":")
        if not sep:
            continue
        try:
            count = int(count_text.strip())
        except ValueError:
            continue
        if count <= 0:
            continue
        matched_path = _absolute_rg_path(path_text, execution_root)
        if should_exclude(matched_path, exclude_patterns, policy_root=policy_root):
            continue
        match_counts.append((matched_path, count))

    match_counts.sort(key=lambda item: _path_sort_key(str(item[0])))

    results: list[dict[str, Any]] = []
    for matched_path, matched_count in match_counts:
        if len(results) >= max_results:
            break
        try:
            file_size = (await file_service.stat(matched_path))["size"]
        except OSError as exc:
            logger.debug(
                "Unable to stat rg content match %s: %s",
                matched_path,
                type(exc).__name__,
            )
            file_size = 0
        results.append(
            apply_size_fields(
                {
                    "path": str(matched_path),
                    "name": matched_path.name,
                    "matches": matched_count,
                },
                on_disk_bytes=int(file_size),
                normalized_utf8_bytes=int(file_size),
            )
        )

    files_scanned = len(match_counts)
    truncated = len(match_counts) > max_results
    skipped_large_files = 0
    total_found = len(match_counts)
    return results, files_scanned, skipped_large_files, truncated, total_found


async def search_files_rg(
    *,
    file_service: FileService,
    search_path: Path,
    pattern: str | None,
    content_pattern: str | None,
    case_sensitive: bool,
    max_results: int,
    max_file_size: int,
    exclude_patterns: list[str],
    include_all: bool,
    time_budget_ms: int | None = None,
    policy_root: Path | None = None,
    max_depth: int | None = None,
) -> dict[str, Any]:
    started_at = time.perf_counter()

    if not content_pattern:
        files = await rg_list_files(
            file_service,
            search_path=search_path,
            pattern=pattern,
            exclude_patterns=exclude_patterns,
            include_all=include_all,
            time_budget_ms=time_budget_ms,
            verify_is_file=False,
            recursive=True,
            policy_root=policy_root,
            max_depth=max_depth,
        )
        results, files_scanned, truncated, total_found = await _build_name_only_results(
            file_service,
            sorted_files=files,
            max_results=max_results,
        )
        skipped_large_files = 0
    else:
        results, files_scanned, skipped_large_files, truncated, total_found = await _build_content_match_results(
            file_service,
            search_path=search_path,
            pattern=pattern,
            content_pattern=content_pattern,
            case_sensitive=case_sensitive,
            max_results=max_results,
            max_file_size=max_file_size,
            exclude_patterns=exclude_patterns,
            include_all=include_all,
            time_budget_ms=time_budget_ms,
            policy_root=policy_root,
            max_depth=max_depth,
        )

    elapsed_ms = max(0, int((time.perf_counter() - started_at) * 1000))

    return {
        "search_path": str(search_path),
        "pattern": pattern,
        "content_pattern": content_pattern,
        "results": results,
        "total_found": total_found,
        "files_scanned": files_scanned,
        "skipped_large_files": skipped_large_files,
        "truncated": truncated,
        "excluded_patterns": exclude_patterns if exclude_patterns and not include_all else None,
        "progress_heartbeats": [
            {
                "scanned_nodes": int(files_scanned),
                "files_searched": int(files_scanned),
                "elapsed_ms": int(elapsed_ms),
            }
        ],
        "heartbeat_interval_ms": 2500,
        "elapsed_ms": int(elapsed_ms),
    }


async def _context_source_lines(
    file_service: FileService,
    file_path: str,
    cache: dict[str, list[str]],
) -> list[str]:
    if file_path not in cache:
        try:
            content = await file_service.read_text(Path(file_path), encoding="utf-8", errors="ignore")
            cache[file_path] = content.splitlines()
        except (OSError, UnicodeError, ValueError) as error:
            logger.debug("grep context read failed for %s: %s", file_path, error)
            cache[file_path] = []
    return cache[file_path]


def _rg_raw_bytes(value: Any) -> bytes:
    """Decode an rg JSON ``{"text"|"bytes"}`` payload to raw bytes."""
    if not isinstance(value, dict):
        return b""
    text = value.get("text")
    if isinstance(text, str):
        return text.encode("utf-8")
    encoded = value.get("bytes")
    if isinstance(encoded, str):
        try:
            return base64.b64decode(encoded)
        except (binascii.Error, ValueError):
            return encoded.encode("utf-8", errors="replace")
    return b""


def _rg_match_rows(
    data: dict[str, Any],
    *,
    file: str,
    only_matching: bool,
    max_line_chars: int,
) -> list[dict[str, Any]]:
    start_line = to_int(data.get("line_number"), 0, minimum=0)
    lines_bytes = _rg_raw_bytes(data.get("lines"))
    body = lines_bytes[:-1] if lines_bytes.endswith(b"\n") else lines_bytes
    occurrences: list[tuple[int, str]] = []
    if only_matching:
        for submatch in data.get("submatches") or []:
            if not isinstance(submatch, dict):
                continue
            offset = to_int(submatch.get("start"), 0, minimum=0)
            occurrences.append(
                (
                    start_line + lines_bytes[:offset].count(b"\n"),
                    _rg_raw_bytes(submatch.get("match")).decode("utf-8", errors="replace"),
                )
            )
    return grep_match_entries(
        file=file,
        start_line=start_line,
        end_line=start_line + body.count(b"\n"),
        # rg keeps CRLF inside JSON line text; rows use LF like the Python engine.
        text=lines_bytes.decode("utf-8", errors="replace").replace("\r\n", "\n").rstrip("\n"),
        occurrences=occurrences,
        only_matching=only_matching,
        max_line_chars=max_line_chars,
    )


def _build_grep_rg_args(
    *,
    search_path: Path,
    pattern: str,
    case_sensitive: bool,
    recursive: bool,
    max_file_size: int,
    file_types: Any,
    exclude_patterns: list[str],
    include_all: bool,
    search_path_is_dir: bool,
    max_depth: int | None = None,
    fixed_string: bool = False,
    policy_root: Path | None = None,
    search_argument: str | None = None,
    name_pattern: str | None = None,
    multiline: bool = False,
) -> list[str]:
    args: list[str] = [
        "--json",
        "--line-number",
        "--color",
        "never",
        "--hidden",
        "--max-columns",
        str(DEFAULT_GREP_MAX_LINE_CHARS),
        "--max-columns-preview",
        "--max-filesize",
        str(max_file_size),
    ]
    _apply_owned_ignore_policy(args)
    if not case_sensitive:
        args.append("-i")
    if fixed_string:
        args.append("-F")
    if multiline:
        args.extend(["--multiline", "--multiline-dotall"])
    if search_path_is_dir:
        if max_depth is not None:
            args.extend(["--max-depth", str(max_depth)])
        elif not recursive:
            args.extend(["--max-depth", "1"])

    file_type_extensions = parse_file_types(file_types)
    if file_type_extensions:
        for ext in file_type_extensions:
            args.extend(["--glob", f"*.{ext}"])
    elif name_pattern:
        args.extend(["--glob", name_pattern])
    for glob_pattern in build_rg_exclude_globs(exclude_patterns, policy_root=policy_root):
        args.extend(["--glob", glob_pattern])

    _append_explicit_pattern_arg(args, pattern)
    args.append(search_argument if search_argument is not None else str(search_path))
    return args


async def _collect_grep_matches(
    *,
    file_service: FileService,
    events: list[dict[str, Any]],
    before_context: int,
    after_context: int,
    only_matching: bool,
    max_results: int,
    max_line_chars: int,
    result_offset: int = 0,
    result_limit: int | None = None,
) -> tuple[list[dict[str, Any]], int]:
    matches: list[dict[str, Any]] = []
    context_cache: dict[str, list[str]] = {}
    total_matches = 0
    collect_limit = max_results if result_limit is None else max(1, result_limit)
    wants_context = before_context > 0 or after_context > 0

    for event in events:
        if event.get("type") != "match":
            continue
        data = event.get("data", {})
        event_path = extract_event_path(data)
        for entry in _rg_match_rows(
            data,
            file=event_path or "",
            only_matching=only_matching,
            max_line_chars=max_line_chars,
        ):
            total_matches += 1
            if total_matches <= max(0, result_offset) or len(matches) >= collect_limit or not event_path:
                continue
            if wants_context:
                attach_grep_context(
                    entry,
                    await _context_source_lines(file_service, event_path, context_cache),
                    before_context=before_context,
                    after_context=after_context,
                    max_line_chars=max_line_chars,
                )
            matches.append(entry)

    return matches, total_matches


def _collect_grep_file_summary(events: list[dict[str, Any]]) -> tuple[list[str], int]:
    matched_files: list[str] = []
    seen_files: set[str] = set()
    total_matches = 0

    for event in events:
        if event.get("type") != "match":
            continue
        total_matches += 1
        data = event.get("data", {})
        event_path = extract_event_path(data)
        if not event_path or event_path in seen_files:
            continue
        seen_files.add(event_path)
        matched_files.append(event_path)

    matched_files.sort(key=_path_sort_key)
    return matched_files, total_matches


async def grep_rg(
    *,
    file_service: FileService,
    search_path: Path,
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
    time_budget_ms: int | None = None,
    output_mode: str = "matches",
    max_line_chars: int = DEFAULT_GREP_MAX_LINE_CHARS,
    fixed_string: bool = False,
    max_depth: int | None = None,
    policy_root: Path | None = None,
    name_pattern: str | None = None,
    result_offset: int = 0,
    result_limit: int | None = None,
) -> dict[str, Any]:
    search_argument, execution_root = _prepare_rg_execution(search_path, policy_root)
    args = _build_grep_rg_args(
        search_path=search_path,
        pattern=pattern,
        case_sensitive=case_sensitive,
        recursive=recursive,
        max_file_size=max_file_size,
        file_types=file_types,
        exclude_patterns=exclude_patterns,
        include_all=include_all,
        search_path_is_dir=await file_service.is_dir(search_path),
        max_depth=max_depth,
        fixed_string=fixed_string,
        policy_root=policy_root,
        search_argument=search_argument,
        name_pattern=name_pattern,
        multiline=multiline,
    )

    return_code, stdout, stderr, timed_out, elapsed_ms = await _run_rg_scoped(
        args,
        timeout_ms=time_budget_ms,
        execution_root=execution_root,
    )
    diagnostics = _summarize_rg_stderr(stderr)

    # Timeout is a guardrail result, not a backend crash. Even when rg has not
    # produced stdout yet, return an explicit truncated partial result instead
    # of raising into the Python fallback path. Re-scanning the same broad scope
    # after the budget already expired doubles latency and emits noisy warning
    # logs without making the partial-search contract more reliable.
    if (
        return_code not in RG_OK_EXIT_CODES
        and not timed_out
        and not _is_permission_limited_partial_result(return_code, stderr)
    ):
        if _is_rg_regex_parse_error(stderr):
            raise RgRegexParseError(stderr.strip())
        if stderr:
            raise RuntimeError(stderr)
        raise RuntimeError(f"rg grep failed with exit code {return_code}")

    events = _absolutize_rg_events(iter_rg_events(stdout), execution_root)
    events = _filter_rg_events_by_exclude_policy(
        events,
        exclude_patterns=exclude_patterns,
        policy_root=policy_root,
    )
    if name_pattern:
        events = _filter_rg_events_by_name_pattern(
            events,
            name_pattern=name_pattern,
            search_path=search_path,
        )
    if name_pattern and file_types:
        events = _filter_rg_events_by_file_types(events, file_types=file_types)
    if output_mode == "matches":
        events = sorted(events, key=_grep_event_sort_key)
    matched_files, total_matches = _collect_grep_file_summary(events)
    matches: list[dict[str, Any]] = []
    if output_mode == "matches":
        matches, total_matches = await _collect_grep_matches(
            file_service=file_service,
            events=events,
            before_context=before_context,
            after_context=after_context,
            only_matching=only_matching,
            max_results=max_results,
            max_line_chars=max_line_chars,
            result_offset=result_offset,
            result_limit=result_limit,
        )
        matches.sort(key=lambda row: (_path_sort_key(str(row.get("file") or "")), int(row.get("line_number") or 0), str(row.get("content") or "")))
        result_has_more = total_matches > max(0, result_offset) + len(matches)

    files_searched = extract_searched_file_count(events)
    if files_searched is None:
        files_searched = len(matched_files)

    result: dict[str, Any] = {
        "pattern": pattern,
        "path": str(search_path),
        "output_mode": output_mode,
        "files_searched": files_searched,
        "total_matches_seen": total_matches,
        "total_files_seen": files_searched,
        "truncated": ((result_has_more if result_limit is not None else total_matches > max_results) if output_mode == "matches" else False) or timed_out,
        "truncation_reason": "timeout" if timed_out else ("max_results_exceeded" if ((result_has_more if result_limit is not None else total_matches > max_results) and output_mode == "matches") else None),
        "scan_stop_reason": f"time_budget_ms_exceeded({time_budget_ms})" if timed_out and time_budget_ms else ("rg_timeout" if timed_out else None),
        "progress_heartbeats": [
            {
                "scanned_nodes": int(files_searched),
                "files_searched": int(files_searched),
                "elapsed_ms": int(elapsed_ms),
            }
        ],
        "heartbeat_interval_ms": 2500,
        "elapsed_ms": int(elapsed_ms),
    }
    if diagnostics:
        result["diagnostics"] = diagnostics

    if output_mode == "matches" and result_limit is not None:
        result["_result_windowed"] = True
        result["_result_has_more"] = bool(result_has_more)

    if output_mode != "matches":
        result["total_matched_files"] = len(matched_files)

    if output_mode == "matches":
        result["matches"] = matches
        result["match_count"] = len(matches)
    elif output_mode == "files":
        result["files"] = matched_files
        result["file_count"] = len(matched_files)
    else:
        result["match_count"] = total_matches
        result["file_count"] = len(matched_files)

    if exclude_patterns and not include_all:
        result["excluded_patterns"] = exclude_patterns
        result["hint"] = "Use include_all=true to search all files including venv, node_modules, etc."

    return result


__all__ = [
    "RgRegexParseError",
    "grep_rg",
    "search_files_rg",
    "extend_rg_diagnostic_warnings",
]
