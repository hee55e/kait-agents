"""Filesystem writing: edit_file handler."""

from __future__ import annotations

import asyncio
import difflib
import logging
import re
from pathlib import Path
from typing import Any

from kait_os_main.core.filesystem import FileService
from kait_os_main.core.filesystem.recovery import RecoveryDeniedError, active_recovery
from kait_os_main.tools.handlers.filesystem.reading.common import normalize_text_newlines
from kait_os_main.utils.text_truncation import truncate_text_middle

from ..contracts import attach_file_diff, build_file_diff, build_file_diff_file, filesystem_public_handler
from ..core.errors import (
    FS_INTERNAL_ERROR,
    FS_MATCH_AMBIGUOUS,
    FS_MATCH_NOT_FOUND,
    FS_NOT_FOUND,
    FS_VALIDATION_FAILED,
    coerce_filesystem_error,
)
from ..core.file_version import (
    EXPECTED_FILE_VERSION_PARAM,
    FILE_VERSION_FIELD,
    file_changed_error,
    file_version,
    parse_expected_file_version,
)
from ..core.params import coerce_bool, parse_text_encoding_param
from ..core.size_fields import apply_size_fields, utf8_size
from .common import (
    MISSING_MUTATION_REASON,
    generate_unified_diff,
    get_emitter_from_context,
    normalize_mutation_reason,
    validate_content,
)
from .fuzzy import find_all_match_positions, find_header_text_suggestion, fuzzy_find_best_match
from .text_representation import load_text_file_representation, serialize_normalized_text

logger = logging.getLogger(__name__)

FUZZY_AUTO_APPLY_MIN_CONFIDENCE = 0.90
FUZZY_REPLAY_SAFE_MAX_TARGET_CHARS = 4000
EDIT_PREPARATION_READ_LIMIT = 160
RETRY_PAYLOAD_MAX_TOTAL_CHARS = 8000
RETRY_PAYLOAD_MAX_EDITS = 8
MISSING_PATH_SUGGESTION_SCAN_LIMIT = 200

_EDIT_OPS = frozenset({"replace", "remove", "insert_before", "insert_after", "append"})
_EDIT_PUBLIC_KEYS = frozenset({
    "op",
    "oldText",
    "newText",
    "anchor",
    "content",
    "replace_all",
    "line",
})
_EDIT_COMPAT_ALIAS_KEYS = frozenset({"line_number"})
_EDIT_CANONICAL_KEYS = _EDIT_PUBLIC_KEYS | _EDIT_COMPAT_ALIAS_KEYS
_EDIT_OLD_TEXT_ALIAS_KEYS = ("from", "old")
_EDIT_NEW_TEXT_ALIAS_KEYS = ("to", "new")
_EDIT_LEGACY_ALIAS_KEYS = frozenset([*_EDIT_OLD_TEXT_ALIAS_KEYS, *_EDIT_NEW_TEXT_ALIAS_KEYS])
_CAT_N_LINE_PREFIX_RE = re.compile(r"^(?P<number>\d+)\t")
_LINE_NUMBER_AWARE_RETRY_GUIDANCE = (
    "Use read output line numbers only for orientation or edits[].line; omit the displayed '<line>\\t' "
    "prefix from oldText/anchor because it is not literal file content."
)


def _single_line_preview(value: str, *, max_chars: int) -> str:
    text = str(value or "").replace("\n", "\\n")
    if len(text) <= max_chars:
        return text
    return " ".join(truncate_text_middle(text, max_chars=max_chars).split())


_PROJECTION_PLACEHOLDER_MARKERS = (
    "data-url omitted",
    "base64 omitted",
    "chars omitted",
    "tool-result data-url omitted",
    "tool-result base64 omitted",
    "[truncated",
)


def _looks_like_projection_placeholder(value: str) -> bool:
    text = str(value or "").lower()
    return any(marker in text for marker in _PROJECTION_PLACEHOLDER_MARKERS)


def _projection_placeholder_detail(target_field: str) -> dict[str, Any]:
    # Re-reading is not a general remedy here. Some placeholders come from the
    # tool-result sanitizer that runs between this handler's output and the
    # model's context, so the same span can come back redacted every time and a
    # "read it again" instruction becomes an unbreakable retry loop. Offer
    # remedies that do not require quoting the redacted span itself.
    return {
        "reason": "projection_placeholder_not_file_text",
        "target_field": target_field,
        "retry_guidance": (
            "Do not use compact-card, sanitizer, or budget placeholder text as oldText/anchor. "
            "If a re-read shows the same placeholder, that span is redacted on the way into "
            "context and cannot be quoted: target it by line instead, anchor on a nearby "
            "unredacted line, or rewrite the whole file with file_ops.write."
        ),
        "next_action": "target_by_line_or_unredacted_anchor",
        "remediation": (
            "Use file_ops.read with mode='range' around the target lines. If the literal text is "
            "visible, retry with it. If it still renders as a placeholder, use edits[].line with the "
            "read line number, anchor on an adjacent unredacted line, or replace the file via "
            "file_ops.write."
        ),
        "placeholder_markers": list(_PROJECTION_PLACEHOLDER_MARKERS),
    }


async def _load_stable_file_bytes(
    file_service: FileService,
    path: Path,
    *,
    attempts: int = 3,
) -> tuple[bytes, float]:
    recovery = active_recovery()
    if recovery is not None:
        original = recovery.original(path)
        if original is None:
            raise RecoveryDeniedError('missing_original')
        return original, 0.0
    last_bytes = b""
    last_timestamp = 0.0
    max_attempts = max(1, attempts)

    for _ in range(max_attempts):
        before = await file_service.stat(path)
        content_bytes = await file_service.read_bytes(path)
        after = await file_service.stat(path)

        last_bytes = content_bytes
        last_timestamp = float(after["mtime"])

        if int(before["size"]) == int(after["size"]) and float(before["mtime"]) == float(after["mtime"]):
            break

    return last_bytes, last_timestamp


async def _resolve_existing_path(file_service: FileService, path: str) -> tuple[Path | None, dict[str, Any] | None]:
    path_obj = await file_service.resolve_path(path, capability="write")
    if await file_service.exists(path_obj):
        return path_obj, None

    try:
        parent = path_obj.parent
        if await file_service.exists(parent):
            if hasattr(file_service, "iterdir"):
                candidates = await file_service.iterdir(parent, limit=MISSING_PATH_SUGGESTION_SCAN_LIMIT)
            else:
                candidates = await file_service.glob(parent, "*")
                candidates = candidates[:MISSING_PATH_SUGGESTION_SCAN_LIMIT]
            siblings = [str(p.name) for p in candidates if await file_service.is_file(p)]
            close_matches = difflib.get_close_matches(path_obj.name, siblings, n=3, cutoff=0.6)
            suggestion_hint = f"Did you mean: {', '.join(close_matches)}" if close_matches else None
            hint = f"\n{suggestion_hint}" if suggestion_hint else ""
            detail: dict[str, Any] = {
                "field": "path",
                "path": str(path_obj),
                "suggestions": close_matches,
                "suggestion_available": bool(close_matches),
            }
            if suggestion_hint:
                detail["suggestion_hint"] = suggestion_hint
            return None, {
                "error": f"File does not exist: {path_obj}{hint}",
                "error_code": FS_NOT_FOUND,
                "detail": detail,
            }
    except Exception:
        pass

    return None, {
        "error": f"File does not exist: {path_obj}",
        "error_code": FS_NOT_FOUND,
        "detail": {"field": "path", "path": str(path_obj), "suggestions": [], "suggestion_available": False},
    }


