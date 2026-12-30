"""Filesystem result presentation helpers.

These helpers keep SSOT envelope contracts in handler outputs while allowing
consumer layers (tool_result rendering/history text blocks) to show only
operator-relevant payload fields.
"""

from __future__ import annotations

import hashlib

from kait_os_main.core.common.tool_result_presentation import prune_null_values

from .envelope import FS_CONTRACT_META_KEY

_ENVELOPE_KEYS = {"success", "error_code", "error_message", "data", "meta"}
_NOISE_KEYS = {
    "meta",
    "trace_id",
    "duration_ms",
    "limits",
    "warnings",
    "progress_heartbeats",
    FS_CONTRACT_META_KEY,
}
_COMPACT_DROP_KEYS = {
    "excluded_patterns",
    "heartbeat_interval_ms",
    "elapsed_ms",
    "index_cache",
    "_mtime",
}
_SIZE_KEYS = {"size", "size_bytes", "size_bytes_on_disk", "size_bytes_normalized_utf8"}
_ORIGIN_KEYS = ("mount_origin", "logical_path")

_MODEL_FILE_DIFF_RECEIPT_SCHEMA = "kait.filesystem.file_diff.receipt.v1"
_MODEL_FILE_DIFF_INLINE_MAX_CHARS = 4_000
_MODEL_FILE_DIFF_ALWAYS_RECEIPT_OPERATIONS = frozenset({"write", "write_file"})
_MODEL_RETRY_TEXT_INLINE_MAX_CHARS = 512
_MODEL_RETRY_TEXT_PREVIEW_CHARS = 160
_MODEL_RETRY_TEXT_FIELDS = frozenset({"oldText", "newText", "anchor", "content"})


