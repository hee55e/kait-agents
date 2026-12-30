"""Filesystem reading: single-file read handler."""

from __future__ import annotations

import io
from collections import deque
from pathlib import Path
from typing import Any

from kait_os_main.core.filesystem import FileService

from ..contracts import attach_contract_meta_with_guard, filesystem_public_handler
from ..core.access import attach_mount_origin, build_path_error_payload, resolve_accessible_path
from ..core.file_version import FILE_VERSION_FIELD, file_version
from ..management.common import get_path_not_found_hint
from ..core.limits import build_limit_guard
from ..core.params import coerce_bool, parse_text_encoding_param
from ..core.size_fields import apply_size_fields, utf8_size
from .common import (
    build_binary_preview_payload,
    build_text_preview_from_byte_windows,
    iter_decoded_lines,
    normalize_text_newlines,
    read_limited_head_tail_bytes,
    trim_text_to_max_bytes,
)

_VALID_READ_MODES = {"auto", "preview", "range", "full", "head", "tail"}
# `page` resolved to `range` unconditionally: same line offset/limit, same slice,
# same guards, differing only in the reported label. The name also implied a
# page-number pagination it never had, so `offset=2` read line 3 rather than a
# second page. Keep accepting it so existing callers do not break, but normalize
# it instead of advertising a second name for one mode.
_READ_MODE_COMPAT_ALIASES = {"page": "range"}


def _validation_error(
    *,
    field: str,
    message: str,
    expected: str,
    mode: str | None = None,
    provided: Any | None = None,
) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "field": field,
        "expected": expected,
    }
    if mode:
        detail["mode"] = mode
    if provided is not None:
        detail["provided"] = provided
    payload: dict[str, Any] = {
        "error": message,
        "error_code": "FS_VALIDATION_FAILED",
        "detail": detail,
        "field": field,
        "expected": expected,
    }
    if mode:
        payload["mode"] = mode
    if provided is not None:
        payload["provided"] = provided
    return payload


def _parse_int_param(
    name: str,
    value: Any,
    *,
    default: int | None = None,
) -> tuple[int | None, dict[str, Any] | None]:
    if value is None:
        return default, None

    try:
        parsed = int(value)
    except Exception:
        return None, _validation_error(
            field=name,
            message=f"{name} must be an integer.",
            expected="integer",
            provided=value,
        )

    return parsed, None


def _parse_read_mode(mode_value: Any) -> tuple[str, dict[str, Any] | None, list[str]]:
    mode = str(mode_value or "auto").strip().lower()
    aliased_mode = _READ_MODE_COMPAT_ALIASES.get(mode)
    if aliased_mode is not None:
        return aliased_mode, None, [
            f"mode={mode} is an alias of {aliased_mode} mode; "
            f"offset and limit are line-based, so use mode={aliased_mode} directly."
        ]
    if mode not in _VALID_READ_MODES:
        return "", _validation_error(
            field="mode",
            message=(
                "mode must be one of: auto, preview, range, full, head, tail. "
                "Examples: {'mode':'preview','max_lines':120}, {'mode':'range','offset':100,'limit':100}, "
                "{'mode':'head','limit':50}, {'mode':'tail','limit':50}."
            ),
            expected="auto|preview|range|full|head|tail",
            provided=mode_value,
        ), []
    return mode, None, []


def _validate_min_int(
    *,
    field: str,
    value: int | None,
    minimum: int,
    mode: str,
) -> dict[str, Any] | None:
    if value is None:
        return None
    if value < minimum:
        return _validation_error(
            field=field,
            message=f"{field} must be >= {minimum}.",
            expected=f"integer >= {minimum}",
            mode=mode,
            provided=value,
        )
    return None


def _ignored_param_warning(field: str, *, mode: str, reason: str | None = None) -> str:
    if reason:
        return f"{field} is ignored in {mode} mode ({reason})."
    return f"{field} is ignored in {mode} mode."


def _mode_tag(mode: str) -> str:
    return mode


def _coerce_line_numbers(value: Any) -> bool:
    if value is None:
        return True
    return coerce_bool(value, True)


def _format_cat_n_lines(lines: list[str], *, start_line: int) -> str:
    line_number = max(1, int(start_line or 1))
    return "".join(f"{line_number + index}\t{line}" for index, line in enumerate(lines))


def _format_cat_n_content(
    content: str,
    *,
    start_line: int,
    truncation_info: dict[str, Any] | None = None,
    total_lines: int | None = None,
) -> str:
    if not content:
        return ""
    lines = content.splitlines(True)
    info = truncation_info if isinstance(truncation_info, dict) else {}
    mode = str(info.get("mode") or "").strip().lower()
    if mode in {"preview", "max_nodes"} and isinstance(total_lines, int):
        head_count = int(info.get("head_lines") or 0)
        tail_count = int(info.get("tail_lines") or 0)
        if head_count > 0 and tail_count > 0 and len(lines) >= head_count + tail_count:
            head = _format_cat_n_lines(lines[:head_count], start_line=1)
            middle = "".join(lines[head_count: len(lines) - tail_count])
            tail_start = max(1, total_lines - tail_count + 1)
            tail = _format_cat_n_lines(lines[-tail_count:], start_line=tail_start)
            return f"{head}{middle}{tail}"
    return _format_cat_n_lines(lines, start_line=start_line)