def _edit_payload_error(message: str, *, field: str, expected: str | None = None, detail: dict[str, Any] | None = None) -> dict[str, Any]:
    normalized_detail = {"field": field}
    if expected is not None:
        normalized_detail["expected"] = expected
    if detail:
        normalized_detail.update(detail)
    return {
        "error": message,
        "error_code": FS_VALIDATION_FAILED,
        "detail": normalized_detail,
    }


def _first_present(edit: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in edit:
            return edit[key]
    return None


def _validate_string_field(
    value: Any,
    *,
    field: str,
    field_name: str,
    non_empty: bool,
) -> tuple[str | None, dict[str, Any] | None]:
    expected = "non-empty string" if non_empty else "string"
    if not isinstance(value, str) or (non_empty and not value):
        return None, _edit_payload_error(
            f"{field}.{field_name} must be a {expected}.",
            field=f"{field}.{field_name}",
            expected=expected,
        )
    return normalize_text_newlines(value, True), None


def _compact_edit_request_from_normalized(edit: dict[str, Any]) -> dict[str, Any]:
    op = str(edit.get("op") or "replace")
    if op == "replace":
        payload: dict[str, Any] = {
            "oldText": edit.get("oldText", ""),
            "newText": edit.get("newText", ""),
        }
    elif op == "remove":
        payload = {"op": "remove", "oldText": edit.get("oldText", "")}
    elif op in {"insert_before", "insert_after"}:
        payload = {
            "op": op,
            "content": edit.get("content", ""),
        }
        if edit.get("line_insert") is True or edit.get("line") is not None:
            payload["line"] = edit.get("line")
        else:
            payload["anchor"] = edit.get("anchor", "")
    else:
        payload = {"op": "append", "content": edit.get("content", "")}

    if edit.get("replace_all") is True and op != "append":
        payload["replace_all"] = True
    if edit.get("line") is not None and op != "append":
        payload["line"] = edit.get("line")
    return payload


def _build_next_call_payload(base: dict[str, Any] | None, retry_edits: list[dict[str, Any]]) -> dict[str, Any]:
    next_call = dict(base or {})
    target_file_index = next_call.pop("_target_file_index", 0)
    try:
        file_index = int(target_file_index)
    except (TypeError, ValueError):
        file_index = 0

    files = next_call.get("files")
    if isinstance(files, list) and files:
        next_call.pop("files", None)
        next_call["target_file_index"] = file_index
        next_call["target_edits"] = retry_edits
        next_call["omitted_files"] = max(0, len(files) - 1)
        next_call["retry_note"] = (
            "Rebuild the batch_edit files list from the original request; "
            "only target_edits for target_file_index are shown to avoid echoing the full batch."
        )
        return next_call

    next_call["edits"] = retry_edits
    return next_call


def _retry_payload_size(retry_edits: list[dict[str, Any]]) -> tuple[int, int]:
    total_chars = 0
    largest_field_chars = 0
    for edit in retry_edits:
        for value in edit.values():
            if not isinstance(value, str):
                continue
            value_chars = len(value)
            total_chars += value_chars
            largest_field_chars = max(largest_field_chars, value_chars)
    return total_chars, largest_field_chars


def _retry_payload_is_bounded(retry_edits: list[dict[str, Any]]) -> tuple[bool, int, int]:
    total_chars, largest_field_chars = _retry_payload_size(retry_edits)
    bounded = (
        len(retry_edits) <= RETRY_PAYLOAD_MAX_EDITS
        and largest_field_chars <= FUZZY_REPLAY_SAFE_MAX_TARGET_CHARS
        and total_chars <= RETRY_PAYLOAD_MAX_TOTAL_CHARS
    )
    return bounded, total_chars, largest_field_chars


def _attach_next_call(
    detail: dict[str, Any],
    *,
    edits: list[dict[str, Any]],
    edit_index: int,
    next_call_base: dict[str, Any] | None = None,
    allow_fuzzy_match: bool | None = None,
) -> None:
    if edit_index < 1 or edit_index > len(edits):
        return

    duplicate_indices = detail.get("duplicate_identical_edit_indices")
    skip_indices = set(duplicate_indices if isinstance(duplicate_indices, list) else [])
    retry_edits = [
        _compact_edit_request_from_normalized(edit)
        for index, edit in enumerate(edits)
        if index not in skip_indices
    ]
    adjusted_index = edit_index - 1
    if adjusted_index >= len(retry_edits):
        adjusted_index = max(0, len(retry_edits) - 1)
    if not retry_edits:
        return
    original_retry_edits = [dict(item) for item in retry_edits]

    suggested_edit = detail.get("suggested_edit")
    if isinstance(suggested_edit, dict):
        retry_edits[adjusted_index] = dict(suggested_edit)
    else:
        next_edit = retry_edits[adjusted_index]
        suggested_edit_fields = detail.get("suggested_edit_fields")
        if isinstance(suggested_edit_fields, dict) and suggested_edit_fields:
            next_edit.update(suggested_edit_fields)
            suggested_old_text = None
        else:
            suggested_old_text = detail.get("suggested_old_text")
        if isinstance(suggested_old_text, str) and suggested_old_text:
            if "oldText" in next_edit:
                next_edit["oldText"] = suggested_old_text
            elif "anchor" in next_edit:
                next_edit["anchor"] = suggested_old_text
        # Ambiguous/line-target failures expose candidate lines in detail, but
        # a retry payload must not choose one on behalf of the caller.  Picking
        # the first available line is especially dangerous for batch_edit: a
        # mechanically accepted next_call could patch the wrong occurrence in an
        # otherwise all-or-none multi-file operation.  Keep line_numbers as
        # evidence and require the caller to provide an explicit line,
        # replace_all=true, or more unique surrounding context.

    retry_is_bounded, retry_payload_chars, largest_retry_field_chars = _retry_payload_is_bounded(retry_edits)
    if not retry_is_bounded:
        detail["next_call_omitted"] = True
        detail["next_call_omission_reason"] = "retry_payload_too_large"
        detail["retry_edit_count"] = len(retry_edits)
        detail["retry_payload_chars"] = retry_payload_chars
        detail["largest_retry_field_chars"] = largest_retry_field_chars
        detail["max_retry_edit_count"] = RETRY_PAYLOAD_MAX_EDITS
        detail["max_retry_payload_chars"] = RETRY_PAYLOAD_MAX_TOTAL_CHARS
        detail["max_retry_field_chars"] = FUZZY_REPLAY_SAFE_MAX_TARGET_CHARS
        detail.setdefault("next_action", "rebuild_smaller_edits_from_current_plain_read")
        return

    next_call = _build_next_call_payload(next_call_base, retry_edits)
    if allow_fuzzy_match is True:
        next_call["allow_fuzzy_match"] = True
    elif retry_edits == original_retry_edits:
        return
    detail["next_call"] = next_call


def _normalize_edit_payload_for_apply(
    edit: Any,
    *,
    edit_index: int,
    field_prefix: str | None = None,
    allow_aliases: bool = True,
    strict_keys: bool = False,
    require_non_empty_old: bool = True,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Normalize one edit item before the shared edit engine applies it.

    Supported operations are intentionally small and deterministic:
    replace (default), remove, insert_before, insert_after, and append.
    """
    field = field_prefix or f"edits[{edit_index - 1}]"
    human_label = f"Edit #{edit_index}"
    if not isinstance(edit, dict):
        return None, _edit_payload_error(
            f"{field} must be an object with an edit operation.",
            field=field,
            expected="object",
        )

    allowed_keys = _EDIT_CANONICAL_KEYS | (_EDIT_LEGACY_ALIAS_KEYS if allow_aliases else frozenset())
    unexpected = sorted(str(key) for key in edit.keys() if key not in allowed_keys)
    if strict_keys and unexpected:
        return None, _edit_payload_error(
            f"{field} has unsupported field(s): {', '.join(unexpected)}.",
            field=field,
            detail={
                "unexpected_fields": unexpected,
                "allowed_fields": sorted(_EDIT_PUBLIC_KEYS),
            },
        )

    raw_op = edit.get("op")
    if raw_op is None:
        op = "replace"
    elif isinstance(raw_op, str):
        op = raw_op.strip().lower() or "replace"
    else:
        return None, _edit_payload_error(
            f"{field}.op must be one of: {', '.join(sorted(_EDIT_OPS))}.",
            field=f"{field}.op",
            expected="edit operation string",
            detail={"allowed_ops": sorted(_EDIT_OPS)},
        )
    if op not in _EDIT_OPS:
        return None, _edit_payload_error(
            f"{field}.op must be one of: {', '.join(sorted(_EDIT_OPS))}.",
            field=f"{field}.op",
            expected="edit operation string",
            detail={"allowed_ops": sorted(_EDIT_OPS), "provided": op},
        )

    replace_all = edit.get("replace_all", False)
    if not isinstance(replace_all, bool):
        return None, _edit_payload_error(
            f"{field}.replace_all must be a boolean.",
            field=f"{field}.replace_all",
            expected="boolean",
        )

    target_line = _coerce_target_line(edit.get("line", edit.get("line_number")), edit_index)
    if isinstance(target_line, dict):
        detail = dict(target_line.get("detail") or {})
        detail["field"] = f"{field}.line"
        target_line = dict(target_line)
        target_line["detail"] = detail
        target_line["error"] = f"{field}.line must be a positive 1-based line number."
        return None, target_line

    old_keys = ("oldText", *_EDIT_OLD_TEXT_ALIAS_KEYS) if allow_aliases else ("oldText",)
    new_keys = ("newText", *_EDIT_NEW_TEXT_ALIAS_KEYS) if allow_aliases else ("newText",)
    old_text = _first_present(edit, old_keys)
    new_text = _first_present(edit, new_keys)
    anchor = edit.get("anchor")
    insertion = edit.get("content")

    normalized: dict[str, Any] = {"op": op, "replace_all": replace_all}
    if target_line is not None:
        normalized["line"] = target_line

    if op == "append":
        if target_line is not None:
            return None, _edit_payload_error(
                f"{field}.line is not used by append.",
                field=f"{field}.line",
                detail={"op": op, "allowed_fields": ["op", "content"]},
            )
        content, error = _validate_string_field(
            insertion,
            field=field,
            field_name="content",
            non_empty=True,
        )
        if error:
            return None, error
        normalized["content"] = content
        normalized["oldText"] = ""
        normalized["newText"] = content
        normalized["replace_all"] = False
        return normalized, None

    if op in {"insert_before", "insert_after"}:
        has_anchor = isinstance(anchor, str) and bool(anchor)
        if not has_anchor and target_line is None:
            return None, _edit_payload_error(
                f"{field}.anchor or {field}.line is required for {op}.",
                field=f"{field}.anchor",
                expected="non-empty string or positive line number",
                detail={"op": op, "line_supported": True},
            )
        content, error = _validate_string_field(
            insertion,
            field=field,
            field_name="content",
            non_empty=True,
        )
        if error:
            return None, error
        normalized["content"] = content
        if not has_anchor:
            normalized["line_insert"] = True
            normalized["oldText"] = ""
            normalized["newText"] = content
            return normalized, None
        anchor_text, error = _validate_string_field(
            anchor,
            field=field,
            field_name="anchor",
            non_empty=True,
        )
        if error:
            return None, error
        normalized["anchor"] = anchor_text
        normalized["oldText"] = anchor_text
        normalized["newText"] = content
        normalized["anchor_insert"] = True
        return normalized, None

    if old_text is None:
        suffix = " (or 'from', 'old')" if allow_aliases else ""
        return None, _edit_payload_error(
            f"{human_label} missing 'oldText'{suffix}",
            field=f"{field}.oldText",
            expected="non-empty string",
        )
    old_text, error = _validate_string_field(
        old_text,
        field=field,
        field_name="oldText",
        non_empty=require_non_empty_old,
    )
    if error:
        return None, error
    normalized["oldText"] = old_text

    if op == "remove":
        # Batch edit normalizes remove to newText="" before the shared apply pass.
        # Reject only meaningful replacement content; empty remains equivalent to deletion.
        if new_text not in (None, ""):
            return None, _edit_payload_error(
                f"{field}.newText is not used by remove; use op='replace' to preserve replacement text.",
                field=f"{field}.newText",
                detail={
                    "op": op,
                    "conflicting_field": "newText",
                    "expected_fields": ["op", "oldText", "replace_all", "line"],
                    "suggested_op": "replace",
                    "next_action": "retry_as_replace_or_remove_newText",
                    "remediation": (
                        "Use op='replace' with oldText/newText when replacement text must be inserted; "
                        "otherwise omit newText for a pure removal."
                    ),
                },
            )
        normalized["newText"] = ""
        return normalized, None

    if new_text is None:
        suffix = " (or 'to', 'new')" if allow_aliases else ""
        return None, _edit_payload_error(
            f"{human_label} missing 'newText'{suffix}",
            field=f"{field}.newText",
            expected="string",
        )
    new_text, error = _validate_string_field(
        new_text,
        field=field,
        field_name="newText",
        non_empty=False,
    )
    if error:
        return None, error
    normalized["newText"] = new_text
    return normalized, None


def _parse_edit_payload(edit: Any, index: int) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    return _normalize_edit_payload_for_apply(edit, edit_index=index)


def _coerce_target_line(value: Any, edit_index: int) -> int | dict[str, Any] | None:
    if value is None:
        return None
    try:
        target_line = int(value)
    except (TypeError, ValueError):
        return {
            "error": f"edits[{edit_index - 1}].line must be a positive 1-based line number.",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": f"edits[{edit_index - 1}].line", "expected": "positive integer"},
        }
    if target_line < 1:
        return {
            "error": f"edits[{edit_index - 1}].line must be a positive 1-based line number.",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": f"edits[{edit_index - 1}].line", "expected": "positive integer"},
        }
    return target_line


def _find_match_starts(content: str, search_text: str) -> list[dict[str, int]]:
    matches: list[dict[str, int]] = []
    start = 0
    while True:
        pos = content.find(search_text, start)
        if pos == -1:
            break
        matches.append({"offset": pos, "line": content[:pos].count("\n") + 1})
        start = pos + 1
    return matches


def _cat_n_prefixed_lines(value: str) -> list[int]:
    lines = str(value or "").splitlines()
    prefixed: list[int] = []
    for line in lines:
        match = _CAT_N_LINE_PREFIX_RE.match(line)
        if not match:
            continue
        try:
            prefixed.append(int(match.group("number")))
        except ValueError:
            continue
    return prefixed


def _strip_cat_n_line_prefixes(value: str) -> str:
    lines = str(value or "").splitlines(True)
    return "".join(_CAT_N_LINE_PREFIX_RE.sub("", line, count=1) for line in lines)


def _line_number_prefix_hint(value: str, *, target_field: str) -> dict[str, Any] | None:
    line_numbers = _cat_n_prefixed_lines(value)
    if not line_numbers:
        return None
    suggested_text = _strip_cat_n_line_prefixes(value)
    hint = {
        "line_number_prefix_detected": True,
        "line_numbers": line_numbers[:20],
        "suggested_line": line_numbers[0],
        "suggested_text_without_line_prefix": suggested_text,
        "retry_guidance": _LINE_NUMBER_AWARE_RETRY_GUIDANCE,
        "next_action": "retry_without_read_line_prefix",
    }
    if target_field == "oldText":
        hint["suggested_edit_fields"] = {"line": line_numbers[0], "oldText": suggested_text}
    else:
        hint["suggested_edit_fields"] = {"line": line_numbers[0], "anchor": suggested_text}
    return hint

def _line_start_offsets(content: str) -> list[int]:
    offsets = [0]
    for index, char in enumerate(content):
        if char == "\n":
            offsets.append(index + 1)
    return offsets


def _line_bounds_for_offset(content: str, offset: int) -> tuple[int, int, int]:
    """Return 1-based line number plus [start, end) bounds for an offset."""
    safe_offset = max(0, min(offset, len(content)))
    line_start = content.rfind("\n", 0, safe_offset) + 1
    line_end = content.find("\n", safe_offset)
    if line_end == -1:
        line_end = len(content)
    else:
        line_end += 1
    return content[:line_start].count("\n") + 1, line_start, line_end


def _normalize_line_insertion(content: str, insert_at: int, insertion: str) -> str:
    """Keep insert_before/after content on separate lines without requiring caller newlines."""
    if not insertion:
        return insertion
    prefix = ""
    suffix = ""
    if insert_at > 0 and content[insert_at - 1] != "\n" and not insertion.startswith(("\n", "\r")):
        prefix = "\n"
    if insert_at < len(content) and not insertion.endswith(("\n", "\r")):
        suffix = "\n"
    return prefix + insertion + suffix


def _anchor_insert_point(
    content: str,
    *,
    match_offset: int,
    anchor_text: str,
    op: str,
) -> tuple[int, int]:
    """Resolve anchor insertion against the first/last line spanned by the full anchor."""
    if op == "insert_before":
        line_number, line_start, _ = _line_bounds_for_offset(content, match_offset)
        return line_start, line_number

    anchor_last_offset = match_offset + len(anchor_text) - 1
    line_number, _, line_end = _line_bounds_for_offset(content, anchor_last_offset)
    return line_end, line_number + 1


def _build_line_insert_out_of_range_error(content: str, target_line: int, edit_index: int) -> dict[str, Any]:
    line_count = len(content.splitlines())
    max_insert_line = max(1, len(_line_start_offsets(content)))
    return {
        "error": (
            f"Cannot insert at edits[{edit_index - 1}].line {target_line}; "
            f"file has {line_count} content line(s), valid line insert targets are 1..{max_insert_line}."
        ),
        "error_code": FS_MATCH_NOT_FOUND,
        "detail": {
            "field": f"edits[{edit_index - 1}].line",
            "reason": "line_insert_target_out_of_range",
            "target_line": target_line,
            "line_count": line_count,
            "max_insert_line": max_insert_line,
            "retry_guidance": "Use a 1-based line number within the file, or use op='append' to insert at end of file.",
        },
    }


def _target_path_from_next_call_base(next_call_base: dict[str, Any] | None) -> str | None:
    if not isinstance(next_call_base, dict):
        return None
    direct_path = next_call_base.get("path")
    if isinstance(direct_path, str) and direct_path:
        return direct_path
    files = next_call_base.get("files")
    if not isinstance(files, list) or not files:
        return None
    try:
        file_index = int(next_call_base.get("_target_file_index", 0))
    except (TypeError, ValueError):
        file_index = 0
    if file_index < 0 or file_index >= len(files) or not isinstance(files[file_index], dict):
        return None
    path = files[file_index].get("path")
    return path if isinstance(path, str) and path else None


def _build_edit_preparation_call(
    content: str,
    old_text: str,
    *,
    next_call_base: dict[str, Any] | None,
) -> dict[str, Any] | None:
    path = _target_path_from_next_call_base(next_call_base)
    if not path:
        return None

    target_line = 1
    first_literal_line = next((line.strip() for line in old_text.splitlines() if line.strip()), "")
    if first_literal_line:
        for index, line in enumerate(content.splitlines(), 1):
            if first_literal_line == line.strip() or first_literal_line in line:
                target_line = index
                break

    return {
        "action": "read",
        "path": path,
        "mode": "range",
        "offset": max(0, target_line - 4),
        "limit": min(
            EDIT_PREPARATION_READ_LIMIT,
            max(40, min(len(old_text.splitlines()) + 8, EDIT_PREPARATION_READ_LIMIT)),
        ),
        "line_numbers": False,
    }


def _visible_safe_text(value: str) -> str:
    try:
        from kait_os_main.core.common.payload_sanitizer import sanitize_visible_payload

        projected = sanitize_visible_payload(value)
        return projected if isinstance(projected, str) else str(projected)
    except Exception:
        return "[content omitted from visible error]"


def _candidate_survives_visible_projection(candidate: str) -> bool:
    # A retry target that is redacted after the handler returns is not executable:
    # the caller sees placeholder text rather than the literal candidate. Keep such
    # candidates as display-only evidence and route recovery through a plain bounded
    # read, smaller non-sensitive edits, or a full-file write.
    return _visible_safe_text(candidate) == candidate


def _build_exact_not_found_error(
    content: str,
    old_text: str,
    edit_index: int,
    *,
    target_field: str = "oldText",
    edits: list[dict[str, Any]] | None = None,
    next_call_base: dict[str, Any] | None = None,
) -> dict[str, Any]:
    preview = _single_line_preview(old_text, max_chars=100)
    line_prefix_hint = _line_number_prefix_hint(old_text, target_field=target_field)
    field = f"edits[{edit_index - 1}].{target_field}"
    placeholder_like = _looks_like_projection_placeholder(old_text)
    oversized_target = len(old_text) > FUZZY_REPLAY_SAFE_MAX_TARGET_CHARS
    error_msg = f"Text not found in file (exact mode): '{_visible_safe_text(preview)}'"

    literal_candidate: str | None = None
    candidate_confidence = 0.0
    suggestion_hint: str | None = None
    suggested_diff: str | None = None
    candidate_projection_stable = False

    if not placeholder_like and not oversized_target:
        candidate, confidence, _, _ = fuzzy_find_best_match(content, old_text)
        if candidate and confidence > 0.5:
            candidate_confidence = confidence
            suggested_diff = generate_unified_diff(
                old_text,
                candidate,
                filepath="suggestion",
                context_lines=1,
                max_chars=400,
            )
            candidate_projection_stable = _candidate_survives_visible_projection(candidate)
            if candidate_projection_stable:
                literal_candidate = candidate
                suggestion_hint = f"Found similar block (Confidence: {confidence:.0%}):\n{suggested_diff}"
            else:
                suggestion_hint = (
                    f"Found a nearby block (Confidence: {confidence:.0%}), but its literal text was omitted "
                    "because visible projection would alter it."
                )
                suggested_diff = None
        else:
            suggestion_hint = find_header_text_suggestion(content, old_text) or None
    elif oversized_target and not placeholder_like:
        suggestion_hint = find_header_text_suggestion(content, old_text) or None

    if suggestion_hint:
        error_msg += f"\n\nDid you mean:\n{suggestion_hint}"
    if placeholder_like:
        error_msg += (
            "\n\nThe target text looks like a compact/sanitized projection placeholder, "
            "not literal file content. Read the exact file window and copy the source text before retrying."
        )
    elif oversized_target:
        error_msg += (
            "\n\nThe failed exact target is too large for a safe fuzzy retry. Re-read a bounded plain-text "
            "window and split the change into smaller independent edits."
        )
    elif suggestion_hint and not candidate_projection_stable and candidate_confidence > 0:
        error_msg += (
            "\n\nThe nearby literal candidate would be altered by visible redaction, so it was not emitted "
            "as a retry payload. Use a bounded plain read and smaller non-sensitive targets."
        )
    else:
        error_msg += "\n\nIf you want tolerant matching, set allow_fuzzy_match=true."

    if placeholder_like:
        reason = "projection_placeholder_not_file_text"
    elif oversized_target:
        reason = "oversized_exact_target_not_found"
    elif suggestion_hint and candidate_confidence > 0 and not candidate_projection_stable:
        reason = "suggestion_not_replayable_after_redaction"
    else:
        reason = "exact_match_not_found"

    detail: dict[str, Any] = {
        "field": field,
        "reason": reason,
        "target_preview": preview,
        "target_chars": len(old_text),
        "allow_fuzzy_match_available": not (placeholder_like or oversized_target),
        "retry_guidance": (
            _projection_placeholder_detail(target_field)["retry_guidance"]
            if placeholder_like
            else (
                "Use a current bounded file_ops.read range with line_numbers=false, then split large or stale "
                "targets into small exact edits. Use allow_fuzzy_match=true only for small non-sensitive targets."
                if oversized_target or (candidate_confidence > 0 and not candidate_projection_stable)
                else _LINE_NUMBER_AWARE_RETRY_GUIDANCE
                + " Then update the target text to match the file exactly, or retry with "
                "allow_fuzzy_match=true if a tolerant match is acceptable."
            )
        ),
        "suggestion_available": bool(suggestion_hint),
    }
    if placeholder_like:
        detail.update(_projection_placeholder_detail(target_field))
    if oversized_target:
        detail["max_fuzzy_target_chars"] = FUZZY_REPLAY_SAFE_MAX_TARGET_CHARS
        detail["next_action"] = "read_bounded_plain_window_and_split_edit"
        preparation_call = _build_edit_preparation_call(
            content,
            old_text,
            next_call_base=next_call_base,
        )
        if preparation_call:
            detail["preparation_call"] = preparation_call
    if candidate_confidence > 0:
        detail["best_match_confidence"] = candidate_confidence
        detail["candidate_projection_stable"] = candidate_projection_stable
    if line_prefix_hint:
        detail.update(line_prefix_hint)
        detail["allow_fuzzy_match_available"] = False
        error_msg += "\n\nThe target text appears to include read output line-number prefixes. " + _LINE_NUMBER_AWARE_RETRY_GUIDANCE
        if not placeholder_like:
            detail["reason"] = "line_number_prefix_not_file_text"
            detail["next_action"] = "retry_without_read_line_prefix"
    if literal_candidate:
        detail["suggested_old_text"] = literal_candidate
    if suggestion_hint:
        detail["suggestion_hint"] = suggestion_hint
    if suggested_diff:
        detail["suggested_diff"] = suggested_diff
    if edits and not placeholder_like and not oversized_target:
        _attach_next_call(
            detail,
            edits=edits,
            edit_index=edit_index,
            next_call_base=next_call_base,
            allow_fuzzy_match=(
                None
                if line_prefix_hint or literal_candidate or (candidate_confidence > 0 and not candidate_projection_stable)
                else True
            ),
        )
    return {
        "error": error_msg,
        "error_code": FS_MATCH_NOT_FOUND,
        "detail": detail,
    }


def _build_fuzzy_not_found_error(
    content: str,
    old_text: str,
    best_match: str | None,
    confidence: float,
    edit_index: int,
    *,
    target_field: str = "oldText",
    edits: list[dict[str, Any]] | None = None,
    next_call_base: dict[str, Any] | None = None,
) -> dict[str, Any]:
    preview = _single_line_preview(old_text, max_chars=100)
    best_match_available = bool(best_match)
    below_threshold = best_match_available and confidence > 0.0
    reason = "fuzzy_match_below_threshold" if below_threshold else "fuzzy_match_not_found"
    error_msg = (
        f"No exact match found for target text: '{_visible_safe_text(preview)}'. "
        "Fuzzy matching was attempted but did not find a safe replacement."
    )
    if below_threshold:
        error_msg += (
            f" Best nearby confidence was {confidence:.0%}, below the auto-apply requirement "
            f"({FUZZY_AUTO_APPLY_MIN_CONFIDENCE:.0%})."
        )
    suggestion_text: str | None = None
    suggestion_hint: str | None = None
    diff_hint: str | None = None
    candidate_projection_stable: bool | None = None

    if best_match and confidence > 0.6:
        candidate_projection_stable = _candidate_survives_visible_projection(best_match)
        if candidate_projection_stable:
            suggestion_text = best_match
            diff_hint = generate_unified_diff(old_text, best_match, filepath="suggestion", context_lines=1, max_chars=500)
            suggestion_hint = "Did you mean this nearby block?"
            error_msg += (
                f"\n\n[Smart Hint] Found similar block (Confidence: {confidence:.0%}). "
                f"{suggestion_hint}\n{diff_hint}\n"
                "-> Please verify and update the target text to match the file content exactly."
            )
        else:
            suggestion_hint = (
                f"Found a nearby block (Confidence: {confidence:.0%}), but its literal text was omitted "
                "because visible projection would alter it."
            )
            error_msg += f"\n\n{suggestion_hint}"
    else:
        header_suggestion = find_header_text_suggestion(content, old_text)
        if header_suggestion:
            candidate_projection_stable = _candidate_survives_visible_projection(header_suggestion)
            if candidate_projection_stable:
                suggestion_text = header_suggestion
                suggestion_hint = f"Did you mean:\n{header_suggestion}"
            else:
                suggestion_hint = "A nearby header was found, but its literal text was omitted because visible projection would alter it."
            error_msg += f"\n\n{suggestion_hint}"

    detail: dict[str, Any] = {
        "field": f"edits[{edit_index - 1}].{target_field}",
        "reason": reason,
        "target_preview": preview,
        "best_match_confidence": confidence,
        "retry_guidance": "Review the suggested nearby text and update the target text to match the file exactly before retrying.",
        "suggestion_available": bool(suggestion_hint),
        "fuzzy_match": {
            "enabled": True,
            "attempted": True,
            "matched": False,
            "best_match_available": best_match_available,
            "best_match_confidence": confidence,
            "min_confidence_required": FUZZY_AUTO_APPLY_MIN_CONFIDENCE,
        },
    }
    if candidate_projection_stable is not None:
        detail["candidate_projection_stable"] = candidate_projection_stable
    if suggestion_text:
        detail["suggested_old_text"] = suggestion_text
        detail["fuzzy_match"]["suggested_old_text"] = suggestion_text
    if suggestion_hint:
        detail["suggestion_hint"] = suggestion_hint
    if diff_hint:
        detail["suggested_diff"] = diff_hint
    if edits:
        _attach_next_call(detail, edits=edits, edit_index=edit_index, next_call_base=next_call_base)

    return {
        "error": error_msg,
        "error_code": FS_MATCH_NOT_FOUND,
        "detail": detail,
    }


async def _resolve_match_target(
    *,
    content: str,
    old_text: str,
    allow_fuzzy_match: bool,
    edit_index: int,
    target_line: int | None = None,
    target_field: str = "oldText",
    edits: list[dict[str, Any]] | None = None,
    next_call_base: dict[str, Any] | None = None,
) -> tuple[str | None, int, dict[str, Any] | None, dict[str, Any] | None]:
    match_locations = _find_match_starts(content, old_text)
    if match_locations:
        if target_line is None:
            return old_text, len(match_locations), None, None
        matching_lines = [item for item in match_locations if item["line"] == target_line]
        if len(matching_lines) == 1:
            return old_text, 1, None, None
        if len(matching_lines) > 1:
            return None, 0, None, _build_multi_match_error(
                old_text,
                len(matching_lines),
                [item["line"] for item in matching_lines],
                edit_index,
                target_line=target_line,
                target_field=target_field,
                edits=edits,
                next_call_base=next_call_base,
            )
        return None, 0, None, _build_line_target_not_found_error(
            old_text,
            target_line,
            [item["line"] for item in match_locations],
            edit_index,
            target_field=target_field,
            edits=edits,
            next_call_base=next_call_base,
        )

    if not allow_fuzzy_match:
        return None, 0, None, _build_exact_not_found_error(
            content,
            old_text,
            edit_index,
            target_field=target_field,
            edits=edits,
            next_call_base=next_call_base,
        )

    if len(old_text) > FUZZY_REPLAY_SAFE_MAX_TARGET_CHARS:
        return None, 0, None, _build_exact_not_found_error(
            content,
            old_text,
            edit_index,
            target_field=target_field,
            edits=edits,
            next_call_base=next_call_base,
        )

    logger.info("[SmartEdit] Exact match failed. Attempting fuzzy match for edit #%s", edit_index)
    loop = asyncio.get_running_loop()
    best_match, confidence, _, _ = await loop.run_in_executor(
        None,
        fuzzy_find_best_match,
        content,
        old_text,
    )
    if best_match and confidence > FUZZY_AUTO_APPLY_MIN_CONFIDENCE:
        auto_correction = {
            "edit_index": edit_index,
            "original_target": old_text,
            "matched_text": best_match,
            "confidence": confidence,
        }
        return best_match, 1, auto_correction, None

    return None, 0, None, _build_fuzzy_not_found_error(
        content,
        old_text,
        best_match,
        confidence,
        edit_index,
        target_field=target_field,
        edits=edits,
        next_call_base=next_call_base,
    )


def _build_line_target_not_found_error(
    actual_old_text: str,
    target_line: int,
    positions: list[int],
    edit_index: int,
    *,
    target_field: str = "oldText",
    edits: list[dict[str, Any]] | None = None,
    next_call_base: dict[str, Any] | None = None,
) -> dict[str, Any]:
    preview = _single_line_preview(actual_old_text, max_chars=60)
    detail = {
        "field": f"edits[{edit_index - 1}].line",
        "reason": "line_target_not_found",
        "target_line": target_line,
        "available_line_numbers": positions[:20],
        "retry_guidance": _LINE_NUMBER_AWARE_RETRY_GUIDANCE + " Use one of the available line numbers, or include enough surrounding context in the target text to make it unique.",
    }
    if edits:
        _attach_next_call(detail, edits=edits, edit_index=edit_index, next_call_base=next_call_base)
    return {
        "error": (
            f"No match for edits[{edit_index - 1}].{target_field} starts at requested line {target_line}: '{preview}'. "
            f"Available match line(s): {', '.join(str(p) for p in positions[:20])}"
        ),
        "error_code": FS_MATCH_NOT_FOUND,
        "detail": detail,
    }


def _build_multi_match_error(
    actual_old_text: str,
    match_count: int,
    positions: list[int],
    edit_index: int,
    duplicate_identical_edit_indices: list[int] | None = None,
    new_text: str | None = None,
    target_line: int | None = None,
    *,
    target_field: str = "oldText",
    edits: list[dict[str, Any]] | None = None,
    next_call_base: dict[str, Any] | None = None,
) -> dict[str, Any]:
    preview = _single_line_preview(actual_old_text, max_chars=60)
    has_duplicate_intent = bool(duplicate_identical_edit_indices)
    option_lines = [
        "1. Set line=<1-based line number> to target one listed occurrence",
        "2. Set replace_all=true to replace all occurrences",
        "3. Include more surrounding context in the target text to make it unique",
    ]
    if has_duplicate_intent:
        option_lines.insert(
            0,
            "Detected repeated identical edits; collapse them into one edit with replace_all=true if all matches should change",
        )
    error_text = (
        f"Multiple matches ({match_count}) found for: '{preview}'\n\n"
        f"Options:\n"
        f"{chr(10).join(option_lines)}\n\n"
        f"Match locations (line numbers): {', '.join(str(p) for p in positions[:5])}"
        f"{'...' if len(positions) > 5 else ''}"
    )
    detail: dict[str, Any] = {
        "field": f"edits[{edit_index - 1}].{target_field}",
        "reason": "multiple_matches",
        "match_count": match_count,
        "line_numbers": positions[:20],
        "line_target_available": True,
        "replace_all_available": True,
        "retry_guidance": _LINE_NUMBER_AWARE_RETRY_GUIDANCE + " Use edits[].line with one of the listed 1-based line numbers, use replace_all=true, or include surrounding context in the target text.",
    }
    if target_line is not None:
        detail["target_line"] = target_line
    if duplicate_identical_edit_indices:
        detail["duplicate_identical_edit_indices"] = duplicate_identical_edit_indices
        detail["suggested_edit"] = {
            "oldText": actual_old_text,
            "newText": new_text if new_text is not None else "",
            "replace_all": True,
        }
        detail["retry_guidance"] = (
            "Repeated identical edits cannot disambiguate matches. Replace the repeated entries with "
            "one edit using replace_all=true when every listed match should change, or add surrounding "
            "context to each target text when only specific occurrences should change."
        )
    if edits:
        _attach_next_call(detail, edits=edits, edit_index=edit_index, next_call_base=next_call_base)
    return {
        "error": error_text,
        "error_code": FS_MATCH_AMBIGUOUS,
        "detail": detail,
    }


def _build_edit_result(
    *,
    path: Path,
    edits_count: int,
    total_replacements: int,
    dry_run: bool,
    changed: bool,
    auto_corrections: list[dict[str, Any]],
) -> dict[str, Any]:
    result = {
        "path": str(path),
        "edits_applied": edits_count,
        "replacements": total_replacements,
        "changed": changed,
        "dry_run": dry_run,
        "message": f"{'[DRY RUN] ' if dry_run else ''}Edited: {path.name} ({total_replacements} replacement{'s' if total_replacements > 1 else ''})",
    }
    if auto_corrections:
        result["auto_correction_info"] = (
            f"Applied {len(auto_corrections)} fuzzy match correction(s). We accommodated slight whitespace/text mismatches."
        )
        result["message"] += " (Auto-corrected)"
    return result


def _attach_validation_result(
    *,
    result: dict[str, Any],
    content: str,
    path: Path,
    skip_validation: bool,
    dry_run: bool,
) -> dict[str, Any] | None:
    validation_result = validate_content(content, str(path), skip_validation)
    if not validation_result:
        return None

    result["validation"] = {
        "passed": validation_result.get("valid", True),
        "checked": validation_result.get("checked", True),
        "language": validation_result.get("language"),
        "errors": validation_result.get("errors", []),
        "warnings": validation_result.get("warnings", []),
    }
    if validation_result.get("errors"):
        error_count = len(validation_result["errors"])
        result["validation_hint"] = (
            f"File {'would have' if dry_run else 'has'} {error_count} syntax error(s) after edit. "
            f"Consider fixing: {validation_result['errors'][0].get('message', '')}"
        )
    return validation_result


async def _emit_edit_event(
    *,
    context: dict[str, Any] | None,
    path: Path,
    content: str,
    edits_count: int,
    replacements: int,
    validation_result: dict[str, Any] | None,
    auto_corrections: list[dict[str, Any]],
    reason: str | None = None,
) -> None:
    try:
        emitter = get_emitter_from_context(context)
        await emitter.emit_file_event(
            action="updated",
            path=str(path),
            data={
                "size": len(content),
                "lines": content.count("\n") + 1,
                "name": path.name,
                "edits_applied": edits_count,
                "replacements": replacements,
                "validation_passed": validation_result.get("valid", True) if validation_result else None,
                "auto_corrected": bool(auto_corrections),
                **({"reason": reason} if reason else {}),
            },
        )
    except Exception as emit_err:
        logger.debug("Failed to emit file event: %s", emit_err)


def _duplicate_identical_edit_indices(edits: list[dict[str, Any]], edit: dict[str, Any], edit_index: int) -> list[int]:
    old_text = edit.get("oldText")
    new_text = edit.get("newText")
    op = edit.get("op")
    duplicate_indices: list[int] = []
    for index, candidate in enumerate(edits, 1):
        if index == edit_index:
            continue
        if (
            candidate.get("op") == op
            and candidate.get("oldText") == old_text
            and candidate.get("newText") == new_text
            and bool(candidate.get("replace_all", False)) == bool(edit.get("replace_all", False))
        ):
            duplicate_indices.append(index - 1)
    return duplicate_indices


def _find_non_overlapping_match_starts(content: str, search_text: str) -> list[dict[str, int]]:
    matches: list[dict[str, int]] = []
    if not search_text:
        return matches
    start = 0
    while True:
        pos = content.find(search_text, start)
        if pos == -1:
            break
        matches.append({"offset": pos, "line": content[:pos].count("\n") + 1})
        start = pos + len(search_text)
    return matches


def _build_overlapping_edits_error(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    return {
        "error": (
            f"Overlapping snapshot edit targets: edits[{first['edit_index'] - 1}] "
            f"overlaps edits[{second['edit_index'] - 1}]."
        ),
        "error_code": FS_MATCH_AMBIGUOUS,
        "detail": {
            "reason": "overlapping_snapshot_edit_targets",
            "first_edit_index": first["edit_index"] - 1,
            "second_edit_index": second["edit_index"] - 1,
            "first_span": {"start": first["start"], "end": first["end"]},
            "second_span": {"start": second["start"], "end": second["end"]},
            "retry_guidance": (
                "The edit engine resolves all line/oldText targets against the original read snapshot. "
                "Split overlapping edits into separate calls or combine them into one non-overlapping replacement."
            ),
        },
    }


def _validate_snapshot_operations(operations: list[dict[str, Any]]) -> dict[str, Any] | None:
    replacements = sorted(
        (operation for operation in operations if operation["end"] > operation["start"]),
        key=lambda operation: (operation["start"], operation["end"]),
    )
    for previous, current in zip(replacements, replacements[1:], strict=False):
        if current["start"] < previous["end"]:
            return _build_overlapping_edits_error(previous, current)

    insertions = [operation for operation in operations if operation["end"] == operation["start"]]
    for insertion in insertions:
        for replacement in replacements:
            if replacement["start"] < insertion["start"] < replacement["end"]:
                return _build_overlapping_edits_error(replacement, insertion)
    return None


def _join_snapshot_insertions(insertions: list[dict[str, Any]]) -> str:
    """Preserve edit order while keeping line-relative insertions on separate lines."""
    chunks: list[str] = []
    previous_line_relative = False
    for insertion in sorted(insertions, key=lambda operation: operation["order"]):
        text = str(insertion["newText"])
        line_relative = bool(insertion.get("line_relative"))
        if (
            chunks
            and (previous_line_relative or line_relative)
            and chunks[-1]
            and text
            and not chunks[-1].endswith(("\n", "\r"))
            and not text.startswith(("\n", "\r"))
        ):
            text = "\n" + text
        chunks.append(text)
        previous_line_relative = line_relative
    return "".join(chunks)


def _apply_snapshot_operations(content: str, operations: list[dict[str, Any]]) -> str:
    updated = content
    offsets = sorted({operation["start"] for operation in operations}, reverse=True)
    for offset in offsets:
        group = [operation for operation in operations if operation["start"] == offset]
        replacements = [operation for operation in group if operation["end"] > operation["start"]]
        insertions = [operation for operation in group if operation["end"] == operation["start"]]

        if replacements:
            replacement = replacements[0]
            updated = updated[:offset] + replacement["newText"] + updated[replacement["end"]:]

        insertion_text = _join_snapshot_insertions(insertions)
        if insertion_text:
            updated = updated[:offset] + insertion_text + updated[offset:]
    return updated


def _append_snapshot_operation(
    content: str,
    insertion: str,
    *,
    operations: list[dict[str, Any]],
    edit_index: int,
) -> dict[str, Any]:
    append_at = len(content)
    return {
        "start": append_at,
        "end": append_at,
        "newText": insertion,
        "edit_index": edit_index,
        "order": len(operations),
        "line_number": content.count("\n") + 1,
        "line_relative": False,
    }


async def _apply_edits_sequence(
    *,
    content: str,
    edits: list[Any],
    allow_fuzzy_match: bool,
    next_call_base: dict[str, Any] | None = None,
) -> tuple[str | None, int, list[int], list[dict[str, Any]], dict[str, Any] | None]:
    # Resolve every target against the same original snapshot that file_ops.read exposes.
    # Applying line-changing edits must not move the coordinate system for later edits in
    # the same call; operations are applied from the bottom of the snapshot upward.
    snapshot_content = content
    edit_line_numbers: list[int] = []
    total_replacements = 0
    auto_corrections: list[dict[str, Any]] = []
    normalized_edits: list[dict[str, Any]] = []
    operations: list[dict[str, Any]] = []

    for i, edit in enumerate(edits, 1):
        normalized_edit, parse_error = _parse_edit_payload(edit, i)
        if parse_error:
            return None, 0, [], [], parse_error
        assert normalized_edit is not None
        normalized_edits.append(normalized_edit)

    for i, edit in enumerate(normalized_edits, 1):
        op = str(edit.get("op") or "replace")
        if op == "append":
            operation = _append_snapshot_operation(
                snapshot_content,
                str(edit.get("content") or ""),
                operations=operations,
                edit_index=i,
            )
            operations.append(operation)
            edit_line_numbers.append(operation["line_number"])
            total_replacements += 1
            continue

        old_text = str(edit.get("oldText") or "")
        new_text = str(edit.get("newText") or "")
        replace_all = bool(edit.get("replace_all", False))
        target_line = edit.get("line") if isinstance(edit.get("line"), int) else None
        target_field = "anchor" if op in {"insert_before", "insert_after"} else "oldText"

        if edit.get("line_insert") is True:
            target_line = edit.get("line") if isinstance(edit.get("line"), int) else None
            if target_line is None:
                return None, 0, [], [], {
                    "error": f"edits[{i - 1}].line is required for line insert.",
                    "error_code": FS_VALIDATION_FAILED,
                    "detail": {"field": f"edits[{i - 1}].line", "expected": "positive integer"},
                }
            offsets = _line_start_offsets(snapshot_content)
            if target_line < 1 or target_line > len(offsets):
                return None, 0, [], [], _build_line_insert_out_of_range_error(snapshot_content, target_line, i)
            if op == "insert_before":
                insert_at = offsets[target_line - 1]
                line_number = target_line
            else:
                insert_at = offsets[target_line] if target_line < len(offsets) else len(snapshot_content)
                line_number = min(target_line + 1, len(offsets))
            operations.append({
                "start": insert_at,
                "end": insert_at,
                "newText": _normalize_line_insertion(
                    snapshot_content,
                    insert_at,
                    str(edit.get("content") or ""),
                ),
                "edit_index": i,
                "order": len(operations),
                "line_number": line_number,
                "line_relative": True,
            })
            edit_line_numbers.append(line_number)
            total_replacements += 1
            continue

        actual_old_text, match_count, auto_correction, match_error = await _resolve_match_target(
            content=snapshot_content,
            old_text=old_text,
            allow_fuzzy_match=allow_fuzzy_match,
            edit_index=i,
            target_line=target_line,
            target_field=target_field,
            edits=normalized_edits,
            next_call_base=next_call_base,
        )
        if match_error:
            return None, 0, [], [], match_error
        assert actual_old_text is not None

        if match_count > 1 and not replace_all and target_line is None:
            positions = find_all_match_positions(snapshot_content, actual_old_text)
            duplicate_indices = _duplicate_identical_edit_indices(normalized_edits, edit, i)
            return None, 0, [], [], _build_multi_match_error(
                actual_old_text,
                match_count,
                positions,
                i,
                duplicate_identical_edit_indices=duplicate_indices,
                new_text=new_text,
                target_field=target_field,
                edits=normalized_edits,
                next_call_base=next_call_base,
            )

        if edit.get("anchor_insert") is True:
            matches = _find_match_starts(snapshot_content, actual_old_text)
            if target_line is not None:
                matches = [match for match in matches if match["line"] == target_line]
            if not replace_all:
                matches = matches[:1]
            for match in matches:
                insert_at, edit_line_number = _anchor_insert_point(
                    snapshot_content,
                    match_offset=match["offset"],
                    anchor_text=actual_old_text,
                    op=op,
                )
                operations.append({
                    "start": insert_at,
                    "end": insert_at,
                    "newText": _normalize_line_insertion(snapshot_content, insert_at, new_text),
                    "edit_index": i,
                    "order": len(operations),
                    "line_number": edit_line_number,
                    "line_relative": True,
                })
                edit_line_numbers.append(edit_line_number)
                total_replacements += 1
            if auto_correction:
                auto_corrections.append(auto_correction)
            continue

        matches = _find_non_overlapping_match_starts(snapshot_content, actual_old_text) if replace_all else _find_match_starts(snapshot_content, actual_old_text)
        if target_line is not None and not replace_all:
            matches = [match for match in matches if match["line"] == target_line]
        selected_matches = matches if replace_all else matches[:1]
        for match in selected_matches:
            start = match["offset"]
            operations.append({
                "start": start,
                "end": start + len(actual_old_text),
                "newText": new_text,
                "edit_index": i,
                "order": len(operations),
                "line_number": match["line"],
            })
            edit_line_numbers.append(match["line"])
            total_replacements += 1
        if auto_correction:
            auto_corrections.append(auto_correction)

    overlap_error = _validate_snapshot_operations(operations)
    if overlap_error:
        return None, 0, [], [], overlap_error

    return _apply_snapshot_operations(snapshot_content, operations), total_replacements, edit_line_numbers, auto_corrections, None


@filesystem_public_handler(default_view="compact")
async def edit_file(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """파일 편집 using bounded text edit operations with optional fuzzy matching."""
    file_service = FileService.from_context(context)
    path = params.get("path")
    edits = params.get("edits", [])
    encoding, encoding_error = parse_text_encoding_param(
        params.get("encoding", "auto"),
        default="auto",
        allow_auto=True,
    )
    if encoding_error:
        return encoding_error
    dry_run = coerce_bool(params.get("dry_run", False), False)
    skip_validation = coerce_bool(params.get("skip_validation", False), False)
    allow_fuzzy_match = coerce_bool(params.get("allow_fuzzy_match", False), False)
    expected_version, expected_error = parse_expected_file_version(params.get(EXPECTED_FILE_VERSION_PARAM))
    if expected_error:
        return expected_error

    reason, reason_error = normalize_mutation_reason(params.get("reason", MISSING_MUTATION_REASON))
    if reason_error:
        return reason_error

    if not path:
        return {
            "error": "Path is required",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "path", "expected": "non-empty string"},
        }
    if not edits:
        return {
            "error": "No edits provided",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "edits", "expected": "non-empty array"},
        }

    try:
        path_obj, path_error = await _resolve_existing_path(file_service, str(path))
        if path_error:
            return path_error
        assert path_obj is not None
        stable_bytes, _ = await _load_stable_file_bytes(file_service, path_obj)
        if expected_version is not None and file_version(stable_bytes) != expected_version:
            return file_changed_error(path=path_obj, expected=expected_version, current=stable_bytes)
        try:
            text_file = load_text_file_representation(stable_bytes, preferred_encoding=encoding)
        except ValueError as decode_error:
            return {
                "error": str(decode_error),
                "error_code": FS_VALIDATION_FAILED,
                "detail": {
                    "field": "encoding",
                    "path": str(path_obj),
                    "encoding": encoding,
                },
            }
        original_content = text_file.normalized_text
        next_call_base = {"action": "edit", "path": str(path_obj)}

        if reason:
            next_call_base["reason"] = reason
        if dry_run:
            next_call_base["dry_run"] = True

        content, total_replacements, edit_line_numbers, auto_corrections, edit_error = await _apply_edits_sequence(
            content=original_content,
            edits=edits,
            allow_fuzzy_match=allow_fuzzy_match,
            next_call_base=next_call_base,
        )
        if edit_error:
            return edit_error
        assert content is not None

        if not dry_run:
            latest_bytes, _ = await _load_stable_file_bytes(file_service, path_obj)
            if expected_version is not None and latest_bytes != stable_bytes:
                # A version-guarded edit never rebases onto someone else's change.
                return file_changed_error(path=path_obj, expected=expected_version, current=latest_bytes)
            latest_text_file = load_text_file_representation(
                latest_bytes,
                preferred_encoding=text_file.encoding,
            )
            latest_original_content = latest_text_file.normalized_text
            (
                content,
                total_replacements,
                edit_line_numbers,
                auto_corrections,
                edit_error,
            ) = await _apply_edits_sequence(
                content=latest_original_content,
                edits=edits,
                allow_fuzzy_match=allow_fuzzy_match,
                next_call_base=next_call_base,
            )
            if edit_error:
                return edit_error
            assert content is not None
            original_content = latest_original_content
            text_file = latest_text_file
            written_bytes = serialize_normalized_text(
                content,
                newline=text_file.newline,
                encoding=text_file.encoding,
            )
            recovery = active_recovery()
            if recovery is not None:
                receipt = await recovery.execute({path_obj: written_bytes})
            elif expected_version is not None:
                if not await file_service.write_bytes_if_unchanged(path_obj, expected=latest_bytes, content=written_bytes):
                    current = await file_service.read_bytes(path_obj) if await file_service.exists(path_obj) else None
                    return file_changed_error(path=path_obj, expected=expected_version, current=current)
            else:
                await file_service.write_bytes(path_obj, written_bytes)

        result = _build_edit_result(
            path=path_obj,
            edits_count=len(edits),
            total_replacements=total_replacements,
            changed=content != original_content,
            dry_run=dry_run,
            auto_corrections=auto_corrections,
        )
        result["encoding"] = text_file.encoding
        if not dry_run:
            result[FILE_VERSION_FIELD] = file_version(written_bytes)
            if recovery is not None:
                result.update(receipt)
        validation_result = _attach_validation_result(
            result=result,
            content=content,
            path=path_obj,
            skip_validation=skip_validation,
            dry_run=dry_run,
        )

        attach_file_diff(
            result,
            build_file_diff(
                operation="edit",
                dry_run=dry_run,
                files=[
                    build_file_diff_file(
                        path=path_obj,
                        before=original_content,
                        after=content,
                        replacements=total_replacements,
                    )
                ],
            ),
        )

        if not dry_run:
            await _emit_edit_event(
                context=context,
                path=path_obj,
                content=content,
                edits_count=len(edits),
                replacements=total_replacements,
                validation_result=validation_result,
                auto_corrections=auto_corrections,
                reason=reason,
            )

        on_disk_size = utf8_size(content)
        if not dry_run:
            try:
                on_disk_stat = await file_service.stat(path_obj)
                on_disk_size = int(on_disk_stat["size"])
            except Exception:
                on_disk_size = utf8_size(content)
        apply_size_fields(
            result,
            on_disk_bytes=on_disk_size,
            normalized_utf8_bytes=utf8_size(content),
        )

        return result
    except Exception as e:
        logger.error("Error editing file: %s", e)
        fs_error = coerce_filesystem_error(e, default_code=FS_INTERNAL_ERROR)
        detail = dict(fs_error.data or {})
        detail.setdefault("field", "path")
        if path:
            detail.setdefault("path", str(path))
        return {"error": fs_error.error_message, "error_code": fs_error.error_code, "detail": detail}


__all__ = [
    "edit_file",
]
