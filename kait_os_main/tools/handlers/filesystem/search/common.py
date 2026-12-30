"""
Filesystem search shared helpers.

공통 파라미터/패턴/리밋 보조 함수만 담당한다.
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, cast

from kait_os_main.core.filesystem import (
    ExcludeMatcher,
    build_exclude_matcher,
    is_root_like_path,
    should_exclude,
)
from kait_os_main.core.filesystem.exclude_policy import (
    DEFAULT_BROAD_DISCOVERY_EXCLUDE_PATTERNS,
    DEFAULT_BROAD_DISCOVERY_EXCLUDED_DIRS,
    DEFAULT_BROAD_DISCOVERY_EXCLUDED_GLOBS,
    DEFAULT_BROAD_DISCOVERY_ROOT_QUARANTINE_GLOBS,
)
from kait_os_main.tools.handlers.common.coercion import coerce_int
from kait_os_main.utils.text_truncation import truncate_text_middle

logger = logging.getLogger(__name__)

DEFAULT_EXCLUDE_PATTERNS = list(DEFAULT_BROAD_DISCOVERY_EXCLUDE_PATTERNS)
DEFAULT_EXCLUDE_PATTERN_SET = frozenset(DEFAULT_EXCLUDE_PATTERNS)

DEFAULT_ROOT_QUARANTINE_PATTERN_SET = frozenset(DEFAULT_BROAD_DISCOVERY_ROOT_QUARANTINE_GLOBS)
DEFAULT_WORKSPACE_INDEX_EXCLUDE_PATTERNS = tuple(
    dict.fromkeys(
        (
            *DEFAULT_BROAD_DISCOVERY_EXCLUDED_DIRS,
            ".pytest_*",
            "pytest_temp_*",
            *DEFAULT_BROAD_DISCOVERY_EXCLUDED_GLOBS,
            "twa/app",
            "**/twa/app",
        )
    )
)


class ExcludePatternList(list[str]):
    """List-compatible exclude contract with default-pattern provenance.

    Only default repository-root quarantine patterns are anchored. If a caller
    supplies the same text through custom excludes, that pattern keeps the
    historical anywhere-in-scope meaning instead of inheriting default-only
    anchoring. ``default_patterns`` preserves the ordered default prefix so
    action-specific policy can remove a default occurrence without erasing an
    identical custom occurrence.
    """

    def __init__(
        self,
        values=(),
        *,
        root_quarantine_patterns=(),
        default_patterns=(),
    ) -> None:
        super().__init__(values)
        self.root_quarantine_patterns = frozenset(root_quarantine_patterns)
        self.default_patterns = tuple(default_patterns)



RG_OK_EXIT_CODES = {0, 1}
DEFAULT_GREP_MAX_LINE_CHARS = 500
# Match previews stay small by contract; wider windows belong to file_ops.read.
GREP_MAX_CONTEXT_LINES = 20

_BASE_SEARCH_PRESETS: dict[str, dict[str, int]] = {
    "quick": {
        "max_nodes": 2000,
        "max_total_bytes": 2 * 1024 * 1024,
        "time_budget_ms": 3000,
        "max_results": 150,
        "heartbeat_interval_ms": 2000,
        "max_file_size_bytes": 2 * 1024 * 1024,
    },
    "balanced": {
        "max_nodes": 8000,
        "max_total_bytes": 6 * 1024 * 1024,
        "time_budget_ms": 10000,
        "max_results": 300,
        "heartbeat_interval_ms": 2500,
        "max_file_size_bytes": 10 * 1024 * 1024,
    },
    "deep": {
        "max_nodes": 30000,
        "max_total_bytes": 20 * 1024 * 1024,
        "time_budget_ms": 30000,
        "max_results": 1000,
        "heartbeat_interval_ms": 2500,
        "max_file_size_bytes": 25 * 1024 * 1024,
    },
}

# Per-value env override so a deployment can tune, e.g., deep-scan time budget
# without editing source: KAIT_FS_SEARCH_<PRESET>_<FIELD> (upper-cased), e.g.
# KAIT_FS_SEARCH_DEEP_TIME_BUDGET_MS=45000.
_SEARCH_PRESET_FIELD_ENV_TEMPLATE = "KAIT_FS_SEARCH_{preset}_{field}"


def _apply_search_preset_env_overrides(base: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    resolved: dict[str, dict[str, int]] = {}
    for preset_name, fields in base.items():
        resolved_fields = dict(fields)
        for field_name, default_value in fields.items():
            env_name = _SEARCH_PRESET_FIELD_ENV_TEMPLATE.format(
                preset=preset_name.upper(),
                field=field_name.upper(),
            )
            raw = os.getenv(env_name, "").strip()
            if not raw:
                continue
            try:
                resolved_fields[field_name] = int(raw)
            except (TypeError, ValueError):
                logger.warning("Ignoring invalid %s=%r (expected integer, keeping default %r)", env_name, raw, default_value)
        resolved[preset_name] = resolved_fields
    return resolved


SEARCH_PRESETS: dict[str, dict[str, int]] = _apply_search_preset_env_overrides(_BASE_SEARCH_PRESETS)
SEARCH_PRESET_ALIASES: dict[str, str] = {
    "fast": "quick",
    "default": "balanced",
    "large": "deep",
    "enterprise": "deep",
}
DEFAULT_SEARCH_PRESET = "balanced"
SEARCH_PRESET_ENV = "KAIT_FS_SEARCH_PRESET"


def to_int(value: Any, default: int, *, minimum: int | None = None, maximum: int | None = None) -> int:
    return cast(int, coerce_int(value, default, minimum=minimum, maximum=maximum))


def resolve_default_search_preset() -> str:
    raw_env = os.getenv(SEARCH_PRESET_ENV, "")
    normalized_env = SEARCH_PRESET_ALIASES.get(raw_env.strip().lower(), raw_env.strip().lower())
    if normalized_env in SEARCH_PRESETS:
        return normalized_env
    return DEFAULT_SEARCH_PRESET


def normalize_search_preset(raw_value: Any, *, default: str | None = None) -> str:
    base_default = default or resolve_default_search_preset()
    preset = str(raw_value or base_default).strip().lower()
    preset = SEARCH_PRESET_ALIASES.get(preset, preset)
    if preset not in SEARCH_PRESETS:
        return base_default
    return preset


def preset_limit_defaults(preset: str) -> dict[str, int]:
    normalized = normalize_search_preset(preset)
    profile = SEARCH_PRESETS[normalized]
    return {
        "max_nodes": profile["max_nodes"],
        "max_total_bytes": profile["max_total_bytes"],
        "time_budget_ms": profile["time_budget_ms"],
        "max_results": profile["max_results"],
    }


def preset_default_max_file_size(preset: str, fallback: int) -> int:
    normalized = normalize_search_preset(preset)
    return int(SEARCH_PRESETS[normalized].get("max_file_size_bytes", fallback))


def preset_heartbeat_interval_ms(preset: str, fallback: int = 2500) -> int:
    normalized = normalize_search_preset(preset)
    return int(SEARCH_PRESETS[normalized].get("heartbeat_interval_ms", fallback))


def is_root_search_blocked(
    *,
    search_path: Path,
    allow_root_search: bool,
) -> bool:
    if allow_root_search:
        return False
    return cast(bool, is_root_like_path(str(search_path)))


class ProgressHeartbeat:
    """Emit scan progress snapshots every 2~3 seconds."""

    def __init__(self, *, interval_ms: int = 2500) -> None:
        self.interval_ms = max(2000, min(3000, int(interval_ms)))
        self._started_at = time.perf_counter()
        self._last_emit_elapsed_ms = 0
        self._events: list[dict[str, int]] = []

    def elapsed_ms(self) -> int:
        return max(0, int((time.perf_counter() - self._started_at) * 1000))

    def _append(self, *, scanned_nodes: int, files_searched: int) -> None:
        event = {
            "scanned_nodes": max(0, int(scanned_nodes)),
            "files_searched": max(0, int(files_searched)),
            "elapsed_ms": self.elapsed_ms(),
        }
        if self._events and self._events[-1] == event:
            return
        self._events.append(event)
        self._last_emit_elapsed_ms = event["elapsed_ms"]

    def maybe_emit(self, *, scanned_nodes: int, files_searched: int) -> None:
        current_elapsed = self.elapsed_ms()
        if current_elapsed - self._last_emit_elapsed_ms < self.interval_ms:
            return
        self._append(scanned_nodes=scanned_nodes, files_searched=files_searched)

    def finalize(self, *, scanned_nodes: int, files_searched: int) -> list[dict[str, int]]:
        self._append(scanned_nodes=scanned_nodes, files_searched=files_searched)
        return list(self._events)


def normalize_custom_exclude_patterns(custom_exclude: Any) -> list[str]:
    if isinstance(custom_exclude, str):
        custom = [custom_exclude]
    elif isinstance(custom_exclude, list):
        custom = [str(item) for item in custom_exclude if item is not None]
    else:
        custom = []

    normalized: list[str] = []
    for item in custom:
        cleaned = str(item or "").strip().replace("\\", "/")
        if cleaned:
            normalized.append(cleaned)
    return normalized


def normalize_exclude_patterns(include_all: bool, custom_exclude: Any) -> list[str]:
    if isinstance(custom_exclude, ExcludePatternList):
        return custom_exclude
    custom_patterns = normalize_custom_exclude_patterns(custom_exclude)
    default_patterns = [] if include_all else list(DEFAULT_EXCLUDE_PATTERNS)
    patterns = [*default_patterns, *custom_patterns]
    custom_pattern_set = frozenset(custom_patterns)
    anchored_defaults = (
        DEFAULT_ROOT_QUARANTINE_PATTERN_SET - custom_pattern_set
        if not include_all
        else frozenset()
    )
    return ExcludePatternList(
        patterns,
        root_quarantine_patterns=anchored_defaults,
        default_patterns=default_patterns,
    )


def workspace_index_exclude_patterns(exclude_patterns: list[str]) -> ExcludePatternList:
    """Return the stable structural omission policy for the shared path manifest.

    File globs, hidden policy, file types, and caller custom excludes remain
    query-time filters so names/list/tree/content/regex can reuse one physical
    inventory without broadening their public result semantics.
    """

    if isinstance(exclude_patterns, ExcludePatternList):
        if not exclude_patterns.default_patterns:
            return ExcludePatternList()
        return ExcludePatternList(
            DEFAULT_WORKSPACE_INDEX_EXCLUDE_PATTERNS,
            root_quarantine_patterns=DEFAULT_ROOT_QUARANTINE_PATTERN_SET,
            default_patterns=DEFAULT_WORKSPACE_INDEX_EXCLUDE_PATTERNS,
        )
    return ExcludePatternList(
        exclude_patterns,
        root_quarantine_patterns=getattr(exclude_patterns, "root_quarantine_patterns", frozenset()),
    )


def workspace_index_query_exclude_patterns(
    exclude_patterns: list[str],
    *,
    preserve_root_quarantine: bool = True,
) -> ExcludePatternList:
    """Return only filters not already enforced by the physical manifest.

    The default structural subtree rules are redundant after index build and
    expensive to re-evaluate for every cached entry. Caller-supplied patterns,
    including text identical to a structural default, remain query-time rules.
    Plain lists have no default/custom provenance, so they are preserved.
    """

    if not isinstance(exclude_patterns, ExcludePatternList):
        return ExcludePatternList(
            exclude_patterns,
            root_quarantine_patterns=getattr(exclude_patterns, "root_quarantine_patterns", frozenset()),
        )
    default_patterns = tuple(exclude_patterns.default_patterns)
    if not default_patterns:
        return ExcludePatternList(exclude_patterns)
    default_count = min(len(default_patterns), len(exclude_patterns))
    structural_defaults = frozenset(DEFAULT_WORKSPACE_INDEX_EXCLUDE_PATTERNS)
    anchored_defaults = frozenset(getattr(exclude_patterns, "root_quarantine_patterns", frozenset()))
    filtered: list[str] = []
    filtered_defaults: list[str] = []
    for index, pattern in enumerate(exclude_patterns):
        cleaned = str(pattern or "").strip()
        if not cleaned:
            continue
        is_default = index < default_count
        already_enforced = cleaned in structural_defaults and (
            preserve_root_quarantine or cleaned not in anchored_defaults
        )
        if is_default and already_enforced:
            continue
        filtered.append(cleaned)
        if is_default:
            filtered_defaults.append(cleaned)
    if preserve_root_quarantine:
        return _copy_exclude_pattern_list(
            exclude_patterns,
            filtered,
            default_patterns=filtered_defaults,
        )
    return ExcludePatternList(
        filtered,
        root_quarantine_patterns=(),
        default_patterns=filtered_defaults,
    )


def _copy_exclude_pattern_list(
    source: list[str],
    values,
    *,
    default_patterns,
) -> ExcludePatternList:
    filtered = list(values)
    anchored = getattr(source, "root_quarantine_patterns", frozenset())
    return ExcludePatternList(
        filtered,
        root_quarantine_patterns=(pattern for pattern in anchored if pattern in filtered),
        default_patterns=default_patterns,
    )


def remove_default_grep_log_exclude(exclude_patterns: list[str]) -> list[str]:
    """Remove only the broad-discovery default ``*.log`` from grep.

    Grep historically searches log files without an explicit file type. The
    ordered default prefix distinguishes that default occurrence from an
    identical caller-supplied custom exclude, which must remain effective.
    """

    default_patterns = tuple(getattr(exclude_patterns, "default_patterns", ()))
    if not default_patterns:
        return exclude_patterns

    default_count = min(len(default_patterns), len(exclude_patterns))
    filtered: list[str] = []
    filtered_defaults: list[str] = []
    removed = False
    for index, pattern in enumerate(exclude_patterns):
        cleaned = str(pattern or "").strip()
        is_default = index < default_count
        if is_default and cleaned.lower() == "*.log":
            removed = True
            continue
        filtered.append(cleaned)
        if is_default:
            filtered_defaults.append(cleaned)

    if not removed:
        return exclude_patterns
    return _copy_exclude_pattern_list(
        exclude_patterns,
        filtered,
        default_patterns=filtered_defaults,
    )


def has_custom_exclude_patterns(custom_exclude: Any) -> bool:
    return bool(normalize_custom_exclude_patterns(custom_exclude))


def apply_file_type_exclude_overrides(
    exclude_patterns: list[str],
    file_types: Any,
) -> tuple[list[str], bool]:
    requested_types = {ext.lower() for ext in parse_file_types(file_types)}
    if "log" not in requested_types:
        return exclude_patterns, False

    filtered: list[str] = []
    override_applied = False
    for pattern in exclude_patterns:
        cleaned = str(pattern or "").strip()
        if not cleaned:
            continue

        normalized = cleaned.lower()
        blocks_log = fnmatch.fnmatch("sample.log", normalized) or fnmatch.fnmatch("nested/sample.log", normalized)
        if blocks_log:
            override_applied = True
            continue
        filtered.append(cleaned)

    default_patterns = tuple(getattr(exclude_patterns, "default_patterns", ()))
    filtered_defaults = [
        pattern
        for pattern in default_patterns
        if not (
            fnmatch.fnmatch("sample.log", str(pattern or "").strip().lower())
            or fnmatch.fnmatch("nested/sample.log", str(pattern or "").strip().lower())
        )
    ]
    return (
        _copy_exclude_pattern_list(
            exclude_patterns,
            filtered,
            default_patterns=filtered_defaults,
        ),
        override_applied,
    )


def has_wildcard(pattern: str) -> bool:
    return any(ch in pattern for ch in ("*", "?", "[", "]", "{", "}"))


def _expand_leading_double_star(pattern: str) -> list[str]:
    candidates: list[str] = []
    current = str(pattern or "").strip()
    while current:
        if current not in candidates:
            candidates.append(current)
        if not current.startswith("**/"):
            break
        current = current[3:]
    return candidates


# Directory walks are synchronous work inside `async def` (file_service.is_dir /
# stat are blocking stats), so a broad scan holds the graph worker's event loop
# for its whole duration and inflates every other tool's measured latency on that
# worker. Measured: a 2.0s repo-wide glob produced a single 2036ms loop gap.
#
# The budget is time-based rather than every-N-entries because per-entry cost
# swings by orders of magnitude with directory size and filesystem backend; a
# fixed count that looks fine on a warm cache still held the loop for ~380ms on a
# real walk.
SCAN_YIELD_INTERVAL_MS = to_int(os.getenv("KAIT_FS_SCAN_YIELD_INTERVAL_MS"), 15, minimum=1)


class ScanYielder:
    """Hands the event loop back whenever a scan has held it long enough."""

    __slots__ = ("_interval_seconds", "_resume_after")

    def __init__(self, interval_ms: int | None = None) -> None:
        self._interval_seconds = max(0.001, (interval_ms or SCAN_YIELD_INTERVAL_MS) / 1000.0)
        self._resume_after = time.perf_counter() + self._interval_seconds

    async def maybe_yield(self) -> None:
        if time.perf_counter() < self._resume_after:
            return
        await asyncio.sleep(0)
        self._resume_after = time.perf_counter() + self._interval_seconds


def build_rg_exclude_globs(
    exclude_patterns: list[str],
    *,
    policy_root: Path | None = None,
) -> list[str]:
    globs: list[str] = []
    seen: set[str] = set()
    root_quarantine_patterns = getattr(exclude_patterns, "root_quarantine_patterns", frozenset())

    for pattern in exclude_patterns:
        normalized = str(pattern or "").strip().replace("\\", "/").strip("/")
        if not normalized:
            continue

        if normalized in root_quarantine_patterns:
            if policy_root is None:
                continue
            # rg directory-name globs are any-depth even when cwd is policy_root.
            # Keep only the path-shaped selector and enforce exact root authority
            # with the shared absolute-path post-filter in rg_backend.
            candidates = [f"!{normalized}"]
        elif has_wildcard(normalized):
            candidates = []
            for wildcard_pattern in _expand_leading_double_star(normalized):
                candidates.append(f"!{wildcard_pattern}")
                if not wildcard_pattern.startswith("**/"):
                    candidates.append(f"!**/{wildcard_pattern}")
                if wildcard_pattern.endswith("/**"):
                    base_pattern = wildcard_pattern[:-3].rstrip("/")
                    if base_pattern:
                        candidates.append(f"!{base_pattern}")
                        if not base_pattern.startswith("**/"):
                            candidates.append(f"!**/{base_pattern}")
        else:
            candidates = [
                f"!{normalized}",
                f"!{normalized}/**",
                f"!**/{normalized}",
                f"!**/{normalized}/**",
            ]

        for glob_pattern in candidates:
            if glob_pattern in seen:
                continue
            seen.add(glob_pattern)
            globs.append(glob_pattern)

    return globs


_MAX_GLOB_BRACE_EXPANSIONS = 32


def _find_first_brace_group(pattern: str) -> tuple[int, int] | None:
    bracket_depth = 0
    brace_depth = 0
    brace_start: int | None = None
    escaped = False

    for index, char in enumerate(pattern):
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == "[":
            bracket_depth += 1
            continue
        if char == "]" and bracket_depth > 0:
            bracket_depth -= 1
            continue
        if bracket_depth > 0:
            continue
        if char == "{":
            if brace_depth == 0:
                brace_start = index
            brace_depth += 1
            continue
        if char == "}" and brace_depth > 0:
            brace_depth -= 1
            if brace_depth == 0 and brace_start is not None:
                return brace_start, index
    return None


def _split_brace_options(body: str) -> list[str]:
    if "," not in body:
        return []

    options: list[str] = []
    current: list[str] = []
    bracket_depth = 0
    brace_depth = 0
    escaped = False

    for char in body:
        if escaped:
            current.append(char)
            escaped = False
            continue
        if char == "\\":
            current.append(char)
            escaped = True
            continue
        if char == "[":
            bracket_depth += 1
            current.append(char)
            continue
        if char == "]" and bracket_depth > 0:
            bracket_depth -= 1
            current.append(char)
            continue
        if bracket_depth == 0:
            if char == "{":
                brace_depth += 1
                current.append(char)
                continue
            if char == "}" and brace_depth > 0:
                brace_depth -= 1
                current.append(char)
                continue
            if char == "," and brace_depth == 0:
                option = "".join(current)
                if not option:
                    return []
                options.append(option)
                current = []
                continue
        current.append(char)

    option = "".join(current)
    if not option:
        return []
    options.append(option)
    return options


def expand_glob_braces(pattern: str) -> list[str]:
    raw_pattern = str(pattern or "")

    def _expand(candidate: str) -> list[str]:
        group = _find_first_brace_group(candidate)
        if group is None:
            return [candidate]

        start, end = group
        options = _split_brace_options(candidate[start + 1 : end])
        if len(options) <= 1:
            return [candidate]

        prefix = candidate[:start]
        suffix = candidate[end + 1 :]
        expanded: list[str] = []
        for option in options:
            expanded.extend(_expand(f"{prefix}{option}{suffix}"))
            if len(expanded) > _MAX_GLOB_BRACE_EXPANSIONS:
                return [raw_pattern]
        return expanded

    expanded = _expand(raw_pattern)
    unique: list[str] = []
    seen: set[str] = set()
    for candidate in expanded:
        if candidate in seen:
            continue
        seen.add(candidate)
        unique.append(candidate)
    return unique or [raw_pattern]


def matches_name_pattern(candidate: Path, *, search_root: Path, pattern: str | None) -> bool:
    """Filename prefilter shared by every search backend.

    The glob matches the basename or the path relative to ``search_root``, and
    ``{a,b}`` alternatives expand the same way the glob tool expands them.
    """
    raw_pattern = str(pattern or "").strip().replace("\\", "/")
    if not raw_pattern:
        return True
    try:
        relative = candidate.relative_to(search_root).as_posix()
    except (OSError, RuntimeError, ValueError):
        relative = candidate.as_posix()
    for option in expand_glob_braces(raw_pattern):
        if fnmatch.fnmatch(candidate.name, option) or fnmatch.fnmatch(relative, option):
            return True
        # In rg, a leading **/ also matches zero directories. fnmatch alone
        # drops those already-admitted top-level matches in the post-filter.
        if option.startswith('**/') and fnmatch.fnmatch(relative, option[3:]):
            return True
    return False


def parse_file_types(file_types: Any) -> list[str]:
    if not file_types:
        return []

    if isinstance(file_types, str):
        items = re.split(r"[,\s]+", file_types.strip())
    elif isinstance(file_types, list):
        items = [str(item) for item in file_types]
    else:
        items = [str(file_types)]

    exts: list[str] = []
    for item in items:
        ext = item.strip().lstrip(".")
        if ext:
            exts.append(ext)
    return exts


def extract_event_path(data: dict[str, Any]) -> str | None:
    path_value = data.get("path")
    if isinstance(path_value, dict):
        text_path = path_value.get("text")
        if isinstance(text_path, str):
            return text_path
        bytes_path = path_value.get("bytes")
        if isinstance(bytes_path, str):
            return bytes_path
    elif isinstance(path_value, str):
        return path_value
    return None


def iter_rg_events(stdout: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            logger.debug("Failed to parse ripgrep JSON line: %s", raw_line[:200])
            continue
        if isinstance(parsed, dict):
            events.append(parsed)
    return events


def extract_summary_searches(events: list[dict[str, Any]]) -> int | None:
    for event in events:
        if event.get("type") != "summary":
            continue
        stats = event.get("data", {}).get("stats", {})
        searches = stats.get("searches")
        try:
            return int(searches)
        except Exception:
            return None
    return None


def extract_searched_file_count(events: list[dict[str, Any]]) -> int | None:
    """Count actual ripgrep file-path events instead of summary.searches.

    ripgrep's summary `stats.searches` is not a stable proxy for searched files and
    can under-report wide scans. Prefer path-bearing begin events, then fall back to
    any unique path-bearing events if begin is unavailable.
    """

    begin_paths: set[str] = set()
    event_paths: set[str] = set()

    for event in events:
        data = event.get("data")
        if not isinstance(data, dict):
            continue
        event_path = extract_event_path(data)
        if not event_path:
            continue
        event_paths.add(event_path)
        if event.get("type") == "begin":
            begin_paths.add(event_path)

    if begin_paths:
        return len(begin_paths)
    if event_paths:
        return len(event_paths)
    return extract_summary_searches(events)


def is_rg_available() -> bool:
    return shutil.which("rg") is not None


def estimate_output_bytes(item: Any) -> int:
    if item is None:
        return 0
    if isinstance(item, (bytes, bytearray)):
        return len(item)
    return len(str(item).encode("utf-8", errors="ignore"))


def truncate_line_preview(text: str, *, max_chars: int = DEFAULT_GREP_MAX_LINE_CHARS) -> str:
    value = str(text or "").rstrip("\n")
    if max_chars <= 0 or len(value) <= max_chars:
        return value
    return truncate_text_middle(value, max_chars=max_chars)


def grep_match_entries(
    *,
    file: str,
    start_line: int,
    end_line: int,
    text: str,
    occurrences: list[tuple[int, str]],
    only_matching: bool,
    max_line_chars: int,
) -> list[dict[str, Any]]:
    """Shape one match group (a line, or a multiline span) into result rows.

    ``only_matching`` yields one row per matched substring, like ``rg -o``; otherwise
    the group is one row whose content is the matching line(s).
    """
    if only_matching:
        return [
            {"file": file, "line_number": line, "content": truncate_line_preview(value, max_chars=max_line_chars)}
            for line, value in occurrences
        ]
    entry: dict[str, Any] = {
        "file": file,
        "line_number": start_line,
        "content": truncate_line_preview(text, max_chars=max_line_chars),
    }
    if end_line > start_line:
        entry["end_line_number"] = end_line
    return [entry]


def attach_grep_context(
    entry: dict[str, Any],
    lines: list[str],
    *,
    before_context: int,
    after_context: int,
    max_line_chars: int,
) -> None:
    """Attach up to ``before_context``/``after_context`` surrounding lines to one row."""
    start_line = int(entry.get("line_number") or 0)
    if not lines or start_line <= 0:
        entry["context_before"] = []
        entry["context_after"] = []
        return
    end_line = int(entry.get("end_line_number") or start_line)
    before_start = max(0, start_line - before_context - 1)
    after_end = min(len(lines), end_line + after_context)
    entry["context_before"] = [
        {"line_number": idx + 1, "content": truncate_line_preview(lines[idx], max_chars=max_line_chars)}
        for idx in range(before_start, start_line - 1)
    ]
    entry["context_after"] = [
        {"line_number": idx + 1, "content": truncate_line_preview(lines[idx], max_chars=max_line_chars)}
        for idx in range(min(len(lines), end_line), after_end)
    ]


def trim_collection_with_guard(items: list[dict[str, Any]], guard) -> tuple[list[dict[str, Any]], bool]:
    """Trim collection under common max_nodes/max_total_bytes/max_results/time limits."""
    trimmed: list[dict[str, Any]] = []
    was_truncated = False

    for item in items:
        if not guard.can_continue():
            was_truncated = True
            break

        item_bytes = estimate_output_bytes(item)
        if not guard.try_consume(add_nodes=1, add_bytes=item_bytes, add_results=1):
            was_truncated = True
            break

        trimmed.append(item)

    if len(trimmed) < len(items):
        was_truncated = True

    return trimmed, was_truncated


__all__ = [
    "DEFAULT_GREP_MAX_LINE_CHARS",
    "DEFAULT_SEARCH_PRESET",
    "DEFAULT_WORKSPACE_INDEX_EXCLUDE_PATTERNS",
    "GREP_MAX_CONTEXT_LINES",

    "ExcludePatternList",
    "ProgressHeartbeat",
    "RG_OK_EXIT_CODES",
    "SEARCH_PRESETS",
    "apply_file_type_exclude_overrides",
    "attach_grep_context",
    "build_rg_exclude_globs",
    "expand_glob_braces",
    "extract_event_path",
    "extract_searched_file_count",
    "extract_summary_searches",
    "grep_match_entries",
    "is_root_search_blocked",
    "is_rg_available",
    "has_custom_exclude_patterns",
    "normalize_custom_exclude_patterns",
    "normalize_exclude_patterns",
    "remove_default_grep_log_exclude",
    "normalize_search_preset",
    "matches_name_pattern",
    "parse_file_types",
    "preset_default_max_file_size",
    "preset_heartbeat_interval_ms",
    "preset_limit_defaults",
    "ExcludeMatcher",
    "ScanYielder",
    "build_exclude_matcher",
    "should_exclude",
    "to_int",
    "trim_collection_with_guard",
    "workspace_index_query_exclude_patterns",
    "workspace_index_exclude_patterns",
    "truncate_line_preview",
    "iter_rg_events",
]