def _infer_content_start_line(
    *,
    effective_mode: str,
    offset: int,
    total_lines: int | None,
    returned_lines: int,
) -> int:
    if effective_mode == "range":
        return max(1, offset + 1)
    if effective_mode == "tail" and isinstance(total_lines, int) and total_lines > 0:
        return max(1, total_lines - max(0, returned_lines) + 1)
    return 1


def _apply_line_numbered_content(
    payload: dict[str, Any],
    *,
    line_numbers: bool,
    start_line: int,
) -> None:
    if payload.get("binary") is True:
        return
    content = payload.get("content")
    if not isinstance(content, str):
        return
    payload["line_numbers"] = bool(line_numbers)
    payload["content_format"] = "cat_n" if line_numbers else "plain"
    payload["start_line"] = max(1, int(start_line or 1))
    if line_numbers:
        total_lines = payload.get("total_lines")
        payload["content"] = _format_cat_n_content(
            content,
            start_line=payload["start_line"],
            truncation_info=payload.get("truncation_info") if isinstance(payload.get("truncation_info"), dict) else None,
            total_lines=total_lines if isinstance(total_lines, int) else None,
        )


def _attach_mode_resolution(
    payload: dict[str, Any],
    *,
    requested_mode: str,
    effective_mode: str,
) -> None:
    if requested_mode == effective_mode:
        return

    payload["request_mode"] = requested_mode
    payload["effective_mode"] = effective_mode


def _with_mode(error_payload: dict[str, Any], *, mode: str) -> dict[str, Any]:
    tagged = dict(error_payload)
    tagged.setdefault("mode", _mode_tag(mode))
    return tagged


def _resolve_effective_mode(
    *,
    mode: str,
    offset: int,
    limit_value: int | None,
    max_lines: int | None,
) -> tuple[str, list[str]]:
    if mode != "auto":
        return mode, []

    if offset > 0 or limit_value is not None:
        warnings: list[str] = []
        if max_lines is not None:
            warnings.append("max_lines is ignored when auto mode resolves to range mode.")
        return "range", warnings

    if max_lines is not None:
        return "preview", []

    return "full", []


def _resolve_line_budget(
    *,
    limit_value: int | None,
    max_lines: int | None,
    line_cap: int,
    default_value: int,
) -> int:
    base = limit_value
    if base is None:
        base = max_lines
    if base is None:
        base = default_value
    return min(max(1, base), line_cap)


def _explicit_line_window_budget(
    *,
    mode: str,
    offset: int,
    limit_value: int | None,
    max_lines: int | None,
) -> int | None:
    effective_mode, _ = _resolve_effective_mode(
        mode=mode,
        offset=offset,
        limit_value=limit_value,
        max_lines=max_lines,
    )
    if effective_mode == "range":
        return limit_value
    if effective_mode in {"head", "tail"}:
        return max_lines if max_lines is not None else limit_value
    if effective_mode == "preview":
        return max_lines
    return None


def _explicit_max_nodes_provided(params: dict[str, Any]) -> bool:
    return params.get("max_nodes") is not None


def _honor_explicit_line_window_unless_guarded(
    guard,
    *,
    params: dict[str, Any],
    mode: str,
    offset: int,
    limit_value: int | None,
    max_lines: int | None,
) -> None:
    requested = _explicit_line_window_budget(
        mode=mode,
        offset=offset,
        limit_value=limit_value,
        max_lines=max_lines,
    )
    if requested is None or requested <= guard.max_nodes:
        return
    if _explicit_max_nodes_provided(params):
        return
    guard.max_nodes = requested