def _looks_like_filesystem_envelope(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    if "success" not in payload or "meta" not in payload:
        return False
    meta = payload.get("meta")
    if not isinstance(meta, dict):
        return False
    success = payload.get("success")
    if success is True:
        return "data" in payload
    if success is False:
        return {"error_code", "error_message", "error"}.issubset(payload.keys())
    return False


def _strip_noise_keys(payload: dict[str, object]) -> dict[str, object]:
    return {
        key: value
        for key, value in payload.items()
        if key not in _NOISE_KEYS and key not in _COMPACT_DROP_KEYS
    }


def _extract_on_disk_size(src: dict[str, object]) -> object:
    for key in ("size_bytes", "size_bytes_on_disk", "size"):
        if key in src and src.get(key) is not None:
            return src.get(key)
    return None


def _extract_normalized_size(src: dict[str, object]) -> object:
    if "size_bytes_normalized_utf8" in src and src.get("size_bytes_normalized_utf8") is not None:
        return src.get("size_bytes_normalized_utf8")
    return None


def _copy_origin_fields(dst: dict[str, object], src: dict[str, object]) -> None:
    for key in _ORIGIN_KEYS:
        if key in src and src.get(key) is not None:
            dst[key] = src.get(key)


def _copy_size_fields(
    dst: dict[str, object],
    src: dict[str, object],
    *,
    include_normalized_size: bool,
) -> None:
    on_disk = _extract_on_disk_size(src)
    if on_disk is not None:
        dst["size_bytes"] = on_disk

    if not include_normalized_size:
        return
    normalized = _extract_normalized_size(src)
    if normalized is not None:
        dst["size_bytes_normalized_utf8"] = normalized


def _prune_null_values(value: object) -> object:
    return prune_null_values(value)


def _compact_directory_item(
    item: dict[str, object],
    *,
    include_normalized_size: bool,
) -> dict[str, object]:
    compact: dict[str, object] = {
        "name": item.get("name"),
        "type": item.get("type"),
    }
    if item.get("type") != "directory":
        _copy_size_fields(compact, item, include_normalized_size=include_normalized_size)
    if item.get("modified") is not None:
        compact["modified"] = item.get("modified")
    return {k: v for k, v in compact.items() if v is not None}


def _compact_search_row(
    row: dict[str, object],
    *,
    include_normalized_size: bool,
) -> dict[str, object]:
    compact: dict[str, object] = {}
    for key in ("path", "name", "matches", "modified"):
        if row.get(key) is not None:
            compact[key] = row.get(key)
    _copy_size_fields(compact, row, include_normalized_size=include_normalized_size)
    return compact


def _compact_grep_match(row: dict[str, object]) -> dict[str, object]:
    compact: dict[str, object] = {}
    for key in ("file", "line_number", "end_line_number", "content", "path"):
        if row.get(key) is not None:
            compact[key] = row.get(key)
    if row.get("context_before"):
        compact["context_before"] = row.get("context_before")
    if row.get("context_after"):
        compact["context_after"] = row.get("context_after")
    return compact


def _compact_progress(payload: dict[str, object], compact: dict[str, object]) -> None:
    events = payload.get("progress_heartbeats")
    if isinstance(events, list) and events:
        last = events[-1]
        if isinstance(last, dict):
            compact["progress"] = {
                "scanned_nodes": last.get("scanned_nodes"),
                "files_searched": last.get("files_searched"),
                "elapsed_ms": last.get("elapsed_ms"),
            }


def _compact_list_directory_payload(
    payload: dict[str, object],
    *,
    include_normalized_size: bool,
) -> dict[str, object]:
    compact: dict[str, object] = {}
    _copy_origin_fields(compact, payload)
    for key in (
        "path",
        "total_count",
        "returned_count",
        "file_count",
        "directory_count",
        "truncated",
        "pagination",
        "page_limited",
        "result_exhaustive",
        "absence_proven",
        "retry_options",
        "next_action",
    ):
        if key in payload:
            compact[key] = payload.get(key)

    if "total_size_bytes" in payload:
        compact["total_size_bytes"] = payload.get("total_size_bytes")
    elif "total_size_bytes_on_disk" in payload:
        compact["total_size_bytes"] = payload.get("total_size_bytes_on_disk")
    elif "total_size" in payload:
        compact["total_size_bytes"] = payload.get("total_size")

    raw_items = payload.get("items")
    if isinstance(raw_items, list):
        compact["items"] = [
            _compact_directory_item(item, include_normalized_size=include_normalized_size)
            if isinstance(item, dict)
            else item
            for item in raw_items
        ]
    _compact_progress(payload, compact)
    return compact


def _compact_search_payload(
    payload: dict[str, object],
    *,
    include_normalized_size: bool,
) -> dict[str, object]:
    compact: dict[str, object] = {}
    _copy_origin_fields(compact, payload)
    for key in (
        "pattern",
        "name_pattern",
        "content_pattern",
        "path",
        "scan_scope",
        "total_found",
        "files_scanned",
        "scanned_nodes",
        "truncated",
    ):
        if key in payload:
            compact[key] = payload.get(key)

    rows = payload.get("results")
    if isinstance(rows, list):
        compact["results"] = [
            _compact_search_row(row, include_normalized_size=include_normalized_size)
            if isinstance(row, dict)
            else row
            for row in rows
        ]

    _compact_progress(payload, compact)
    if payload.get("truncated") and payload.get("scan_stop_reason"):
        compact["scan_stop_reason"] = payload.get("scan_stop_reason")
    return compact


def _compact_grep_or_glob_payload(
    payload: dict[str, object],
    *,
    include_normalized_size: bool,
) -> dict[str, object]:
    compact: dict[str, object] = {}
    _copy_origin_fields(compact, payload)
    for key in (
        "pattern",
        "name_pattern",
        "content_pattern",
        "base_path",
        "scan_scope",
        "count",
        "file_count",
        "match_count",
        "output_mode",
        "match_type",
        "evidence_type",
        "pagination",
        "files_searched",
        "scanned_nodes",
        "total_matches_seen",
        "total_files_seen",
        "sort_by",
        "truncation_reason",
        "internal_cap_hit",
        "internal_cap",
        "truncated",
        "result_exhaustive",
        "absence_proven",
        "retry_options",
        "partial_reason",
        "next_action",
        "async_job",
    ):
        if key in payload:
            compact[key] = payload.get(key)

    diagnostics = payload.get("diagnostics")
    if isinstance(diagnostics, dict) and diagnostics:
        compact["diagnostics"] = diagnostics

    matches = payload.get("matches")
    if isinstance(matches, list):
        if matches and isinstance(matches[0], dict):
            compact["matches"] = [_compact_grep_match(row) for row in matches if isinstance(row, dict)]
        else:
            compact["matches"] = list(matches)

    files = payload.get("files")
    if isinstance(files, list):
        compact["files"] = list(files)

    for key in ("scan_scope", "name_pattern", "content_pattern", "output_mode", "match_type", "evidence_type", "count", "file_count"):
        if key in payload and payload.get(key) is not None:
            compact[key] = payload.get(key)

    details = payload.get("details")
    if isinstance(details, list) and details:
        compact["details"] = [
            _compact_search_row(row, include_normalized_size=include_normalized_size)
            if isinstance(row, dict)
            else row
            for row in details
        ]

    _compact_progress(payload, compact)
    if payload.get("truncated") and payload.get("scan_stop_reason"):
        compact["scan_stop_reason"] = payload.get("scan_stop_reason")
    return compact


def _looks_like_read_file_payload(payload: dict[str, object]) -> bool:
    if "path" not in payload or "content" not in payload:
        return False
    if "total_lines" in payload:
        return True
    if payload.get("binary") is True:
        return True
    return False


def _compact_read_file_payload(
    payload: dict[str, object],
    *,
    include_normalized_size: bool,
) -> dict[str, object]:
    compact: dict[str, object] = {}
    _copy_origin_fields(compact, payload)
    compact.update({
        "path": payload.get("path"),
        "content": payload.get("content"),
        "content_preview": payload.get("content_preview"),
        "content_omitted": payload.get("content_omitted"),
        "content_length_chars": payload.get("content_length_chars"),
        "content_sha256": payload.get("content_sha256"),
        "file_sha256": payload.get("file_sha256"),
        "content_format": payload.get("content_format"),
        "line_numbers": payload.get("line_numbers"),
        "start_line": payload.get("start_line"),
        "total_lines": payload.get("total_lines"),
        "recovery": payload.get("recovery"),
    })
    truncation_info = payload.get("truncation_info")
    if isinstance(truncation_info, dict) and truncation_info.get("returned_lines") is not None:
        compact["returned_lines"] = truncation_info.get("returned_lines")
    for key in ("request_mode", "effective_mode"):
        if key in payload:
            compact[key] = payload.get(key)
    if payload.get("paged") is not None:
        compact["paged"] = bool(payload.get("paged"))
    if "truncated" in payload:
        compact["truncated"] = bool(payload.get("truncated"))
    if truncation_info is not None:
        compact["truncation_info"] = truncation_info

    encoding = payload.get("encoding")
    if payload.get("binary") is True:
        compact["binary"] = True
        compact["encoding"] = encoding or "binary"
        for key in ("preview_bytes", "content_omitted"):
            if key in payload:
                compact[key] = payload.get(key)
    elif encoding not in (None, "", "utf-8"):
        compact["encoding"] = encoding

    _copy_size_fields(compact, payload, include_normalized_size=include_normalized_size)
    return {k: v for k, v in compact.items() if v is not None}


def _looks_like_read_multiple_payload(payload: dict[str, object]) -> bool:
    files = payload.get("files")
    if not isinstance(files, list):
        return False
    if "successful_count" in payload or "failed_count" in payload:
        return True
    return any(isinstance(item, dict) and _looks_like_read_file_payload(item) for item in files)


def _compact_read_multiple_payload(
    payload: dict[str, object],
    *,
    include_normalized_size: bool,
) -> dict[str, object]:
    compact: dict[str, object] = {}
    _copy_origin_fields(compact, payload)
    files = payload.get("files")
    if isinstance(files, list):
        compact["files"] = [
            _compact_read_file_payload(item, include_normalized_size=include_normalized_size)
            if isinstance(item, dict) and _looks_like_read_file_payload(item)
            else _compact_mapping_deep(item, include_normalized_size=include_normalized_size)
            if isinstance(item, dict)
            else item
            for item in files
        ]
    for key in ("successful_count", "failed_count", "truncated"):
        if key in payload:
            compact[key] = payload.get(key)
    return compact


def _build_omitted_retry_text_receipt(text: str) -> dict[str, object]:
    preview = text[:_MODEL_RETRY_TEXT_PREVIEW_CHARS]
    if len(text) > _MODEL_RETRY_TEXT_PREVIEW_CHARS:
        preview += "…"
    return {
        "content_omitted": True,
        "length": len(text),
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "preview": preview,
    }


def _compact_retry_edit(edit: dict[str, object]) -> tuple[dict[str, object], bool]:
    compact = dict(edit)
    omitted = False
    for field in _MODEL_RETRY_TEXT_FIELDS:
        value = compact.get(field)
        if isinstance(value, str) and len(value) > _MODEL_RETRY_TEXT_INLINE_MAX_CHARS:
            compact[field] = _build_omitted_retry_text_receipt(value)
            omitted = True
    return compact, omitted


def _compact_retry_edit_list(value: object) -> tuple[object, bool]:
    if not isinstance(value, list):
        return value, False
    compact_items: list[object] = []
    omitted = False
    for item in value:
        if isinstance(item, dict):
            compact_item, item_omitted = _compact_retry_edit(item)
            compact_items.append(compact_item)
            omitted = omitted or item_omitted
        else:
            compact_items.append(item)
    return compact_items, omitted


def _compact_next_call(payload: dict[str, object]) -> dict[str, object]:
    compact = dict(payload)
    omitted = False
    for field in ("edits", "target_edits"):
        if field not in compact:
            continue
        compact[field], field_omitted = _compact_retry_edit_list(compact.get(field))
        omitted = omitted or field_omitted
    if omitted:
        note = "Rebuild omitted edit text from the original request before retrying."
        existing_note = str(compact.get("retry_note") or "").strip()
        compact["retry_note"] = f"{existing_note} {note}".strip() if existing_note else note
    return compact


def _compact_mapping_deep(
    payload: dict[str, object],
    *,
    include_normalized_size: bool,
) -> dict[str, object]:
    compact: dict[str, object] = {}
    _copy_origin_fields(compact, payload)
    for key, value in payload.items():
        if key == "next_call" and isinstance(value, dict):
            compact[key] = _compact_next_call(value)
            continue
        if key in _NOISE_KEYS or key in _COMPACT_DROP_KEYS or key in _SIZE_KEYS:
            continue
        if key == "progress_heartbeats":
            continue
        if isinstance(value, dict):
            compact[key] = _compact_mapping_deep(value, include_normalized_size=include_normalized_size)
            continue
        if isinstance(value, list):
            compact[key] = [
                _compact_mapping_deep(item, include_normalized_size=include_normalized_size)
                if isinstance(item, dict)
                else item
                for item in value
            ]
            continue
        compact[key] = value
    _copy_size_fields(compact, payload, include_normalized_size=include_normalized_size)
    _compact_progress(payload, compact)
    return compact


def _compact_success_payload(
    data: object,
    *,
    include_normalized_size: bool = False,
) -> object:
    if not isinstance(data, dict):
        return data

    if _looks_like_read_file_payload(data):
        return _compact_read_file_payload(data, include_normalized_size=include_normalized_size)
    if "pattern" in data and ("count" in data or "match_count" in data or "file_count" in data):
        return _compact_grep_or_glob_payload(data, include_normalized_size=include_normalized_size)
    if _looks_like_read_multiple_payload(data):
        return _compact_read_multiple_payload(data, include_normalized_size=include_normalized_size)
    if "items" in data and "path" in data and "returned_count" in data:
        return _compact_list_directory_payload(data, include_normalized_size=include_normalized_size)
    if "results" in data and ("total_found" in data or "files_scanned" in data):
        return _compact_search_payload(data, include_normalized_size=include_normalized_size)
    if "matches" in data and ("count" in data or "match_count" in data):
        return _compact_grep_or_glob_payload(data, include_normalized_size=include_normalized_size)

    return _compact_mapping_deep(
        _strip_noise_keys(data),
        include_normalized_size=include_normalized_size,
    )


def _extract_error_detail(
    envelope: dict[str, object],
    *,
    include_normalized_size: bool = False,
) -> object:
    error_obj = envelope.get("error")
    if isinstance(error_obj, dict) and error_obj.get("detail") is not None:
        detail = error_obj.get("detail")
        if isinstance(detail, dict):
            return _compact_mapping_deep(detail, include_normalized_size=include_normalized_size)
        return detail
    data = envelope.get("data")
    if data not in (None, "", {}, []):
        return _compact_success_payload(data, include_normalized_size=include_normalized_size)
    return data


def _extract_error_path(error_obj: dict[str, object] | None) -> object:
    if not isinstance(error_obj, dict):
        return None
    if error_obj.get("path") is not None:
        return error_obj.get("path")
    detail = error_obj.get("detail")
    if isinstance(detail, dict) and detail.get("path") is not None:
        return detail.get("path")
    return None


def _compact_error_object(
    envelope: dict[str, object],
    *,
    include_normalized_size: bool = False,
) -> dict[str, object]:
    error_obj = envelope.get("error")

    code = envelope.get("error_code")
    message = envelope.get("error_message")
    detail = None
    retriable = None
    correctable = None
    field = None
    reason = None
    hint = None
    next_action = None
    remediation = None
    path = None
    suggestions = None
    unexpected_fields = None
    allowed_fields = None

    if isinstance(error_obj, dict):
        code = error_obj.get("code") or error_obj.get("error_code") or code
        message = error_obj.get("message") or message
        detail = error_obj.get("detail")
        retriable = error_obj.get("retriable")
        correctable = error_obj.get("correctable")
        field = error_obj.get("field")
        reason = error_obj.get("reason")
        hint = error_obj.get("hint")
        next_action = error_obj.get("next_action")
        remediation = error_obj.get("remediation")
        path = _extract_error_path(error_obj)
    elif envelope.get("data") not in (None, "", {}, []):
        detail = _compact_success_payload(
            envelope.get("data"),
            include_normalized_size=include_normalized_size,
        )

    extracted_detail = _extract_error_detail(
        envelope,
        include_normalized_size=include_normalized_size,
    )
    if extracted_detail not in (None, "", {}, []):
        detail = extracted_detail
        if isinstance(detail, dict):
            if path is None and detail.get("path") is not None:
                path = detail.get("path")
            if field is None and detail.get("field") is not None:
                field = detail.get("field")
            if reason is None and detail.get("reason") is not None:
                reason = detail.get("reason")
            if unexpected_fields is None and detail.get("unexpected_fields") is not None:
                unexpected_fields = detail.get("unexpected_fields")
            if allowed_fields is None and detail.get("allowed_fields") is not None:
                allowed_fields = detail.get("allowed_fields")
            if hint is None and detail.get("hint") is not None:
                hint = detail.get("hint")
            if hint is None and detail.get("retry_guidance") is not None:
                hint = detail.get("retry_guidance")
            if suggestions is None and detail.get("suggestions") is not None:
                suggestions = detail.get("suggestions")

    if hint is None and envelope.get("hint") is not None:
        hint = envelope.get("hint")

    compact: dict[str, object] = {
        "code": code,
        "message": message,
    }
    if path is not None:
        compact["path"] = path
    if field is not None:
        compact["field"] = field
    if reason is not None:
        compact["reason"] = reason
    if unexpected_fields is not None:
        compact["unexpected_fields"] = unexpected_fields
    if allowed_fields is not None:
        compact["allowed_fields"] = allowed_fields
    if suggestions not in (None, "", {}, []):
        compact["suggestions"] = suggestions
    if detail not in (None, "", {}, []):
        compact["detail"] = detail
    if retriable is not None:
        compact["retriable"] = retriable
    if correctable is not None:
        compact["correctable"] = correctable
    if hint is not None:
        compact["hint"] = hint
    if next_action is not None:
        compact["next_action"] = next_action
    if remediation is not None:
        compact["remediation"] = remediation
    return compact


def _compact_error_payload(
    envelope: dict[str, object],
    *,
    include_normalized_size: bool = False,
) -> dict[str, object]:
    error_obj = _compact_error_object(
        envelope,
        include_normalized_size=include_normalized_size,
    )
    compact: dict[str, object] = {
        "success": False,
        "error": error_obj,
    }
    return compact


def _with_view_meta(
    envelope: dict[str, object],
    *,
    view: str,
    include_normalized_size: bool,
) -> dict[str, object]:
    viewed_envelope = dict(envelope)
    meta = viewed_envelope.get("meta")
    viewed_meta = dict(meta) if isinstance(meta, dict) else {}
    viewed_meta["view"] = view
    if include_normalized_size:
        viewed_meta["include_normalized_size"] = True
    else:
        viewed_meta.pop("include_normalized_size", None)
    viewed_envelope["meta"] = viewed_meta
    return viewed_envelope


def _drop_model_facing_meta(envelope: dict[str, object]) -> dict[str, object]:
    """Remove raw execution meta from compact model-facing filesystem output.

    Handler envelopes keep meta as their raw/full SSOT for tests, diagnostics,
    guard accounting, and UI/debug drill-down. The compact model-facing projection
    should not spend context on duration, trace_id, guard counters, or view echo.
    Only actionable warnings/truncation are promoted to short public fields.
    """
    if not isinstance(envelope, dict):
        return envelope

    compact = dict(envelope)
    meta = compact.pop("meta", None)
    if not isinstance(meta, dict):
        return _prune_null_values(compact)

    warnings = [str(item).strip() for item in list(meta.get("warnings") or []) if str(item or "").strip()]
    failure_summary = None
    if compact.get("success") is False and compact.get("error_code") and compact.get("error_message"):
        first_line = str(compact.get("error_message") or "").splitlines()[0].strip()
        failure_summary = f"{compact.get('error_code')}: {first_line}" if first_line else None
    warnings = [warning for warning in warnings if warning != failure_summary]
    if warnings:
        compact["warnings"] = warnings

    if compact.get("success") is False:
        compact.pop("error_code", None)
        compact.pop("error_message", None)
        compact.pop("data", None)

    if bool(meta.get("truncated")):
        data = compact.get("data")
        data_has_truncation = isinstance(data, dict) and data.get("truncated") is not None
        if not data_has_truncation:
            compact["truncated"] = True

    return _prune_null_values(compact)


def apply_filesystem_view_to_envelope(
    envelope: dict[str, object],
    *,
    view: str = "compact",
    include_normalized_size: bool = False,
) -> dict[str, object]:
    """Apply response view to a filesystem envelope while preserving envelope shape."""
    if not _looks_like_filesystem_envelope(envelope):
        return envelope

    normalized_view = str(view or "compact").strip().lower()
    if normalized_view not in {"compact", "full"}:
        normalized_view = "compact"
    if normalized_view == "full":
        return _prune_null_values(
            _with_view_meta(
                envelope,
                view=normalized_view,
                include_normalized_size=include_normalized_size,
            )
        )

    compact_envelope = dict(envelope)
    if compact_envelope.get("success") is False:
        compact_error = _compact_error_payload(
            compact_envelope,
            include_normalized_size=include_normalized_size,
        )
        compact_envelope["error_code"] = compact_error.get("error", {}).get("code")
        compact_envelope["error_message"] = compact_error.get("error", {}).get("message")
        compact_envelope["error"] = compact_error.get("error")
        for key in ("detail", "path", "field", "reason", "retriable", "hint", "next_action", "remediation"):
            if key in compact_error and compact_error.get(key) is not None:
                compact_envelope[key] = compact_error.get(key)
            else:
                compact_envelope.pop(key, None)
        compact_envelope.pop("data", None)
    else:
        compact_envelope["data"] = _compact_success_payload(
            compact_envelope.get("data"),
            include_normalized_size=include_normalized_size,
        )

    meta = compact_envelope.get("meta")
    if isinstance(meta, dict):
        compact_meta = dict(meta)
    else:
        compact_meta = {}
    compact_envelope["meta"] = compact_meta
    return _prune_null_values(
        _with_view_meta(
            compact_envelope,
            view=normalized_view,
            include_normalized_size=include_normalized_size,
        )
    )


def _direct_canonical_file_diff(result: object) -> tuple[dict[str, object], dict[str, object]] | None:
    if not isinstance(result, dict):
        return None
    data = result.get("data")
    if not isinstance(data, dict):
        return None
    file_diff = data.get("file_diff")
    if not isinstance(file_diff, dict) or file_diff.get("type") != "file_diff":
        return None
    return data, file_diff


def _file_diff_text_chars(file_diff: dict[str, object]) -> int:
    files = file_diff.get("files")
    if not isinstance(files, list):
        return 0
    return sum(
        len(str(item.get("diff") or ""))
        for item in files
        if isinstance(item, dict)
    )


def _build_model_file_diff_receipt(file_diff: dict[str, object]) -> dict[str, object]:
    receipt_files: list[dict[str, object]] = []
    omitted_diffs = 0
    files = file_diff.get("files")
    if isinstance(files, list):
        for item in files:
            if not isinstance(item, dict):
                continue
            compact_file = {
                key: item.get(key)
                for key in ("path", "status", "stats", "replacements", "unavailable_reason")
                if item.get(key) is not None
            }
            if isinstance(item.get("diff"), str) and item.get("diff"):
                omitted_diffs += 1
            receipt_files.append(compact_file)

    return _prune_null_values(
        {
            "type": "file_diff_receipt",
            "schema": _MODEL_FILE_DIFF_RECEIPT_SCHEMA,
            "operation": file_diff.get("operation"),
            "status": file_diff.get("status"),
            "dry_run": file_diff.get("dry_run"),
            "files": receipt_files,
            "stats": file_diff.get("stats"),
            "diffs_omitted_from_model_context": omitted_diffs,
        }
    )


def project_filesystem_mutation_result_for_model(result: object) -> object:
    """Project large canonical mutation diffs to a compact model-only receipt.

    The raw handler result and live/persisted cognitive segment remain untouched,
    so Studio Diff Review and history reopen keep the lossless canonical diff.
    Only provider-facing tool-message content uses this receipt projection.
    Small edit/dry-run hunks stay inline because they are useful verification
    evidence and already bounded by unified-diff context.
    """

    direct = _direct_canonical_file_diff(result)
    if direct is None:
        return result
    data, file_diff = direct
    diff_chars = _file_diff_text_chars(file_diff)
    if diff_chars <= 0:
        return result

    operation = str(file_diff.get("operation") or "").strip().lower()
    should_compact = (
        operation in _MODEL_FILE_DIFF_ALWAYS_RECEIPT_OPERATIONS
        or diff_chars > _MODEL_FILE_DIFF_INLINE_MAX_CHARS
    )
    if not should_compact:
        return result

    projected = dict(result)
    projected_data = dict(data)
    projected_data["file_diff"] = _build_model_file_diff_receipt(file_diff)
    # The head-of-file `snippet` preview is a second echo of content the model
    # already authored (it supplied the write body / edit strings in the tool
    # call). Once the diff is collapsed to a receipt, keeping the snippet would
    # re-inject a partial copy into model context, so drop it from the model-only
    # projection. The raw handler result and live/persisted segment keep it.
    projected_data.pop("snippet", None)
    projected["data"] = projected_data
    return projected


def compact_filesystem_result_for_display(result: object) -> object:
    """Return display-oriented filesystem payload while preserving envelope SSOT.

    - Filesystem envelope => compact `data`/`error` view, prune raw meta and null fields
    - Legacy non-envelope payload => return compacted raw payload
    - Non-filesystem payload => returned as-is
    """

    if not isinstance(result, dict):
        return result

    # Legacy payloads may carry contract metadata out-of-band.
    if FS_CONTRACT_META_KEY in result and not _looks_like_filesystem_envelope(result):
        return _prune_null_values(_strip_noise_keys(result))

    if not _looks_like_filesystem_envelope(result):
        return result

    return _drop_model_facing_meta(
        apply_filesystem_view_to_envelope(
            result,
            view="compact",
            include_normalized_size=False,
        )
    )


def prune_filesystem_null_values(result: object) -> object:
    """Remove absent optional fields without changing non-null detail payloads."""

    return _prune_null_values(result)


__all__ = [
    "apply_filesystem_view_to_envelope",
    "compact_filesystem_result_for_display",
    "project_filesystem_mutation_result_for_model",
    "prune_filesystem_null_values",
]
