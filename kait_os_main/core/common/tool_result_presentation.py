"""Public tool-result presentation helpers.

This module owns raw tool-result cleanup and model-facing result-card rendering
that are independent of any one tool family. Handler-specific modules may wrap
these helpers, but the recursion contract stays here so public/model result
surfaces do not drift.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from kait_os_main.core.common.tool_result_literal_values import (
    browser_evaluate_literal_mapping,
    is_browser_evaluate_result_envelope,
)
from kait_os_main.utils.text_truncation import format_omitted_chars_marker, truncate_text_middle


Path = tuple[str, ...]
PUBLIC_LITERAL_VALUE_PATHS: tuple[Path, ...] = (("result", "payload", "result"),)

TOOL_RESULT_FORMAT_JSON = "json"
TOOL_RESULT_FORMAT_DEBUG_JSON = "debug_json"
TOOL_RESULT_FORMAT_COMPACT_CARD = "compact_card"
TOOL_RESULT_PROJECTION_FORMATS = frozenset(
    {TOOL_RESULT_FORMAT_JSON, TOOL_RESULT_FORMAT_DEBUG_JSON, TOOL_RESULT_FORMAT_COMPACT_CARD}
)
DEFAULT_TOOL_RESULT_PROJECTION_FORMAT = TOOL_RESULT_FORMAT_COMPACT_CARD
COMPACT_CARD_OPT_IN_TOOL_NAMES = frozenset({"discovery", "file_ops", "shell", "plan", "ai_network"})

_COMPACT_CARD_DEBUG_KEYS = frozenset(
    {
        "_t",
        "_meta",
        "_ui_meta",
        "logs_meta",
        "meta",
        "metadata",
        "trace",
        "trace_id",
        "duration_ms",
        "raw",
        "raw_result",
        "debug",
        "debug_json",
        "tool_result_budget",
    }
)
_COMPACT_CARD_ACTION_KEYS = ("action", "fn", "kind", "mode", "operation")
_COMPACT_CARD_ROW_PATHS: tuple[Path, ...] = (
    ("matches",),
    ("items",),
    ("results",),
    ("files",),
    ("directories",),
    ("children",),
    ("preview_items",),
    ("steps",),
    ("todos",),
    ("tool_uses",),
    ("segments",),
    ("assets",),
    ("failures",),
    ("sources",),
    ("citations",),
    ("refs",),
    ("data", "matches"),
    ("data", "items"),
    ("data", "results"),
    ("data", "images"),
    ("data", "files"),
    ("data", "directories"),
    ("data", "tree", "children"),
    ("data", "children"),
    ("data", "preview_items"),
    ("data", "steps"),
    ("data", "todos"),
    ("data", "segments"),
    ("data", "assets"),
    ("data", "failures"),
    ("data", "sources"),
    ("data", "citations"),
    ("result", "matches"),
    ("result", "items"),
    ("result", "results"),
    ("result", "images"),
    ("result", "files"),
    ("result", "directories"),
    ("result", "tree", "children"),
    ("result", "children"),
    ("result", "preview_items"),
    ("result", "segments"),
    ("result", "assets"),
    ("result", "failures"),
    ("result", "sources"),
    ("result", "citations"),
    ("payload", "items"),
    ("payload", "results"),
    ("payload", "images"),
    ("payload", "tree", "children"),
    ("payload", "children"),
    ("payload", "preview_items"),
    ("payload", "segments"),
    ("payload", "assets"),
    ("payload", "failures"),
    ("payload", "sources"),
    ("payload", "citations"),
    ("plan", "steps"),
    ("plan", "todos"),
    ("goal", "steps"),
    ("goal", "todos"),
)
_COMPACT_CARD_DETAIL_SOURCE_KEYS = (
    "data",
    "result",
    "payload",
    "snapshot",
    "calculation",
    "details",
)
_COMPACT_CARD_DETAIL_KEYS = (
    "summary",
    "message",
    "error",
    "error_message",
    "hint",
    "ticket_id",
    "status",
    "result_policy",
    "event_type",
    "target_ai_id",
    "path",
    "logical_path",
    "cwd",
    "destination",
    "stdout_tail",
    "stderr_tail",
    "stdout",
    "stderr",
    "content",
    "text",
    "snippet",
    "read",
    "output_preview",
    "value",
    "answer",
    "result",
    "expression",
    "timezone",
    "iso",
    "date",
    "time",
)
_COMPACT_CARD_INFORMATION_DETAIL_KEYS = (
    "content",
    "text",
    "snippet",
    "read",
    "output_preview",
    "stdout_tail",
    "stderr_tail",
    "stdout",
    "stderr",
    "asset",
    "analysis",
    "materialized",
    "provision",
    "metadata",
    "task",
    "primary_output",
    "result_payload",
)
_COMPACT_CARD_ENVELOPE_KEYS = ("result", "data", "payload", "delivery", "document", "task", "result_payload", "primary_output", "snapshot", "calculation", "details")
_COMPACT_CARD_ROW_KEY_PRIORITY = (
    "path",
    "logical_path",
    "file",
    "name",
    "line_number",
    "line",
    "status",
    "action",
    "kind",
    "type",
    "text",
    "content",
    "snippet",
    "title",
    "url",
    "domain",
    "image_url",
    "source_url",
    "thumbnail_url",
    "canonical_url",
    "uri",
    "workspace_path",
    "bytes_copied",
    "overwritten",
    "mime_type",
    "filename",
    "asset_kind",
    "task_id",
    "video_url",
    "audio_url",
    "file_url",
    "modality",
    "ref_id",
    "summary",
    "message",
    "error",
    "score",
)
_COMPACT_CARD_MEDIA_PART_TYPES = frozenset(
    {
        "image_url",
        "image",
        "audio",
        "video",
        "file",
        "inline_data",
        "input_image",
        "input_file",
    }
)
_COMPACT_CARD_SCALAR_MAX_CHARS = 8000
# Match common shell/exec presentation practice more closely: keep roughly a
# 10k-token model-visible window instead of an 8-12k character window.  We use
# a conservative 4 chars/token approximation because this layer does not own a
# provider tokenizer.  Tool handlers still own lossless recovery refs/artifacts.
_COMPACT_CARD_TEXT_MAX_CHARS = 40_000
_COMPACT_CARD_FAST_SCALAR_MAX_FIELDS = 16
_COMPACT_CARD_FAST_SCALAR_MAX_CHARS = 2048
_COMPACT_CARD_FAST_SCALAR_SKIP_KEYS = frozenset(
    {
        "success",
        "ok",
        "status",
        "summary",
        "message",
        "action",
        "fn",
        "kind",
        "mode",
        "operation",
    }
)
_COMPACT_CARD_FAST_SCALAR_DETAIL_PRIORITY = (
    "content",
    "text",
    "snippet",
    "stdout_tail",
    "stderr_tail",
    "stdout",
    "stderr",
    "value",
    "answer",
    "score",
    "count",
    "total",
    "index",
    "id",
    "name",
    "path",
)
_COMPACT_CARD_FAST_SCALAR_SKIP_KEY_STRINGS = frozenset(str(key) for key in _COMPACT_CARD_FAST_SCALAR_SKIP_KEYS)





def literal_value_preserve_paths(value: Any) -> tuple[Path, ...]:
    """Return public result paths whose value is literal payload data, not envelope metadata."""

    if not isinstance(value, dict):
        return ()
    result = value.get("result")
    if not isinstance(result, dict):
        return ()
    payload = result.get("payload")
    if not isinstance(payload, dict) or "result" not in payload:
        return ()
    return PUBLIC_LITERAL_VALUE_PATHS



def _normalize_preserve_paths(preserve_paths: Iterable[Path] | None) -> frozenset[Path]:
    return frozenset(tuple(str(part) for part in path) for path in (preserve_paths or ()))



def _is_under_preserve_path(path: Path, preserve_paths: frozenset[Path]) -> bool:
    if not preserve_paths:
        return False
    return any(path[: len(preserved)] == preserved for preserved in preserve_paths)



def _prune_null_values_normalized(
    value: Any,
    *,
    preserve_paths: frozenset[Path],
    path: Path,
) -> Any:
    if _is_under_preserve_path(path, preserve_paths):
        return value

    if isinstance(value, dict):
        changed = False
        pruned_items: list[tuple[Any, Any]] = []
        for key, item in value.items():
            if item is None and not _is_under_preserve_path((*path, str(key)), preserve_paths):
                changed = True
                continue
            pruned_item = _prune_null_values_normalized(
                item,
                preserve_paths=preserve_paths,
                path=(*path, str(key)),
            )
            if pruned_item is not item:
                changed = True
            pruned_items.append((key, pruned_item))
        if not changed:
            return value
        return {key: item for key, item in pruned_items}

    if isinstance(value, list):
        changed = False
        pruned_items: list[Any] = []
        for index, item in enumerate(value):
            pruned_item = _prune_null_values_normalized(
                item,
                preserve_paths=preserve_paths,
                path=(*path, str(index)),
            )
            if pruned_item is not item:
                changed = True
            pruned_items.append(pruned_item)
        return pruned_items if changed else value

    return value



def prune_null_values(
    value: Any,
    *,
    preserve_paths: Iterable[Path] | None = None,
    _path: Path = (),
) -> Any:
    """Remove absent optional fields from public tool-result payloads.

    The hot recursion path calls this for every tool result. Normalize preserve
    paths once per public call and keep already-clean dict/list objects by
    identity, instead of rebuilding equivalent structures on every traversal.
    """

    normalized_preserve_paths = _normalize_preserve_paths(preserve_paths)
    return _prune_null_values_normalized(
        value,
        preserve_paths=normalized_preserve_paths,
        path=_path,
    )



def normalize_tool_result_projection_format(
    value: Any,
    *,
    default: str = DEFAULT_TOOL_RESULT_PROJECTION_FORMAT,
) -> str:
    """Normalize a model-facing tool-result projection format selector."""

    normalized_default = default if default in TOOL_RESULT_PROJECTION_FORMATS else DEFAULT_TOOL_RESULT_PROJECTION_FORMAT
    if value in (None, ""):
        return normalized_default
    if isinstance(value, bool):
        return TOOL_RESULT_FORMAT_COMPACT_CARD if value else TOOL_RESULT_FORMAT_JSON
    text = str(value).strip().lower().replace("-", "_")
    aliases = {
        "default": normalized_default,
        "auto": normalized_default,
        "0": TOOL_RESULT_FORMAT_JSON,
        "false": TOOL_RESULT_FORMAT_JSON,
        "no": TOOL_RESULT_FORMAT_JSON,
        "none": TOOL_RESULT_FORMAT_JSON,
        "off": TOOL_RESULT_FORMAT_JSON,
        "disable": TOOL_RESULT_FORMAT_JSON,
        "disabled": TOOL_RESULT_FORMAT_JSON,
        "raw": TOOL_RESULT_FORMAT_JSON,
        "structured": TOOL_RESULT_FORMAT_JSON,
        "safe_json": TOOL_RESULT_FORMAT_JSON,
        "raw_json": TOOL_RESULT_FORMAT_JSON,
        "debug": TOOL_RESULT_FORMAT_DEBUG_JSON,
        "debugjson": TOOL_RESULT_FORMAT_DEBUG_JSON,
        "compact": TOOL_RESULT_FORMAT_COMPACT_CARD,
        "card": TOOL_RESULT_FORMAT_COMPACT_CARD,
        "result_card": TOOL_RESULT_FORMAT_COMPACT_CARD,
        "compact_result_card": TOOL_RESULT_FORMAT_COMPACT_CARD,
    }
    if text in TOOL_RESULT_PROJECTION_FORMATS:
        return text
    return aliases.get(text, normalized_default)



def _normalize_tool_name(tool_name: Any) -> str:
    return str(tool_name or "").strip().lower()



def _extract_projection_format_from_config(config: Mapping[str, Any]) -> Any:
    for key in (
        "tool_result_projection_format",
        "model_tool_result_projection_format",
        "model_result_format",
        "tool_result_format",
    ):
        if key in config:
            return config.get(key)

    nested = config.get("tool_result_projection")
    if isinstance(nested, Mapping):
        for key in ("format", "model_format", "projection_format", "default_format"):
            if key in nested:
                return nested.get(key)
    return None



def _configured_compact_card_tools(config: Mapping[str, Any]) -> set[str]:
    candidates: list[Any] = []
    for key in ("compact_tool_result_tools", "compact_card_tools", "tool_result_compact_card_tools"):
        if key in config:
            candidates.append(config.get(key))
    nested = config.get("tool_result_projection")
    if isinstance(nested, Mapping):
        for key in ("compact_tools", "compact_card_tools", "opt_in_tools"):
            if key in nested:
                candidates.append(nested.get(key))

    tools: set[str] = set()
    for candidate in candidates:
        if isinstance(candidate, str):
            tools.update(part.strip().lower() for part in candidate.split(",") if part.strip())
            continue
        if isinstance(candidate, Sequence) and not isinstance(candidate, (str, bytes, bytearray)):
            tools.update(str(item or "").strip().lower() for item in candidate if str(item or "").strip())
    return tools



def resolve_tool_result_projection_format(
    config: Mapping[str, Any] | None,
    *,
    tool_name: Any = None,
    default: str = DEFAULT_TOOL_RESULT_PROJECTION_FORMAT,
) -> str:
    """Resolve the model-facing result projection format for one tool result.

    Raw transport/storage stays JSON regardless of this selector. The selector
    only controls the provider-history payload appended for the model.
    """

    config_map = config if isinstance(config, Mapping) else {}
    explicit_format = _extract_projection_format_from_config(config_map)
    if explicit_format not in (None, ""):
        return normalize_tool_result_projection_format(explicit_format, default=default)

    normalized_tool = _normalize_tool_name(tool_name)
    compact_tools = COMPACT_CARD_OPT_IN_TOOL_NAMES | _configured_compact_card_tools(config_map)
    if normalized_tool in compact_tools:
        return TOOL_RESULT_FORMAT_COMPACT_CARD
    return normalize_tool_result_projection_format(default, default=DEFAULT_TOOL_RESULT_PROJECTION_FORMAT)



def _compact_card_is_text_part(value: Any) -> bool:
    return isinstance(value, dict) and value.get("type") == "text" and isinstance(value.get("text"), str)



def _compact_card_is_media_part(value: Any) -> bool:
    return isinstance(value, dict) and str(value.get("type") or "").strip().lower() in _COMPACT_CARD_MEDIA_PART_TYPES



def _compact_card_is_content_part(value: Any) -> bool:
    return _compact_card_is_text_part(value) or _compact_card_is_media_part(value)



def _compact_card_has_media_parts(value: Any) -> bool:
    return isinstance(value, list) and any(_compact_card_is_media_part(item) for item in value)



def _looks_like_delegation_answer_envelope(value: Any) -> bool:
    """Return true for worker/delegation envelopes whose answer body is the result."""

    if not isinstance(value, dict):
        return False
    if "final_output" in value or "output_text" in value:
        return True
    return False



def _compact_card_single_line(value: Any, *, max_chars: int | None = None) -> str:
    # Compact-card is a provider-visible presentation layer, not the lossless
    # result owner.  Tool-specific contracts own recovery refs/cursors/artifacts;
    # this layer must stay bounded so a large shell tail or file body cannot be
    # replayed into the next model request and overflow the context window.
    limit = _COMPACT_CARD_SCALAR_MAX_CHARS if max_chars is None else max_chars
    if isinstance(value, str):
        text = value.replace("\r\n", "\n").replace("\r", "\n")
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, int | float):
        text = str(value)
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, sort_keys=True)
        except TypeError:
            text = str(value)
    if isinstance(limit, int) and limit > 0 and len(text) > limit:
        return truncate_text_middle(text, max_chars=limit)
    return text


def _compact_card_get_path(value: Any, path: Path) -> Any:
    current = value
    for part in path:
        if not isinstance(current, Mapping):
            return None
        current = current.get(part)
    return current



def _compact_card_coerce_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}



def _compact_card_title(tool_name: Any, source: Mapping[str, Any], tool_args: Any) -> str:
    normalized_tool = str(tool_name or source.get("tool_name") or source.get("name") or "tool_result").strip()
    if not normalized_tool:
        normalized_tool = "tool_result"
    action = ""
    for key in _COMPACT_CARD_ACTION_KEYS:
        raw_action = source.get(key)
        if raw_action not in (None, "") and not isinstance(raw_action, (Mapping, list, tuple)):
            action = str(raw_action).strip()
            break
    if not action and isinstance(tool_args, Mapping):
        for key in _COMPACT_CARD_ACTION_KEYS:
            raw_action = tool_args.get(key)
            if raw_action not in (None, "") and not isinstance(raw_action, (Mapping, list, tuple)):
                action = str(raw_action).strip()
                break
    if action and action.lower() not in normalized_tool.lower().split("."):
        return f"{normalized_tool}.{action}"
    return normalized_tool



def _compact_card_status(source: Mapping[str, Any]) -> str:
    for key in ("success", "ok"):
        if key in source:
            return "OK" if bool(source.get(key)) else "ERR"
    status = str(source.get("status") or "").strip().lower()
    if status in {"error", "failed", "failure", "cancelled", "timeout"}:
        return "ERR"
    if status in {"partial", "partial_success", "warning", "warn", "interrupted"}:
        return "WARN"
    return "OK"



def _compact_card_row_count(value: Any) -> int | None:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return len(value)
    return None



def _compact_card_plural(count: Any, noun: str) -> str | None:
    if isinstance(count, bool):
        return None
    if not isinstance(count, int | float):
        return None
    count_text = str(int(count)) if isinstance(count, float) and count.is_integer() else str(count)
    return f"{count_text} {noun}"



def _compact_card_find_rows(source: Any) -> tuple[str, Sequence[Any]] | None:
    for path in _COMPACT_CARD_ROW_PATHS:
        rows = _compact_card_get_path(source, path)
        if isinstance(rows, Sequence) and not isinstance(rows, (str, bytes, bytearray)):
            return path[-1], rows
    if isinstance(source, Sequence) and not isinstance(source, (str, bytes, bytearray)):
        return "items", source
    return None



def _compact_card_find_row_groups(source: Any) -> list[tuple[str, Sequence[Any]]]:
    groups: list[tuple[str, Sequence[Any]]] = []
    seen: set[int] = set()
    for path in _COMPACT_CARD_ROW_PATHS:
        rows = _compact_card_get_path(source, path)
        if isinstance(rows, Sequence) and not isinstance(rows, str | bytes):
            marker = id(rows)
            if marker in seen:
                continue
            seen.add(marker)
            groups.append((path[-1], rows))
    return groups


_COMPACT_CARD_PATH_KEYS = frozenset({"path", "file", "logical_path", "workspace_path"})
_COMPACT_CARD_MIN_BASE_CHARS = 12


def _compact_card_path_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if "/" not in text and "\\" not in text:
        return None
    return text


def _compact_card_norm_path(value: Any) -> str | None:
    text = _compact_card_path_text(value)
    if text is None:
        return None
    return text.replace("\\", "/").rstrip("/") or text.replace("\\", "/")


def _compact_card_path_startswith(path_value: Any, base_value: Any) -> bool:
    path = _compact_card_norm_path(path_value)
    base = _compact_card_norm_path(base_value)
    if not path or not base or len(base) < _COMPACT_CARD_MIN_BASE_CHARS:
        return False
    return path == base or path.startswith(base + "/")


def _compact_card_relative_path(path_value: Any, base_value: Any) -> str | None:
    if not _compact_card_path_startswith(path_value, base_value):
        return None
    path_text = _compact_card_path_text(path_value)
    path_norm = _compact_card_norm_path(path_value)
    base_norm = _compact_card_norm_path(base_value)
    if not path_text or not path_norm or not base_norm:
        return None
    rel_norm = path_norm[len(base_norm):].lstrip("/") or "."
    separator = "\\" if "\\" in path_text and "/" not in path_text else "/"
    return rel_norm.replace("/", separator)


def _compact_card_dirname_norm(path_value: Any) -> str | None:
    path_norm = _compact_card_norm_path(path_value)
    if not path_norm or "/" not in path_norm:
        return None
    return path_norm.rsplit("/", 1)[0]


def _compact_card_collect_row_paths(row_groups: list[tuple[str, Sequence[Any]]]) -> list[str]:
    paths: list[str] = []
    for _, rows in row_groups:
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            for key in _COMPACT_CARD_PATH_KEYS:
                text = _compact_card_path_text(row.get(key))
                if text:
                    paths.append(text)
                    break
    return paths


def _compact_card_walk_mappings(source: Any, *, limit: int = 24) -> list[Mapping[str, Any]]:
    if not isinstance(source, Mapping):
        return []
    mappings: list[Mapping[str, Any]] = []
    pending: list[Mapping[str, Any]] = [source]
    seen: set[int] = set()
    while pending and len(mappings) < limit:
        current = pending.pop(0)
        current_id = id(current)
        if current_id in seen:
            continue
        seen.add(current_id)
        mappings.append(current)
        for value in current.values():
            if isinstance(value, Mapping):
                pending.append(value)
    return mappings


def _compact_card_candidate_bases(source: Mapping[str, Any]) -> list[str]:
    bases: list[str] = []
    seen: set[str] = set()
    for mapping in _compact_card_walk_mappings(source):
        for key in ("base_path", "scan_scope", "cwd", "path"):
            text = _compact_card_path_text(mapping.get(key))
            norm = _compact_card_norm_path(text)
            if text and norm and len(norm) >= _COMPACT_CARD_MIN_BASE_CHARS and norm not in seen:
                bases.append(text.rstrip("/\\"))
                seen.add(norm)
    bases.sort(key=lambda item: len(_compact_card_norm_path(item) or ""), reverse=True)
    return bases


def _compact_card_common_base(paths: list[str]) -> str | None:
    dir_norms = [_compact_card_dirname_norm(path) for path in paths]
    dir_norms = [item for item in dir_norms if item]
    if len(dir_norms) < 2:
        return None
    split_dirs = [item.split("/") for item in dir_norms]
    common: list[str] = []
    for parts in zip(*split_dirs):
        if len(set(parts)) != 1:
            break
        common.append(parts[0])
    if not common:
        return None
    common_norm = "/".join(common).rstrip("/")
    if len(common_norm) < _COMPACT_CARD_MIN_BASE_CHARS:
        return None
    first = paths[0]
    separator = "\\" if "\\" in first and "/" not in first else "/"
    return common_norm.replace("/", separator)


def _compact_card_paths_are_reusable_vfs_handles(
    *,
    tool_name: Any,
    source: Mapping[str, Any],
    tool_args: Any,
) -> bool:
    """Keep canonical Corpus VFS paths intact in model-facing result rows.

    Corpus search/list rows are commonly copied verbatim into a later read/move/
    patch call.  Turning ``/memory/...`` into a display-relative filename makes
    the compact card look tidy but changes the callable handle's meaning.
    """

    normalized_tool = _normalize_tool_name(tool_name)
    if normalized_tool != "corpus":
        return False
    raw_action = source.get("action") or source.get("operation")
    if raw_action in (None, "") and isinstance(tool_args, Mapping):
        raw_action = tool_args.get("action") or tool_args.get("operation")
    return str(raw_action or "").strip().lower() in {"list", "search"}


def _compact_card_display_base(source: Mapping[str, Any], row_groups: list[tuple[str, Sequence[Any]]]) -> str | None:
    row_paths = _compact_card_collect_row_paths(row_groups)
    if len(row_paths) < 2:
        return None
    for base in _compact_card_candidate_bases(source):
        covered = sum(1 for path in row_paths if _compact_card_path_startswith(path, base))
        if covered >= 2:
            return base
    return _compact_card_common_base(row_paths)


def _compact_card_stats(source: Mapping[str, Any], rows_info: tuple[str, Sequence[Any]] | None) -> list[str]:
    stats: list[str] = []
    scalar_stats = (
        ("match_count", "matches"),
        ("file_count", "files"),
        ("total_files", "files"),
        ("directory_count", "directories"),
        ("total_directories", "directories"),
        ("count", "items"),
        ("total", "total"),
        ("total_count", "total"),
        ("returned_lines", "lines shown"),
        ("total_lines", "lines"),
    )
    nested_sources: list[Mapping[str, Any]] = []
    pending: list[Mapping[str, Any]] = [source]
    seen_sources: set[int] = set()
    while pending and len(nested_sources) < 12:
        current = pending.pop(0)
        current_id = id(current)
        if current_id in seen_sources:
            continue
        seen_sources.add(current_id)
        nested_sources.append(current)
        for nested_key in ("data", "result", "payload", "pagination", "stats"):
            nested = current.get(nested_key)
            if isinstance(nested, Mapping):
                pending.append(nested)

    seen: set[str] = set()
    for nested_source in nested_sources:
        returned_lines = nested_source.get("returned_lines")
        total_lines = nested_source.get("total_lines")
        if returned_lines not in (None, "") and total_lines not in (None, ""):
            try:
                returned_count = int(returned_lines)
                total_count = int(total_lines)
            except (TypeError, ValueError):
                returned_count = total_count = -1
            if returned_count >= 0 and total_count >= 0 and returned_count != total_count:
                stat = f"{returned_count}/{total_count} lines shown"
                if stat not in seen:
                    stats.append(stat)
                    seen.add(stat)
                continue
        for key, noun in scalar_stats:
            if key in nested_source:
                if key == "count" and nested_source.get("count_unit") == "lines":
                    noun = "lines"
                stat = _compact_card_plural(nested_source.get(key), noun)
                if stat and stat not in seen:
                    stats.append(stat)
                    seen.add(stat)

    if rows_info is not None:
        label, rows = rows_info
        row_count = _compact_card_row_count(rows)
        if row_count is not None:
            showing = f"showing {row_count}"
            if label not in {"items", "results"}:
                showing = f"{showing} {label}"
            if showing not in seen:
                stats.append(showing)

    next_cursor = None
    for nested_source in nested_sources:
        next_cursor = _compact_card_find_first(
            nested_source,
            ("next_cursor", "next_page_token", "next"),
            nested_keys=("pagination", "page"),
        )
        if next_cursor not in (None, "", False):
            break
    if next_cursor not in (None, "", False):
        stats.append(f"next={_compact_card_single_line(next_cursor)}")
    return stats



def _compact_card_find_first(
    source: Mapping[str, Any],
    keys: Iterable[str],
    *,
    nested_keys: Iterable[str] = (),
) -> Any:
    for key in keys:
        if key in source and source.get(key) not in (None, ""):
            return source.get(key)
    for nested_key in nested_keys:
        nested = source.get(nested_key)
        if not isinstance(nested, Mapping):
            continue
        for key in keys:
            if key in nested and nested.get(key) not in (None, ""):
                return nested.get(key)
    return None



def _compact_card_summary(source: Mapping[str, Any]) -> str | None:
    for key in ("error_message", "error", "summary", "message", "hint"):
        value = source.get(key)
        if value not in (None, "") and key not in _COMPACT_CARD_DEBUG_KEYS:
            return _compact_card_single_line(value)
    return None



def _compact_card_format_row_value(key: str, value: Any, *, display_base: str | None) -> str:
    if key in _COMPACT_CARD_PATH_KEYS and display_base is not None:
        relative = _compact_card_relative_path(value, display_base)
        if relative:
            return relative
    return _compact_card_single_line(value)


def _compact_card_format_row(row: Any, *, display_base: str | None = None) -> str:
    if not isinstance(row, Mapping):
        return _compact_card_single_line(row)

    parts: list[str] = []
    emitted_keys: set[str] = set()
    for key in _COMPACT_CARD_ROW_KEY_PRIORITY:
        if key not in row:
            continue
        value = row.get(key)
        if value in (None, "") or key in _COMPACT_CARD_DEBUG_KEYS:
            continue
        emitted_keys.add(str(key))
        parts.append(f"{key}={_compact_card_format_row_value(str(key), value, display_base=display_base)}")
    for key, value in row.items():
        key_text = str(key)
        if key_text in emitted_keys or key_text in _COMPACT_CARD_DEBUG_KEYS or value in (None, ""):
            continue
        emitted_keys.add(key_text)
        parts.append(f"{key_text}={_compact_card_format_row_value(key_text, value, display_base=display_base)}")
    return "; ".join(parts) if parts else "{}"



def _compact_card_detail_sources(source: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    sources: list[Mapping[str, Any]] = []
    pending: list[Mapping[str, Any]] = [source]
    seen: set[int] = set()
    while pending and len(sources) < 8:
        current = pending.pop(0)
        current_id = id(current)
        if current_id in seen:
            continue
        seen.add(current_id)
        sources.append(current)
        for key in _COMPACT_CARD_ENVELOPE_KEYS:
            nested = current.get(key)
            if isinstance(nested, Mapping):
                pending.append(nested)
    return sources



def _compact_card_format_inline_mapping(value: Mapping[str, Any], *, display_base: str | None = None) -> str:
    parts: list[str] = []
    for key, item in value.items():
        if item in (None, "", [], {}):
            continue
        key_text = str(key)
        if key_text in _COMPACT_CARD_PATH_KEYS and display_base is not None:
            item_text = _compact_card_relative_path(item, display_base) or _compact_card_single_line(item)
        else:
            item_text = _compact_card_single_line(item)
        parts.append(f"{key_text}={item_text}")
    return "; ".join(parts) if parts else "{}"


def _compact_card_apply_display_base(text: str, *, display_base: str | None) -> str:
    if not display_base:
        return text
    base_text = _compact_card_path_text(display_base)
    if not base_text:
        return text
    variants = [base_text]
    alt = base_text.replace("\\", "/") if "\\" in base_text else base_text.replace("/", "\\")
    if alt != base_text:
        variants.append(alt)
    for variant in variants:
        if variant in text:
            text = text.replace(variant, ".")
    return text


def _compact_card_text_with_display_base(value: Any, *, display_base: str | None) -> str:
    text = _compact_card_single_line(value)
    return _compact_card_apply_display_base(text, display_base=display_base)


def _compact_card_detail_text(
    key: str,
    value: Any,
    *,
    display_base: str | None,
    preserve_rendered_length: bool,
) -> str:
    if preserve_rendered_length and key == "result" and is_browser_evaluate_result_envelope(value):
        # Evaluate owns the value budget (with truncation metadata): one JSON render, page key order.
        value_text = json.dumps(value, ensure_ascii=False, default=str)
    elif preserve_rendered_length and key == "content" and isinstance(value, str):
        value_text = _compact_card_single_line(value, max_chars=0)
    elif key in {"stdout_tail", "stderr_tail", "stdout", "stderr"} and isinstance(value, str):
        # Shell text is already budgeted by the shell handler via return_logs_tail
        # plus capture/persisted-output refs.  Do not apply the scalar 8k char
        # cap before the full-card budget; otherwise ordinary 800-line command
        # evidence is cut even when it fits the provider-visible window.
        value_text = value.replace("\r\n", "\n").replace("\r", "\n")
    else:
        value_text = _compact_card_single_line(value)
    return _compact_card_apply_display_base(value_text, display_base=display_base)


def _compact_card_projection_truncation_line(rendered: str) -> str:
    omitted = max(0, len(rendered) - _COMPACT_CARD_TEXT_MAX_CHARS)
    return f"projection_truncated: true; {format_omitted_chars_marker(omitted)}"


def _compact_card_format_warnings(value: Any, *, max_inline: int = 3) -> str:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        warnings = [_compact_card_single_line(item) for item in value if item not in (None, "")]
        if not warnings:
            return "0"
        visible = warnings[:max_inline]
        suffix = f" | +{len(warnings) - max_inline} more" if len(warnings) > max_inline else ""
        return f"{len(warnings)} — " + " | ".join(visible) + suffix
    return _compact_card_single_line(value)


def _compact_card_output_budget_line(source: Mapping[str, Any]) -> tuple[str | None, set[str]]:
    keys = {"reason", "preview_strategy", "max_output_chars", "used_output_chars"}
    if not any(source.get(key) not in (None, "", [], {}) for key in keys):
        return None, set()
    parts: list[str] = []
    if source.get("reason") not in (None, ""):
        parts.append(f"reason={_compact_card_single_line(source.get('reason'))}")
    if source.get("preview_strategy") not in (None, ""):
        parts.append(f"strategy={_compact_card_single_line(source.get('preview_strategy'))}")
    if source.get("max_output_chars") not in (None, ""):
        parts.append(f"max={_compact_card_single_line(source.get('max_output_chars'))}")
    if source.get("used_output_chars") not in (None, ""):
        parts.append(f"used={_compact_card_single_line(source.get('used_output_chars'))}")
    if not parts:
        return None, set()
    return "output_budget: " + "; ".join(parts), keys


def _compact_card_detail_lines(
    source: Mapping[str, Any],
    *,
    display_base: str | None = None,
    preserve_rendered_length: bool = False,
    nested_result_is_owner: bool = False,
    deduplicate_nested_metadata: bool = False,
) -> list[str]:
    lines: list[str] = []
    primary_summary = _compact_card_summary(source)
    emitted_keys: set[str] = set()
    detail_keys = _COMPACT_CARD_INFORMATION_DETAIL_KEYS + tuple(
        key for key in _COMPACT_CARD_DETAIL_KEYS if key not in _COMPACT_CARD_INFORMATION_DETAIL_KEYS
    )
    generic_skip = {
        "success",
        "ok",
        "status",
        "summary",
        "message",
        "error",
        "error_message",
        "action",
        "fn",
        "kind",
        "mode",
        "operation",
        "data",
        "result",
        "payload",
        "delivery",
        "interrupted",
        "interrupted_reason",
        "matches",
        "items",
        "results",
        "files",
        "directories",
        "children",
        "preview_items",
        "steps",
        "todos",
        "tool_uses",
        "segments",
        "assets",
        "images",
        "failures",
        "sources",
        "citations",
        "refs",
        "tree",
        "pagination",
        "page",
        "stats",
    }
    detail_sources = _compact_card_detail_sources(source)
    if nested_result_is_owner and isinstance(source.get("result"), Mapping):
        # Browser extract already emits this complete mapping as result JSON.
        # Re-walking its fields duplicates the reading body and count metadata.
        detail_sources = [item for item in detail_sources if item is not source["result"]]
    if deduplicate_nested_metadata:
        # Overview has a canonical nested result plus permitted flattened fields.
        # Keep distinct outer facts but do not render exact equal aliases twice.
        canonical = source.get("result")
        canonical_payload = canonical.get("payload") if isinstance(canonical, Mapping) else None
        if isinstance(canonical_payload, Mapping):
            detail_sources = [
                {key: value for key, value in item.items()
                 if key not in canonical_payload or value != canonical_payload[key]}
                if item is source else item
                for item in detail_sources if item is not canonical_payload and item is not canonical
            ]
    literal = browser_evaluate_literal_mapping(source) if preserve_rendered_length else None
    detail_sources = [item for item in detail_sources if item is not literal]  # evaluate value keys are data
    if display_base:
        lines.append(f"base_path: {display_base}")
        emitted_keys.add("base_path")

    # A scalar operation is an action selector; an object is result data.
    # Keep its status/handle ahead of secondary diagnostics without flattening
    # authority boundaries (e.g. a stale compatibility filesystem projection).
    for detail_source in detail_sources:
        operation = detail_source.get("operation")
        if isinstance(operation, Mapping) and operation:
            ordered_operation = {
                key: operation[key] for key in ("status", "operation_id") if key in operation
            }
            ordered_operation.update(operation)
            lines.append(
                "operation: " + _compact_card_format_inline_mapping(ordered_operation, display_base=display_base)
            )
            emitted_keys.add("operation")
            break

    for detail_source in detail_sources:
        budget_line, budget_keys = _compact_card_output_budget_line(detail_source)
        if budget_line and "output_budget" not in emitted_keys:
            lines.append(budget_line)
            emitted_keys.add("output_budget")
            emitted_keys.update(budget_keys)

    for detail_source in detail_sources:
        for key in detail_keys:
            if key in emitted_keys or key in _COMPACT_CARD_DEBUG_KEYS:
                continue
            value = detail_source.get(key)
            if value in (None, "", [], {}):
                continue
            value_text = _compact_card_detail_text(
                key,
                value,
                display_base=display_base,
                preserve_rendered_length=preserve_rendered_length,
            )
            if key in {"summary", "message"} or value_text == primary_summary:
                # Header already carries the primary summary when available.
                continue
            if not value_text:
                continue
            lines.append(f"{key}: {value_text}")
            emitted_keys.add(key)

    for detail_source in detail_sources:
        for key, value in detail_source.items():
            key_text = str(key)
            if key_text in emitted_keys or key_text in generic_skip or key_text in _COMPACT_CARD_DEBUG_KEYS:
                continue
            if value in (None, "", [], {}):
                continue
            if display_base and key_text in {"path", "scan_scope", "base_path"} and _compact_card_path_startswith(value, display_base):
                continue
            # Compact card is a formatter, not a schema-specific reducer. Any
            # semantic field that survived tool-owned public projection must
            # remain visible even when the renderer does not know that tool's
            # domain vocabulary (MCP/external connectors/custom tools).
            if key_text in {"warnings", "warning"}:
                value_text = _compact_card_format_warnings(value)
            elif key_text == "original_summary" and isinstance(value, Mapping):
                value_text = _compact_card_format_inline_mapping(value, display_base=display_base)
            else:
                value_text = _compact_card_detail_text(
                    key_text,
                    value,
                    display_base=display_base,
                    preserve_rendered_length=preserve_rendered_length,
                )
            lines.append(f"{key_text}: {value_text}")
            emitted_keys.add(key_text)
    return lines



def _compact_card_ref_line(source: Mapping[str, Any], *, raw_ref: str) -> str | None:
    """Render tool-owned semantic refs plus actionable recovery refs."""
    refs: list[str] = []
    semantic_refs = source.get("refs")
    if isinstance(semantic_refs, Mapping) and semantic_refs:
        refs.append(_compact_card_format_inline_mapping(semantic_refs))
    persisted = _compact_card_find_first(
        source,
        ("persisted_output_path", "full_result_path", "artifact", "artifact_path"),
    )
    if persisted not in (None, "", False):
        refs.append(f"full={_compact_card_single_line(persisted)}")
    truncated = _compact_card_find_first(source, ("truncated", "persisted_output_truncated"))
    if truncated is True:
        refs.append("truncated=true")
    if not refs:
        return None
    return "refs: " + ", ".join(refs)



def _compact_card_parse_text_sidecar(text: str) -> Any:
    stripped = text.strip()
    if len(stripped) < 2:
        return text
    if not ((stripped.startswith("{") and stripped.endswith("}")) or (stripped.startswith("[") and stripped.endswith("]"))):
        return text
    try:
        return json.loads(stripped)
    except Exception:
        return text



def _compact_card_should_preserve_rendered_length(
    source: Mapping[str, Any],
    *,
    tool_name: Any = None,
    tool_args: Any = None,
) -> bool:
    """Return true when another owner already budgeted the visible body.

    Filesystem read content is capped by the filesystem handler/read contract.
    The compact-card renderer must not apply a second middle truncation because
    that makes source/body evidence look silently incomplete in model history.
    """
    normalized_tool = _normalize_tool_name(tool_name)
    if normalized_tool == "browser" and is_browser_evaluate_result_envelope(source.get("result")):
        return True  # budgeted by services/browser/evaluate_script.py
    raw_action = source.get("action")
    if raw_action in (None, "") and isinstance(tool_args, Mapping):
        raw_action = tool_args.get("action") or tool_args.get("mode")
    action = str(raw_action or "").strip().lower()
    if normalized_tool != "file_ops" or action != "read":
        return False
    return any(isinstance(detail_source.get("content"), str) for detail_source in _compact_card_detail_sources(source))


def _render_trusted_fast_scalar_compact_card(
    source: Mapping[str, object],
    *,
    tool_name: object = None,
    tool_args: object = None,
    is_error: bool = False,
) -> str:
    """Render a caller-validated flat scalar result without repeating safety scans."""

    title = _compact_card_title(tool_name, source, tool_args)
    status = "ERR" if is_error else _compact_card_status(source)
    summary = _compact_card_summary(source)
    header = f"{status} {title}"
    if summary:
        header = f"{header} — {summary}"

    lines = [header]
    emitted: set[str] = set(_COMPACT_CARD_FAST_SCALAR_SKIP_KEY_STRINGS)
    for key in _COMPACT_CARD_FAST_SCALAR_DETAIL_PRIORITY:
        if key in emitted or key not in source:
            continue
        value = source.get(key)
        if value in (None, ""):
            continue
        lines.append(f"{key}: {_compact_card_single_line(value)}")
        emitted.add(key)

    for key, value in source.items():
        key_text = str(key)
        if key_text in emitted:
            continue
        if value in (None, ""):
            continue
        lines.append(f"{key_text}: {_compact_card_single_line(value)}")
        emitted.add(key_text)
    return "\n".join(lines)


def _compact_card_scalar_mapping_fast_text(
    source: Mapping[str, Any],
    *,
    tool_name: Any = None,
    tool_args: Any = None,
    is_error: bool = False,
) -> str | None:
    """Render tiny scalar mappings without the full row/document renderer.

    Recursion may process thousands of small successful tool-result envelopes
    such as {ok: true, index: 1, text: "..."}. The generic compact-card renderer
    must still handle rows, nested owners, file/shell evidence, media sidecars,
    warnings, and rich error/debug contracts. This fast path is intentionally
    narrow: flat scalar-only maps, no row-like/nested structures, no debug keys,
    and bounded text.
    """

    if is_error or len(source) > _COMPACT_CARD_FAST_SCALAR_MAX_FIELDS:
        return None
    if source.get("success") is False or source.get("ok") is False:
        return None
    status_text = str(source.get("status") or "").strip().lower()
    if status_text and status_text not in {"done", "ok", "success", "completed"}:
        return None
    if any(path and path[0] in source for path in _COMPACT_CARD_ROW_PATHS):
        return None
    if any(key in source for key in _COMPACT_CARD_ENVELOPE_KEYS):
        return None
    if any(key in source for key in _COMPACT_CARD_DEBUG_KEYS):
        return None
    if any(key in source for key in ("error", "error_message", "hint", "warnings", "warning")):
        return None

    for value in source.values():
        if value in (None, ""):
            continue
        if isinstance(value, bool | int | float | str):
            if isinstance(value, str) and len(value) > _COMPACT_CARD_FAST_SCALAR_MAX_CHARS:
                return None
            continue
        return None

    return _render_trusted_fast_scalar_compact_card(
        source,
        tool_name=tool_name,
        tool_args=tool_args,
        is_error=is_error,
    )


def render_fast_scalar_compact_tool_result_card(
    source: Mapping[str, Any],
    *,
    tool_name: Any = None,
    tool_args: Any = None,
    is_error: bool = False,
    trusted_scalar: bool = False,
) -> str | None:
    """Public fast renderer for tiny scalar compact-card maps.

    When the recursion caller has already run its narrower scalar-success guard,
    ``trusted_scalar=True`` avoids repeating the generic compact-card safety scans
    for every event in large tool-result batches. Untrusted public callers still
    pass through the full predicate gate.
    """

    if trusted_scalar:
        return _render_trusted_fast_scalar_compact_card(
            source,
            tool_name=tool_name,
            tool_args=tool_args,
            is_error=is_error,
        )
    return _compact_card_scalar_mapping_fast_text(
        source,
        tool_name=tool_name,
        tool_args=tool_args,
        is_error=is_error,
    )


def _compact_computer_use_frame_text(source: Mapping[str, Any]) -> Mapping[str, Any]:
    """Reference exact frame aliases in text only; media/raw authority is untouched."""
    observation = source.get("observation")
    if not isinstance(observation, Mapping):
        return source
    frame = observation.get("coordinate_frame")
    if not isinstance(frame, Mapping) or not frame:
        return source
    frame_ref = {"$ref": "observation.coordinate_frame"}
    projected = dict(source)
    screenshot = observation.get("screenshot")
    if isinstance(screenshot, Mapping) and screenshot.get("coordinate_frame") == frame:
        projected["observation"] = {
            **observation, "screenshot": {**screenshot, "coordinate_frame": frame_ref},
        }
    if source.get("coordinate_frame") == frame:
        projected["coordinate_frame"] = frame_ref
    # A direct card call may still contain segments; the normal recursion path
    # lifts these into media parts before rendering. Never change those parts.
    segments = source.get("output_segments")
    if isinstance(segments, list):
        projected["output_segments"] = [
            {**part, "coordinate_frame": frame_ref}
            if isinstance(part, Mapping) and _compact_card_is_media_part(part)
            and part.get("coordinate_frame") == frame else part
            for part in segments
        ]
    return projected


def _render_compact_card_text(
    value: Any,
    *,
    tool_name: Any = None,
    tool_args: Any = None,
    raw_ref: str = TOOL_RESULT_FORMAT_JSON,
    is_error: bool = False,
) -> str:
    source = _compact_card_coerce_mapping(value)
    if source and _normalize_tool_name(tool_name) == "computer_use":
        source = _compact_computer_use_frame_text(source)
        value = source
    if source:
        fast_text = _compact_card_scalar_mapping_fast_text(
            source,
            tool_name=tool_name,
            tool_args=tool_args,
            is_error=is_error,
        )
        if fast_text is not None:
            return fast_text

    row_groups = _compact_card_find_row_groups(value)
    title = _compact_card_title(tool_name, source, tool_args)
    status = "ERR" if is_error else _compact_card_status(source)
    rows_info = row_groups[0] if row_groups else None
    stats = _compact_card_stats(source, rows_info)
    summary = _compact_card_summary(source)
    display_base = _compact_card_display_base(source, row_groups) if row_groups else None
    if display_base and _compact_card_paths_are_reusable_vfs_handles(
        tool_name=tool_name,
        source=source,
        tool_args=tool_args,
    ):
        display_base = None
    display_summary = _compact_card_text_with_display_base(summary, display_base=display_base) if summary else None

    header_parts = [f"{status} {title}"]
    header_details = stats or ([display_summary] if display_summary else [])
    if header_details:
        header_parts.append(" — " + ", ".join(header_details))
    lines = ["".join(header_parts)]
    if display_summary and stats:
        lines.append(display_summary)

    if row_groups:
        for group_name, rows in row_groups:
            group_rows = list(rows)
            if len(row_groups) > 1:
                lines.append(f"{group_name}:")
            for index, row in enumerate(group_rows, start=1):
                lines.append(f"{index}. {_compact_card_format_row(row, display_base=display_base)}")

    preserve_rendered_length = _compact_card_should_preserve_rendered_length(
        source,
        tool_name=tool_name,
        tool_args=tool_args,
    )
    if isinstance(value, Mapping):
        lines.extend(
            _compact_card_detail_lines(
                value,
                display_base=display_base,
                preserve_rendered_length=preserve_rendered_length,
                nested_result_is_owner=(
                    _normalize_tool_name(tool_name) == "browser"
                    and str(source.get("action") or (tool_args.get("action") if isinstance(tool_args, Mapping) else "")).lower() == "extract"
                ),
                deduplicate_nested_metadata=(
                    _normalize_tool_name(tool_name) == "browser"
                    and str(source.get("action") or (tool_args.get("action") if isinstance(tool_args, Mapping) else "")).lower() == "overview"
                ),
            )
        )
    elif not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        lines.append(_compact_card_single_line(value))

    ref_line = _compact_card_ref_line(source, raw_ref=raw_ref)
    if ref_line:
        lines.append(ref_line)
    rendered = "\n".join(line for line in lines if line)
    if (
        len(rendered) > _COMPACT_CARD_TEXT_MAX_CHARS
        and not preserve_rendered_length
    ):
        rendered = f"{rendered}\n{_compact_card_projection_truncation_line(rendered)}"
        return truncate_text_middle(rendered, max_chars=_COMPACT_CARD_TEXT_MAX_CHARS)
    return rendered



def render_compact_tool_result_card(
    value: Any,
    *,
    tool_name: Any = None,
    tool_args: Any = None,
    raw_ref: str = TOOL_RESULT_FORMAT_JSON,
    max_rows: int | None = None,
    is_error: bool = False,
) -> Any:
    """Render a compact model-facing result card while preserving media parts.

    The returned value is intentionally a projection. It must never replace the
    raw tool-result object held in logs/storage. For multimodal UCF lists, the
    first part becomes the compact text card and non-text media parts are kept as
    structured parts for provider formatters.
    """

    if _looks_like_delegation_answer_envelope(value):
        # Delegated worker final_output is the durable answer body. Do not
        # convert it to a preview-only card that a provider budget might trim.
        return value

    pruned_value = prune_null_values(value, preserve_paths=literal_value_preserve_paths(value))

    if isinstance(pruned_value, list) and any(_compact_card_is_content_part(item) for item in pruned_value):
        structured_text_payloads: list[Any] = []
        semantic_text_parts: list[dict[str, Any]] = []
        media_parts: list[dict[str, Any]] = []
        for part in pruned_value:
            if _compact_card_is_text_part(part):
                text = part.get("text", "")
                parsed = _compact_card_parse_text_sidecar(text)
                if parsed is text:
                    semantic_text_parts.append(part)
                else:
                    structured_text_payloads.append(parsed)
            elif _compact_card_is_media_part(part):
                media_parts.append(part)

        if structured_text_payloads:
            card_source: Any
            if len(structured_text_payloads) == 1:
                card_source = structured_text_payloads[0]
            else:
                card_source = {
                    "summary": " | ".join(_compact_card_single_line(item) for item in structured_text_payloads)
                }
            card_text = _render_compact_card_text(
                card_source,
                tool_name=tool_name,
                tool_args=tool_args,
                raw_ref=raw_ref,
                is_error=is_error,
            )
            return [{"type": "text", "text": card_text}, *semantic_text_parts, *media_parts]

        if semantic_text_parts or media_parts:
            # Genuine model-visible content parts are already compact enough at
            # the structural layer; do not replace semantic text with a preview.
            return [*semantic_text_parts, *media_parts]

    return _render_compact_card_text(
        pruned_value,
        tool_name=tool_name,
        tool_args=tool_args,
        raw_ref=raw_ref,
        is_error=is_error,
    )


__all__ = [
    "COMPACT_CARD_OPT_IN_TOOL_NAMES",
    "DEFAULT_TOOL_RESULT_PROJECTION_FORMAT",
    "TOOL_RESULT_FORMAT_COMPACT_CARD",
    "TOOL_RESULT_FORMAT_DEBUG_JSON",
    "TOOL_RESULT_FORMAT_JSON",
    "TOOL_RESULT_PROJECTION_FORMATS",
    "literal_value_preserve_paths",
    "normalize_tool_result_projection_format",
    "prune_null_values",
    "render_compact_tool_result_card",
    "resolve_tool_result_projection_format",
]