def _build_head_tail_preview(
    *,
    lines: list[str],
    total_lines: int,
    preview_lines: int,
    marker_suffix: str = "",
) -> tuple[str, int, int, int]:
    preview_budget = max(1, preview_lines)
    head_count = max(1, preview_budget // 2)
    tail_count = max(0, preview_budget - head_count)

    if head_count + tail_count > total_lines:
        head_count = min(head_count, total_lines)
        tail_count = max(0, total_lines - head_count)

    head_lines = lines[:head_count]
    tail_lines = lines[-tail_count:] if tail_count > 0 else []
    omitted = max(0, total_lines - head_count - tail_count)
    if omitted <= 0:
        return "".join(lines), head_count, tail_count, 0

    content = "".join(head_lines)
    content += f"\n... [{omitted} lines omitted{marker_suffix}] ...\n\n"
    content += "".join(tail_lines)
    return content, head_count, tail_count, omitted


async def _build_large_file_partial_result(
    fs,
    *,
    path: Path,
    encoding: str,
    file_size: int,
    max_total_bytes: int,
    normalize_newlines: bool,
) -> tuple[dict[str, Any], list[str], int]:
    head_raw, tail_raw, omitted_bytes = await read_limited_head_tail_bytes(
        fs,
        path,
        max_bytes=max_total_bytes,
        total_bytes=file_size,
    )
    decoded = build_text_preview_from_byte_windows(
        head_raw=head_raw,
        tail_raw=tail_raw,
        omitted_bytes=omitted_bytes,
        encoding=encoding,
        max_bytes=max_total_bytes,
        normalize_newlines=normalize_newlines,
    )
    if decoded is not None:
        content, returned_bytes = decoded
        result = {
            "path": str(path),
            "content": content,
            "encoding": encoding,
            "total_lines": len(content.splitlines()),
            "truncated": True,
            "truncation_info": {
                "mode": "bytes_limit",
                "returned_bytes": returned_bytes,
                "max_total_bytes": max_total_bytes,
                "omitted_bytes": omitted_bytes,
            },
        }
        apply_size_fields(
            result,
            on_disk_bytes=file_size,
            normalized_utf8_bytes=utf8_size(content),
        )
        return result, [], returned_bytes

    preview = build_binary_preview_payload(head_raw, encoding="hex")
    content_omitted = bool(preview["content_omitted"] or omitted_bytes > 0 or file_size > preview["preview_bytes"])
    payload = {
        "path": str(path),
        "content": preview["content"],
        "encoding": "binary",
        "binary": True,
        "preview_bytes": preview["preview_bytes"],
        "content_omitted": content_omitted,
    }
    apply_size_fields(
        payload,
        on_disk_bytes=file_size,
        normalized_utf8_bytes=file_size,
    )
    if content_omitted:
        payload["truncated"] = True
        payload["truncation_info"] = {
            "mode": "binary_bytes_limit",
            "returned_bytes": preview["preview_bytes"],
            "preview_bytes": preview["preview_bytes"],
            "max_total_bytes": max_total_bytes,
            "total_bytes": file_size,
            "omitted_bytes": omitted_bytes,
        }
    return (
        payload,
        [
            "Binary decode failed; returned compact hex preview only.",
            "To let the model see an image, audio, video or PDF file, use read_media_file or assets(action='perceive').",
        ],
        preview["preview_bytes"],
    )


def _select_content_for_read(
    *,
    lines: list[str],
    total_lines: int,
    mode: str,
    max_lines: int | None,
    offset: int,
    limit_value: int | None,
    line_cap: int,
) -> tuple[str, bool, dict[str, Any] | None, list[str], bool]:
    effective_mode, mode_warnings = _resolve_effective_mode(
        mode=mode,
        offset=offset,
        limit_value=limit_value,
        max_lines=max_lines,
    )
    warnings: list[str] = list(mode_warnings)

    if effective_mode == "full":
        if offset != 0:
            warnings.append("offset is ignored in full mode.")
        if limit_value is not None:
            warnings.append("limit is ignored in full mode.")
        if max_lines is not None:
            warnings.append("max_lines is ignored in full mode.")

    if effective_mode == "preview":
        if offset != 0:
            warnings.append("offset is ignored in preview mode.")
        if limit_value is not None:
            warnings.append("limit is ignored in preview mode.")

    if effective_mode == "range":
        if mode == "range" and max_lines is not None:
            warnings.append("max_lines is ignored in range mode.")
        requested_original = limit_value if limit_value is not None else max(0, total_lines - offset)
        requested = min(requested_original, line_cap)
        end_idx = min(offset + requested, total_lines)
        selected_lines = lines[offset:end_idx]
        content = "".join(selected_lines)
        has_more = end_idx < total_lines
        truncation_info = {
            "mode": effective_mode,
            "offset": offset,
            "limit": limit_value,
            "returned_lines": len(selected_lines),
            "total_lines": total_lines,
            "has_more": has_more,
        }
        truncated = requested_original > line_cap
        if requested_original > line_cap:
            warnings.append(f"Requested limit ({requested_original}) clipped to max_nodes ({line_cap}).")
        return content, truncated, truncation_info, warnings, True

    if effective_mode == "head":
        if offset != 0:
            warnings.append("offset is ignored in head mode.")
        head_limit = limit_value
        if max_lines is not None:
            if limit_value is not None:
                warnings.append("max_lines is mapped to limit for mode=head; explicit limit is ignored.")
            head_limit = max_lines
        if head_limit is not None and head_limit > line_cap:
            warnings.append(f"Requested line window ({head_limit}) clipped to max_nodes ({line_cap}).")
        head_budget = _resolve_line_budget(
            limit_value=head_limit,
            max_lines=None,
            line_cap=line_cap,
            default_value=line_cap,
        )
        selected = lines[:head_budget]
        content = "".join(selected)
        truncated = len(selected) < total_lines
        truncation_info = {
            "mode": "head",
            "requested_lines": head_budget,
            "returned_lines": len(selected),
            "total_lines": total_lines,
        }
        return content, truncated, truncation_info if truncated else None, warnings, False

    if effective_mode == "tail":
        if offset != 0:
            warnings.append("offset is ignored in tail mode.")
        tail_limit = limit_value
        if max_lines is not None:
            if limit_value is not None:
                warnings.append("max_lines is mapped to limit for mode=tail; explicit limit is ignored.")
            tail_limit = max_lines
        if tail_limit is not None and tail_limit > line_cap:
            warnings.append(f"Requested line window ({tail_limit}) clipped to max_nodes ({line_cap}).")
        tail_budget = _resolve_line_budget(
            limit_value=tail_limit,
            max_lines=None,
            line_cap=line_cap,
            default_value=line_cap,
        )
        selected = lines[-tail_budget:] if tail_budget > 0 else []
        content = "".join(selected)
        truncated = len(selected) < total_lines
        truncation_info = {
            "mode": "tail",
            "requested_lines": tail_budget,
            "returned_lines": len(selected),
            "total_lines": total_lines,
        }
        return content, truncated, truncation_info if truncated else None, warnings, False

    if effective_mode == "preview":
        requested_preview_lines = max_lines if max_lines is not None else line_cap
        if requested_preview_lines > line_cap:
            warnings.append(f"Requested max_lines ({requested_preview_lines}) clipped to max_nodes ({line_cap}).")
        preview_lines = min(requested_preview_lines, line_cap)
        if total_lines > preview_lines:
            content, head_lines, tail_lines, omitted = _build_head_tail_preview(
                lines=lines,
                total_lines=total_lines,
                preview_lines=preview_lines,
            )
            return (
                content,
                True,
                {
                    "mode": "preview",
                    "max_lines": preview_lines,
                    "head_lines": head_lines,
                    "tail_lines": tail_lines,
                    "omitted_lines": omitted,
                },
                warnings,
                False,
            )
        return "".join(lines), False, None, warnings, False

    if total_lines > line_cap:
        content, head_lines, tail_lines, omitted = _build_head_tail_preview(
            lines=lines,
            total_lines=total_lines,
            preview_lines=line_cap,
            marker_suffix=" by max_nodes",
        )
        warnings.append(f"max_nodes reached ({line_cap}). Returned preview instead of full file.")
        return (
            content,
            True,
            {
                "mode": "max_nodes",
                "max_nodes": line_cap,
                "head_lines": head_lines,
                "tail_lines": tail_lines,
                "omitted_lines": omitted,
            },
            warnings,
            False,
        )

    return "".join(lines), False, None, warnings, False


def _apply_output_byte_cap(
    *,
    content: str,
    encoding: str,
    max_total_bytes: int,
) -> tuple[str, bool, dict[str, Any] | None, list[str], int]:
    encoded = content.encode(encoding, errors="ignore")
    if len(encoded) <= max_total_bytes:
        return content, False, None, [], len(encoded)

    clipped, returned_bytes, _ = trim_text_to_max_bytes(
        content,
        encoding=encoding,
        max_bytes=max_total_bytes,
    )
    return (
        clipped,
        True,
        {
            "mode": "max_total_bytes",
            "returned_bytes": returned_bytes,
            "max_total_bytes": max_total_bytes,
        },
        [f"Output exceeded max_total_bytes ({max_total_bytes}); partial response returned."],
        returned_bytes,
    )


async def _build_large_file_mode_result(
    fs,
    *,
    path: Path,
    encoding: str,
    file_size: int,
    normalize_newlines: bool,
    mode: str,
    max_lines: int | None,
    offset: int,
    limit_value: int | None,
    line_numbers: bool,
    guard,
) -> tuple[dict[str, Any], bool, list[str], int, int] | None:
    effective_mode, mode_warnings = _resolve_effective_mode(
        mode=mode,
        offset=offset,
        limit_value=limit_value,
        max_lines=max_lines,
    )
    if effective_mode not in {"preview", "range", "head", "tail"}:
        return None

    warnings = list(mode_warnings)
    line_cap = max(1, guard.max_nodes)
    content = ""
    total_lines: int | None = None
    truncation_info: dict[str, Any] | None = None
    truncated = False
    paged = False

    try:
        if effective_mode == "head":
            if offset != 0:
                warnings.append("offset is ignored in head mode.")
            head_limit = limit_value
            if max_lines is not None:
                if limit_value is not None:
                    warnings.append("max_lines is mapped to limit for mode=head; explicit limit is ignored.")
                head_limit = max_lines
            if head_limit is not None and head_limit > line_cap:
                warnings.append(f"Requested line window ({head_limit}) clipped to max_nodes ({line_cap}).")
            head_budget = _resolve_line_budget(
                limit_value=head_limit,
                max_lines=None,
                line_cap=line_cap,
                default_value=line_cap,
            )
            selected: list[str] = []
            saw_more = False
            async for line in iter_decoded_lines(
                fs,
                path,
                encoding=encoding,
                normalize_newlines=normalize_newlines,
            ):
                if len(selected) < head_budget:
                    selected.append(line)
                    continue
                saw_more = True
                break
            content = "".join(selected)
            total_lines = len(selected) if not saw_more else None
            truncated = saw_more
            if truncated:
                truncation_info = {
                    "mode": "head",
                    "requested_lines": head_budget,
                    "returned_lines": len(selected),
                }

        elif effective_mode == "tail":
            if offset != 0:
                warnings.append("offset is ignored in tail mode.")
            tail_limit = limit_value
            if max_lines is not None:
                if limit_value is not None:
                    warnings.append("max_lines is mapped to limit for mode=tail; explicit limit is ignored.")
                tail_limit = max_lines
            if tail_limit is not None and tail_limit > line_cap:
                warnings.append(f"Requested line window ({tail_limit}) clipped to max_nodes ({line_cap}).")
            tail_budget = _resolve_line_budget(
                limit_value=tail_limit,
                max_lines=None,
                line_cap=line_cap,
                default_value=line_cap,
            )
            selected: deque[str] = deque(maxlen=tail_budget)
            scanned_lines = 0
            async for line in iter_decoded_lines(
                fs,
                path,
                encoding=encoding,
                normalize_newlines=normalize_newlines,
            ):
                scanned_lines += 1
                selected.append(line)
            content = "".join(selected)
            total_lines = scanned_lines
            truncated = scanned_lines > len(selected)
            if truncated:
                truncation_info = {
                    "mode": "tail",
                    "requested_lines": tail_budget,
                    "returned_lines": len(selected),
                }

        elif effective_mode == "range":
            if mode == "range" and max_lines is not None:
                warnings.append("max_lines is ignored in range mode.")
            requested_original = limit_value
            requested = line_cap
            if limit_value is not None:
                requested = min(limit_value, line_cap)
                if limit_value > line_cap:
                    warnings.append(f"Requested limit ({limit_value}) clipped to max_nodes ({line_cap}).")
                    truncated = True
            selected = []
            scanned_lines = 0
            has_more = False
            async for line in iter_decoded_lines(
                fs,
                path,
                encoding=encoding,
                normalize_newlines=normalize_newlines,
            ):
                current_index = scanned_lines
                scanned_lines += 1
                if current_index < offset:
                    continue
                if len(selected) < requested:
                    selected.append(line)
                    continue
                has_more = True
                break
            if requested_original is None and has_more:
                truncated = True
            content = "".join(selected)
            total_lines = scanned_lines if not has_more else None
            truncation_info = {
                "mode": effective_mode,
                "offset": offset,
                "limit": limit_value,
                "returned_lines": len(selected),
                "total_lines": total_lines,
                "has_more": has_more,
            }
            paged = True

        else:
            requested_preview_lines = max_lines if max_lines is not None else line_cap
            if requested_preview_lines > line_cap:
                warnings.append(f"Requested max_lines ({requested_preview_lines}) clipped to max_nodes ({line_cap}).")
            preview_lines = min(requested_preview_lines, line_cap)
            head_count = max(1, preview_lines // 2)
            tail_count = max(0, preview_lines - head_count)
            preview_buffer: list[str] = []
            tail_buffer: deque[str] = deque(maxlen=tail_count) if tail_count > 0 else deque()
            scanned_lines = 0
            async for line in iter_decoded_lines(
                fs,
                path,
                encoding=encoding,
                normalize_newlines=normalize_newlines,
            ):
                scanned_lines += 1
                if len(preview_buffer) < preview_lines:
                    preview_buffer.append(line)
                if tail_count > 0:
                    tail_buffer.append(line)
            total_lines = scanned_lines
            if scanned_lines > preview_lines:
                omitted = max(0, scanned_lines - head_count - len(tail_buffer))
                content = "".join(preview_buffer[:head_count])
                content += f"\n... [{omitted} lines omitted] ...\n\n"
                content += "".join(tail_buffer)
                truncated = True
                truncation_info = {
                    "mode": "preview",
                    "max_lines": preview_lines,
                    "head_lines": head_count,
                    "tail_lines": len(tail_buffer),
                    "omitted_lines": omitted,
                }
            else:
                content = "".join(preview_buffer)
    except UnicodeDecodeError:
        return None

    content, byte_truncated, byte_info, byte_warnings, returned_bytes = _apply_output_byte_cap(
        content=content,
        encoding=encoding,
        max_total_bytes=guard.max_total_bytes,
    )
    warnings.extend(byte_warnings)
    if byte_truncated:
        truncated = True
        truncation_info = byte_info

    result: dict[str, Any] = {
        "path": str(path),
        "content": content,
        "encoding": encoding,
    }
    if total_lines is not None:
        result["total_lines"] = total_lines
    returned_line_count = len(content.splitlines())
    if paged:
        result["paged"] = True
        result["truncated"] = bool(truncated)
    elif truncated:
        result["truncated"] = True
    if truncation_info and (truncated or paged):
        result["truncation_info"] = truncation_info
    _attach_mode_resolution(
        result,
        requested_mode=mode,
        effective_mode=effective_mode,
    )
    _apply_line_numbered_content(
        result,
        line_numbers=line_numbers,
        start_line=_infer_content_start_line(
            effective_mode=effective_mode,
            offset=offset,
            total_lines=total_lines,
            returned_lines=returned_line_count,
        ),
    )
    apply_size_fields(
        result,
        on_disk_bytes=file_size,
        normalized_utf8_bytes=utf8_size(result.get("content", "")),
    )
    return result, truncated, warnings, returned_line_count, returned_bytes


async def _validate_read_file_target(file_service: FileService, fs, path: Path) -> dict[str, Any] | None:
    if not await fs.exists(path):
        hint = await get_path_not_found_hint(file_service, path)
        return build_path_error_payload(
            error_code="FS_NOT_FOUND",
            message=f"File does not exist: {path}",
            path=path,
            hint=hint or None,
            next_action="path_fix",
            remediation="Use an existing path.",
        )
    if not await fs.is_file(path):
        return build_path_error_payload(
            error_code="FS_NOT_FILE",
            message=f"Path is not a readable file: {path}",
            path=path,
            hint="Use action=stat for metadata, or discovery.list for directory contents.",
            next_action="use_stat_or_discovery_list",
        )
    return None


async def _handle_large_file_if_needed(
    fs,
    *,
    path: Path,
    encoding: str,
    file_size: int,
    normalize_newlines: bool,
    mode: str,
    max_lines: int | None,
    offset: int,
    limit_value: int | None,
    line_numbers: bool,
    guard,
) -> dict[str, Any] | None:
    if file_size <= guard.max_total_bytes:
        return None

    effective_mode, _ = _resolve_effective_mode(
        mode=mode,
        offset=offset,
        limit_value=limit_value,
        max_lines=max_lines,
    )

    streamed_result = await _build_large_file_mode_result(
        fs,
        path=path,
        encoding=encoding,
        file_size=file_size,
        normalize_newlines=normalize_newlines,
        mode=mode,
        max_lines=max_lines,
        offset=offset,
        limit_value=limit_value,
        line_numbers=line_numbers,
        guard=guard,
    )
    if streamed_result is not None:
        streamed_payload, streamed_truncated, streamed_warnings, returned_lines, returned_bytes = streamed_result
        _attach_mode_resolution(
            streamed_payload,
            requested_mode=mode,
            effective_mode=effective_mode,
        )
        guard.try_consume(add_nodes=returned_lines, add_bytes=returned_bytes, add_results=1)
        return attach_contract_meta_with_guard(
            streamed_payload,
            guard=guard,
            warnings=[
                (
                    f"Requested file size ({file_size} bytes) exceeds max_total_bytes ({guard.max_total_bytes}); "
                    "used streamed line-window read to preserve the requested mode."
                ),
                *streamed_warnings,
            ],
            truncated=streamed_truncated,
        )

    warnings = [
        f"Requested file size ({file_size} bytes) exceeds max_total_bytes ({guard.max_total_bytes}). Returning partial content.",
    ]
    partial_result, partial_warnings, consumed_bytes = await _build_large_file_partial_result(
        fs,
        path=path,
        encoding=encoding,
        file_size=file_size,
        max_total_bytes=guard.max_total_bytes,
        normalize_newlines=normalize_newlines,
    )
    _attach_mode_resolution(
        partial_result,
        requested_mode=mode,
        effective_mode=effective_mode,
    )
    guard.try_consume(add_nodes=1, add_bytes=consumed_bytes, add_results=1)
    return attach_contract_meta_with_guard(
        partial_result,
        guard=guard,
        warnings=warnings + partial_warnings,
        truncated=True,
    )


async def _read_lines_or_binary_result(
    fs,
    *,
    path: Path,
    encoding: str,
    normalize_newlines: bool,
    guard,
) -> tuple[list[str], dict[str, Any] | None, str]:
    # One read feeds both the text and file_sha256, so the version describes
    # exactly the bytes the caller is shown.
    content = await fs.read_bytes(path)
    version = file_version(content)
    try:
        # Same decoding as Path.read_text: codec + universal newlines.
        content_text = io.TextIOWrapper(io.BytesIO(content), encoding=encoding).read()
        content_text = normalize_text_newlines(content_text, normalize_newlines)
        return content_text.splitlines(True), None, version
    except UnicodeDecodeError:
        guard.try_consume(add_nodes=1, add_bytes=len(content), add_results=1)
        preview = build_binary_preview_payload(content, encoding="hex")
        payload = {
            "path": str(path),
            "content": preview["content"],
            "encoding": "binary",
            "binary": True,
            "preview_bytes": preview["preview_bytes"],
            "content_omitted": preview["content_omitted"],
            FILE_VERSION_FIELD: version,
        }
        apply_size_fields(
            payload,
            on_disk_bytes=len(content),
            normalized_utf8_bytes=len(content),
        )
        warnings = [
            "Binary file detected; returned compact hex preview only.",
            "To let the model see an image, audio, video or PDF file, use read_media_file or assets(action='perceive').",
        ]
        if preview["content_omitted"]:
            payload["truncated"] = True
            payload["truncation_info"] = {
                "mode": "binary_preview",
                "preview_bytes": preview["preview_bytes"],
                "total_bytes": preview["total_bytes"],
            }
        return [], attach_contract_meta_with_guard(
            payload,
            guard=guard,
            warnings=warnings,
            truncated=bool(preview["content_omitted"] or guard.truncated),
        ), version


def _build_text_read_result(
    *,
    path: Path,
    encoding: str,
    file_size: int,
    lines: list[str],
    mode: str,
    max_lines: int | None,
    offset: int,
    limit_value: int | None,
    line_numbers: bool,
    guard,
) -> tuple[dict[str, Any], bool, list[str], int, int]:
    total_lines = len(lines)
    line_cap = max(1, guard.max_nodes)
    content, truncated, truncation_info, warnings, paged = _select_content_for_read(
        lines=lines,
        total_lines=total_lines,
        mode=mode,
        max_lines=max_lines,
        offset=offset,
        limit_value=limit_value,
        line_cap=line_cap,
    )
    content, byte_truncated, byte_info, byte_warnings, returned_bytes = _apply_output_byte_cap(
        content=content,
        encoding=encoding,
        max_total_bytes=guard.max_total_bytes,
    )
    warnings.extend(byte_warnings)
    if byte_truncated:
        truncated = True
        truncation_info = byte_info

    result = {
        "path": str(path),
        "content": content,
        "encoding": encoding,
        "total_lines": total_lines,
    }
    if paged:
        result["paged"] = True
        result["truncated"] = bool(truncated)
    elif truncated:
        result["truncated"] = True

    if truncation_info and (truncated or paged):
        result["truncation_info"] = truncation_info
    effective_mode, _ = _resolve_effective_mode(
        mode=mode,
        offset=offset,
        limit_value=limit_value,
        max_lines=max_lines,
    )
    _attach_mode_resolution(
        result,
        requested_mode=mode,
        effective_mode=effective_mode,
    )
    returned_lines = int((truncation_info or {}).get("returned_lines") or len(content.splitlines()))
    _apply_line_numbered_content(
        result,
        line_numbers=line_numbers,
        start_line=_infer_content_start_line(
            effective_mode=effective_mode,
            offset=offset,
            total_lines=total_lines,
            returned_lines=returned_lines,
        ),
    )
    apply_size_fields(
        result,
        on_disk_bytes=file_size,
        normalized_utf8_bytes=utf8_size(result.get("content", "")),
    )
    return result, truncated, warnings, returned_lines, returned_bytes


@filesystem_public_handler(
    default_view="compact",
    allowed_params=(
        "max_nodes",
        "max_total_bytes",
        "time_budget_ms",
        "max_results",
        "profile",
        "view",
        "include_normalized_size",
        "max_output_chars",
        "line_numbers",
    ),
)
async def read_file(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """?뚯씪 ?쎄린 (?ъ슜?먮퀎 沅뚰븳)."""
    path = params.get("path")
    requested_path = str(path) if path else ""
    encoding, encoding_error = parse_text_encoding_param(params.get("encoding", "utf-8"), default="utf-8")
    if encoding_error:
        return encoding_error
    mode, mode_error, mode_alias_warnings = _parse_read_mode(params.get("mode", "auto"))
    if mode_error:
        return mode_error

    offset, offset_error = _parse_int_param("offset", params.get("offset", 0), default=0)
    limit_value, limit_error = _parse_int_param("limit", params.get("limit"))
    max_lines, max_lines_error = _parse_int_param("max_lines", params.get("max_lines"))
    validation_mode = _mode_tag(mode)
    param_warnings: list[str] = list(mode_alias_warnings)

    if mode in {"auto", "range"}:
        if offset_error:
            return _with_mode(offset_error, mode=mode)
        if limit_error:
            return _with_mode(limit_error, mode=mode)
        offset_min_error = _validate_min_int(
            field="offset",
            value=offset,
            minimum=0,
            mode=validation_mode,
        )
        if offset_min_error:
            return offset_min_error
        limit_min_error = _validate_min_int(
            field="limit",
            value=limit_value,
            minimum=1,
            mode=validation_mode,
        )
        if limit_min_error:
            return limit_min_error
    else:
        if offset_error:
            param_warnings.append(
                _ignored_param_warning("offset", mode=mode, reason="value is not an integer"),
            )
            offset = 0
        if limit_error:
            param_warnings.append(
                _ignored_param_warning("limit", mode=mode, reason="value is not an integer"),
            )
            limit_value = None
        if mode in {"head", "tail"} and limit_value is not None and limit_value < 1:
            param_warnings.append(
                _ignored_param_warning("limit", mode=mode, reason="use max_lines >= 1"),
            )
            limit_value = None

    if mode in {"auto", "preview", "head", "tail"}:
        if max_lines_error:
            return _with_mode(max_lines_error, mode=mode)
        max_lines_min_error = _validate_min_int(
            field="max_lines",
            value=max_lines,
            minimum=1,
            mode=validation_mode,
        )
        if max_lines_min_error:
            return max_lines_min_error
    elif max_lines_error:
        param_warnings.append(
            _ignored_param_warning("max_lines", mode=mode, reason="value is not an integer"),
        )

    normalize_newlines = coerce_bool(params.get("normalize_newlines", True), True)
    line_numbers = _coerce_line_numbers(params.get("line_numbers"))

    if mode == "preview":
        raw_offset = params.get("offset")
        if raw_offset not in (None, 0):
            param_warnings.append(_ignored_param_warning("offset", mode=mode))
        raw_limit = params.get("limit")
        if raw_limit is not None:
            param_warnings.append(_ignored_param_warning("limit", mode=mode))


    if not path:
        return _validation_error(
            field="path",
            message="Path is required. Provide an absolute file path from list_allowed_directories or a workspace-relative path.",
            expected="non-empty string",
            mode=validation_mode,
        )

    file_service = FileService.from_context(context)
    fs = file_service.fs
    guard = build_limit_guard(params, tool_name="read_file")
    _honor_explicit_line_window_unless_guarded(
        guard,
        params=params,
        mode=mode,
        offset=offset or 0,
        limit_value=limit_value,
        max_lines=max_lines,
    )

    path_obj, path_error = await resolve_accessible_path(
        file_service,
        path,
        require_exists=True,
        require_file=True,
        capability="read",
        not_file_error=f"Path is not a readable file: {path}",
    )
    if path_error:
        return path_error
    assert path_obj is not None
    mount_origin = await file_service.resolve_mount_metadata(requested_path, capability="read")

    stat = await fs.stat(path_obj)
    file_size = int(stat["size"])
    effective_mode, _ = _resolve_effective_mode(
        mode=mode,
        offset=offset or 0,
        limit_value=limit_value,
        max_lines=max_lines,
    )
    large_file_result = await _handle_large_file_if_needed(
        fs,
        path=path_obj,
        encoding=encoding,
        file_size=file_size,
        normalize_newlines=normalize_newlines,
        mode=mode,
        max_lines=max_lines,
        offset=offset or 0,
        limit_value=limit_value,
        line_numbers=line_numbers,
        guard=guard,
    )
    if large_file_result is not None:
        return attach_mount_origin(large_file_result, mount_origin)

    target_error = await _validate_read_file_target(file_service, fs, path_obj)
    if target_error:
        return target_error

    lines, binary_result, version = await _read_lines_or_binary_result(
        fs,
        path=path_obj,
        encoding=encoding,
        normalize_newlines=normalize_newlines,
        guard=guard,
    )
    if binary_result is not None:
        return attach_mount_origin(binary_result, mount_origin)

    total_lines = len(lines)
    text_result, truncated, warnings, line_cap, returned_bytes = _build_text_read_result(
        path=path_obj,
        encoding=encoding,
        file_size=file_size,
        lines=lines,
        mode=mode,
        max_lines=max_lines,
        offset=offset or 0,
        limit_value=limit_value,
        line_numbers=line_numbers,
        guard=guard,
    )
    text_result[FILE_VERSION_FIELD] = version
    guard.try_consume(
        add_nodes=min(total_lines, line_cap),
        add_bytes=returned_bytes,
        add_results=1,
    )
    return attach_mount_origin(
        attach_contract_meta_with_guard(
            text_result,
            guard=guard,
            warnings=param_warnings + warnings,
            truncated=truncated or guard.truncated,
        ),
        mount_origin,
    )


