"""Filesystem contract normalizer utilities."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from typing import Any

from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.core.interfaces.filesystem import (
    DEFAULT_FILESYSTEM_MAX_OUTPUT_CHARS,
    MAX_FILESYSTEM_MAX_OUTPUT_CHARS,
    MIN_FILESYSTEM_MAX_OUTPUT_CHARS,
)
from kait_os_main.utils.json_utils import safe_json_dumps, to_json_compatible
from kait_os_main.utils.text_truncation import format_omitted_chars_marker, truncate_text_middle
from .envelope import (
    FS_CONTRACT_META_KEY,
    error_envelope,
    merge_warnings,
    start_timer,
    success_envelope,
)
from .presentation import apply_filesystem_view_to_envelope
from ..core.errors import (
    FS_INTERNAL_ERROR,
    FS_VALIDATION_FAILED,
    FilesystemToolError,
    build_standard_error_contract,
    infer_error_code_from_message,
)

DEFAULT_MAX_OUTPUT_CHARS = DEFAULT_FILESYSTEM_MAX_OUTPUT_CHARS
MIN_MAX_OUTPUT_CHARS = MIN_FILESYSTEM_MAX_OUTPUT_CHARS
MAX_MAX_OUTPUT_CHARS = MAX_FILESYSTEM_MAX_OUTPUT_CHARS
DEFAULT_RESPONSE_VIEW = "compact"
VALID_RESPONSE_VIEWS = {"compact", "full"}

logger = logging.getLogger(__name__)


def _coerce_dict_payload(value: Any) -> Any:
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("{") and text.endswith("}"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                return value
    return value


def _is_contract_envelope(result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    if "success" not in result or "meta" not in result:
        return False
    if not isinstance(result.get("meta"), dict):
        return False
    success = result.get("success")
    if success is True:
        return "data" in result
    if success is False:
        return {"error_code", "error_message", "error"}.issubset(result.keys())
    return False


def _looks_like_read_file_payload(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    if "path" not in payload or "content" not in payload:
        return False
    if "total_lines" in payload:
        return True
    return payload.get("binary") is True


def _merge_truncation_info(payload: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    current = payload.get("truncation_info")
    merged = dict(current) if isinstance(current, dict) else {}
    merged.update(extra)
    return merged


def _build_head_tail_text_preview(content: str, *, preview_chars: int) -> tuple[str, int, int, int]:
    if preview_chars <= 0:
        return "", 0, 0, len(content)
    if len(content) <= preview_chars:
        return content, len(content), 0, 0

    marker_template = "\n{marker}\n"
    head_chars = max(0, preview_chars // 2)
    tail_chars = max(0, preview_chars - head_chars)
    while head_chars + tail_chars > 0:
        omitted = max(0, len(content) - head_chars - tail_chars)
        marker = marker_template.format(marker=format_omitted_chars_marker(omitted))
        rendered = f"{content[:head_chars]}{marker}{content[-tail_chars:] if tail_chars else ''}"
        if len(rendered) <= preview_chars + len(marker):
            return rendered, head_chars, tail_chars, omitted
        if head_chars >= tail_chars and head_chars > 0:
            head_chars -= 1
        elif tail_chars > 0:
            tail_chars -= 1
        else:
            break
    return marker_template.format(marker=format_omitted_chars_marker(len(content))), 0, 0, len(content)


def _cap_read_file_payload(
    payload: dict[str, Any],
    *,
    max_output_chars: int,
) -> dict[str, Any] | None:
    content = payload.get("content")
    if not isinstance(content, str):
        return None

    # A capped read is not the file content. Preserve the read identity and
    # recovery contract, but move the head/tail sample to an explicit preview
    # field so callers do not treat a middle-omitted string as a successful
    # full read.
    base = {key: value for key, value in payload.items() if key != "content"}
    base["truncated"] = True
    base["truncation_reason"] = "max_output_chars_exceeded"
    base["content_omitted"] = True
    base["content_length_chars"] = len(content)
    base["content_sha256"] = hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()
    base["recovery"] = {
        "hint": "The file content was omitted because max_output_chars was exceeded.",
        "next_action": "Read a smaller window with mode=range/head/tail, or increase max_output_chars for this call.",
    }

    best_payload: dict[str, Any] | None = None
    low = 0
    high = len(content)
    while low <= high:
        mid = (low + high) // 2
        preview, head_chars, tail_chars, omitted_chars = _build_head_tail_text_preview(content, preview_chars=mid)
        candidate = dict(base)
        candidate["content_preview"] = preview
        candidate["truncation_info"] = _merge_truncation_info(
            payload,
            {
                "mode": "max_output_chars",
                "preview_strategy": "explicit_content_preview",
                "max_output_chars": max_output_chars,
                "head_chars": head_chars,
                "tail_chars": tail_chars,
                "omitted_chars": omitted_chars,
                "content_omitted": True,
            },
        )
        try:
            # Exact candidate length without re-encoding the preview inside the
            # full payload each probe: serialize the candidate with an empty
            # preview once, then swap in the encoded preview string length
            # (2 accounts for the empty string's quotes).
            header_probe = dict(candidate)
            header_probe["content_preview"] = ""
            candidate_len = len(safe_json_dumps(header_probe, ensure_ascii=False)) - 2 + _encoded_string_len(preview)
        except Exception:
            return None
        if candidate_len <= max_output_chars:
            best_payload = candidate
            low = mid + 1
            continue
        high = mid - 1

    if best_payload is not None:
        return best_payload

    minimal = {
        "path": payload.get("path"),
        "truncated": True,
        "truncation_reason": "max_output_chars_exceeded",
        "content_omitted": True,
        "content_length_chars": len(content),
        "content_sha256": base["content_sha256"],
        "truncation_info": {
            "mode": "max_output_chars",
            "preview_strategy": "content_omitted",
            "max_output_chars": max_output_chars,
            "omitted_chars": len(content),
            "content_omitted": True,
        },
        "recovery": base["recovery"],
    }
    return _fit_preview_payload_to_limit(
        {key: value for key, value in minimal.items() if value is not None},
        max_output_chars=max_output_chars,
    )


def _summary_fields_for_structured_preview(data: dict[str, Any]) -> dict[str, Any]:
    summary_keys = (
        "pattern",
        "content_pattern",
        "base_path",
        "path",
        "scan_scope",
        "count",
        "total_count",
        "returned_count",
        "file_count",
        "directory_count",
        "match_count",
        "total_found",
        "output_mode",
        "pagination",
        "files_searched",
        "total_matches_seen",
        "total_files_seen",
        "truncation_reason",
        "truncated",
        "sort_by",
    )
    return {key: data.get(key) for key in summary_keys if key in data}


def _compact_tree_preview_child(node: Any) -> Any:
    """Keep tree previews navigable without embedding whole subtrees.

    A single top-level tree child can contain thousands of nested descendants.
    Structured output caps should still return at least a useful prefix item
    when possible, so tree preview rows are shallow summaries with child counts
    instead of full recursive nodes.
    """
    if not isinstance(node, dict):
        return node
    compact: dict[str, Any] = {}
    for key in ("name", "type", "path", "size"):
        if node.get(key) is not None:
            compact[key] = node.get(key)
    children = node.get("children")
    if isinstance(children, list):
        compact["children_count"] = len(children)
    return compact


def _first_sequence_field(data: dict[str, Any]) -> tuple[str, list[Any]] | tuple[None, None]:
    for key in ("matches", "files", "results", "items", "details", "directories"):
        value = data.get(key)
        if isinstance(value, list):
            return key, value
    tree = data.get("tree")
    if isinstance(tree, dict):
        children = tree.get("children")
        if isinstance(children, list):
            return "tree.children", [_compact_tree_preview_child(child) for child in children]
    return None, None


def _serialized_len(value: Any) -> int:
    try:
        return len(safe_json_dumps(value, ensure_ascii=False))
    except Exception:
        return len(str(value))


def _encoded_string_len(value: str) -> int:
    """Serialized length of a single string leaf (including quotes/escapes).

    ``_sanitize_for_json`` is the identity for ``str``, so replacing one string
    leaf inside an already-sanitized payload changes the payload's serialized
    length by exactly the delta of this per-string encoding. This is what lets
    cap fitting avoid re-serializing the whole payload per probe.
    """
    return len(json.dumps(value, ensure_ascii=False))


def _string_paths(value: Any, *, prefix: tuple[Any, ...] = ()) -> list[tuple[tuple[Any, ...], str]]:
    if isinstance(value, str):
        return [(prefix, value)]
    if isinstance(value, dict):
        paths: list[tuple[tuple[Any, ...], str]] = []
        for key, item in value.items():
            paths.extend(_string_paths(item, prefix=(*prefix, key)))
        return paths
    if isinstance(value, list):
        paths = []
        for index, item in enumerate(value):
            paths.extend(_string_paths(item, prefix=(*prefix, index)))
        return paths
    return []


def _set_path_value(payload: Any, path: tuple[Any, ...], value: Any) -> None:
    cursor = payload
    for key in path[:-1]:
        cursor = cursor[key]
    cursor[path[-1]] = value


def _is_protected_preview_control_path(path: tuple[Any, ...]) -> bool:
    if not path:
        return False
    # These fields are the recovery contract for capped structured previews.
    # They must not be blanked merely to squeeze under max_output_chars; callers
    # need them to understand what was omitted and how to continue.
    if path[0] in {
        "reason",
        "preview_strategy",
        "preview_items_field",
        "preview_item_scope",
        "root_scope",
        "recovery",
    }:
        return True
    if len(path) == 2 and path[0] == "original_summary" and path[1] in {
        "path", "base_path", "scan_scope",
    }:
        return True
    # Preview rows must remain navigable. If cap fitting blanks all identity
    # fields inside preview_items, the live renderer degrades to `{}` rows.
    # Preserve short routing/identity fields and reduce preview_items_count
    # instead of emitting meaningless empty objects.
    if len(path) >= 3 and path[0] == "preview_items" and path[-1] in {
        "file", "path", "name", "type", "content", "text", "snippet", "match",
    }:
        # Match evidence is the purpose of a search row, not expendable metadata.
        # Fit fewer rows rather than erase their text and keep only line numbers.
        return True
    return False


def _fit_preview_payload_to_limit(payload: dict[str, Any], *, max_output_chars: int) -> dict[str, Any]:
    """Keep structured preview control fields while enforcing the exact output cap."""

    fitted, _fitted_len = _fit_preview_payload_to_limit_with_len(payload, max_output_chars=max_output_chars)
    return fitted


def _fit_preview_payload_to_limit_with_len(
    payload: dict[str, Any],
    *,
    max_output_chars: int,
) -> tuple[dict[str, Any], int]:
    """Cap-fit a preview payload and return it with its serialized length.

    The fitting loop tracks the payload's serialized length incrementally:
    the payload is sanitized once up front, and each string truncation probe
    only re-encodes the candidate string (see ``_encoded_string_len``). The
    previous implementation re-serialized the entire payload per binary-search
    step, which starved worker event loops for minutes on large tool outputs.
    """

    initial_len = _serialized_len(payload)
    if initial_len <= max_output_chars:
        return payload, initial_len

    try:
        fitted = to_json_compatible(payload)
        if not isinstance(fitted, dict):
            return payload, initial_len

        total = len(json.dumps(fitted, ensure_ascii=False))
        paths = sorted(
            [item for item in _string_paths(fitted) if not _is_protected_preview_control_path(item[0])],
            key=lambda item: len(item[1]),
            reverse=True,
        )
        for path, original in paths:
            if total <= max_output_chars:
                return fitted, total

            original_encoded = _encoded_string_len(original)
            allowed_encoded = max_output_chars - (total - original_encoded)
            best = ""
            best_encoded = _encoded_string_len(best)
            low = 1
            high = len(original)
            while low <= high:
                mid = (low + high) // 2
                candidate_text = truncate_text_middle(original, max_chars=mid)
                candidate_encoded = _encoded_string_len(candidate_text)
                if candidate_encoded <= allowed_encoded:
                    best = candidate_text
                    best_encoded = candidate_encoded
                    low = mid + 1
                else:
                    high = mid - 1
            _set_path_value(fitted, path, best)
            total += best_encoded - original_encoded

        if total <= max_output_chars:
            return fitted, total
    except Exception as exc:
        logger.debug(
            "Filesystem preview cap fitting failed; using minimal recovery payload: %s",
            exc,
        )

    minimal = {
        "truncated": True,
        "result_exhaustive": False,
        "reason": payload.get("reason") or "max_output_chars_exceeded",
        "preview_strategy": payload.get("preview_strategy") or "structured_prefix_items",
        "max_output_chars": payload.get("max_output_chars") or max_output_chars,
        "used_output_chars": payload.get("used_output_chars"),
        "total_descendant_items": payload.get("total_descendant_items"),
        "omitted_descendant_items": payload.get("omitted_descendant_items"),
        "root_scope": payload.get("root_scope"),
        "recovery": payload.get("recovery"),
        "original_summary_omitted": True,
    }
    minimal = {key: value for key, value in minimal.items() if value is not None}
    return minimal, _serialized_len(minimal)


def _tree_preview_summary(data: dict[str, Any]) -> dict[str, Any] | None:
    tree = data.get("tree")
    if not isinstance(tree, dict):
        return None
    stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
    summary = {
        "path": tree.get("path"),
        "name": tree.get("name"),
        "total_files": stats.get("total_files"),
        "total_directories": stats.get("total_directories"),
        "total_size": stats.get("total_size"),
        "truncated": bool(data.get("truncated")),
    }
    return {k: v for k, v in summary.items() if v is not None}


def _preview_item_has_public_value(item: Any) -> bool:
    if isinstance(item, str):
        return bool(item.strip())
    if isinstance(item, (int, float, bool)):
        return True
    if isinstance(item, dict):
        return any(_preview_item_has_public_value(value) for value in item.values())
    if isinstance(item, list):
        return any(_preview_item_has_public_value(value) for value in item)
    return item is not None


def _preview_items_are_publicly_useful(payload: dict[str, Any]) -> bool:
    count = int(payload.get("preview_items_count") or 0)
    if count <= 0:
        return True
    items = payload.get("preview_items")
    if not isinstance(items, list) or len(items) < count:
        return False
    return all(_preview_item_has_public_value(item) for item in items[:count])


def _tree_node_count(value: Any) -> int:
    if not isinstance(value, dict):
        return 0
    count = 1
    children = value.get("children")
    if isinstance(children, list):
        count += sum(_tree_node_count(child) for child in children)
    return count


def _build_structured_preview_payload(
    data: Any,
    *,
    max_output_chars: int,
    used_chars: int,
) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None

    original_summary = _tree_preview_summary(data) or _summary_fields_for_structured_preview(data)
    field, values = _first_sequence_field(data)
    base: dict[str, Any] = {
        "truncated": True,
        "result_exhaustive": False,
        "reason": "max_output_chars_exceeded",
        "preview_strategy": "structured_prefix_items",
        "max_output_chars": max_output_chars,
        "used_output_chars": used_chars,
        "original_summary": original_summary,
    }
    if field == "tree.children" and isinstance(original_summary, dict):
        child_count = len(values) if isinstance(values, list) else 0
        # Tree stats include the root node. Descendant counts intentionally do not.
        descendant_count = max(
            0,
            int(original_summary.get("total_files") or 0)
            + int(original_summary.get("total_directories") or 0)
            - 1,
        )
        root_scope = original_summary.get("path")
        base["preview_item_scope"] = "top_level_tree_children"
        base["total_previewable_items"] = child_count
        base["total_descendant_items"] = descendant_count
        base["omitted_descendant_items"] = descendant_count
        base["root_scope"] = root_scope
        base["recovery"] = {
            "next_action": "list_root_then_tree_each_child",
        }
    if field is None or values is None:
        return _fit_preview_payload_to_limit(base, max_output_chars=max_output_chars)

    best = dict(base)
    best["preview_items_field"] = field
    best["preview_items"] = []
    best["preview_items_count"] = 0
    best["total_previewable_items"] = best.get("total_previewable_items", len(values))
    best["omitted_preview_items"] = len(values)
    pagination = data.get("pagination")
    page_start = None
    if field in {"items", "matches", "files", "results"} and isinstance(pagination, dict):
        offset = pagination.get("cursor", pagination.get("offset", 0))
        if isinstance(offset, int) and not isinstance(offset, bool) and offset >= 0:
            page_start = offset
            best["recovery"] = {"next_action": "increase_output_limit", "cursor": page_start}
    best = _fit_preview_payload_to_limit(best, max_output_chars=max_output_chars)

    # Precompute per-item encoded lengths once so each item-count probe costs a
    # small header serialization plus a prefix-sum lookup, instead of
    # re-serializing every candidate item list per binary-search step.
    try:
        item_prefix_lens = [0]
        for value in values:
            item_prefix_lens.append(
                item_prefix_lens[-1] + len(json.dumps(to_json_compatible(value), ensure_ascii=False))
            )
    except Exception:
        return best

    def _candidate_payload(mid: int) -> dict[str, Any]:
        candidate = dict(base)
        candidate["preview_items_field"] = field
        candidate["preview_items"] = values[:mid]
        candidate["preview_items_count"] = mid
        candidate["total_previewable_items"] = candidate.get("total_previewable_items", len(values))
        candidate["omitted_preview_items"] = max(0, len(values) - mid)
        if page_start is not None and mid < len(values):
            # The source page cursor skips the whole page, including rows hidden
            # by this output cap. Resume after the visible prefix instead.
            candidate["recovery"] = {
                "next_action": "repeat_same_query_at_cursor" if mid else "increase_output_limit",
                "cursor": page_start + mid,
            }
        if field == "tree.children":
            visible_descendants = sum(_tree_node_count(value) for value in values[:mid])
            candidate["omitted_descendant_items"] = max(
                0,
                int(candidate.get("total_descendant_items") or 0) - visible_descendants,
            )
        return candidate

    low = 0
    high = len(values)
    while low <= high:
        mid = (low + high) // 2
        candidate = _candidate_payload(mid)
        try:
            header_probe = dict(candidate)
            header_probe["preview_items"] = []
            # Exact candidate length: header with an empty list, plus encoded
            # items and the ", " separators json.dumps renders between them.
            candidate_len = (
                len(safe_json_dumps(header_probe, ensure_ascii=False))
                + item_prefix_lens[mid]
                + (2 * (mid - 1) if mid > 0 else 0)
            )
        except Exception:
            return best
        if candidate_len <= max_output_chars:
            best = candidate
            low = mid + 1
            continue

        fitted_candidate, fitted_len = _fit_preview_payload_to_limit_with_len(
            candidate, max_output_chars=max_output_chars
        )
        fitted_count = int(fitted_candidate.get("preview_items_count") or 0) if isinstance(fitted_candidate, dict) else 0
        if (
            fitted_count == mid
            and fitted_len <= max_output_chars
            and _preview_items_are_publicly_useful(fitted_candidate)
        ):
            best = fitted_candidate
            low = mid + 1
            continue
        high = mid - 1
    return best


def _normalize_error_object(envelope: dict[str, Any]) -> None:
    if envelope.get("success") is True:
        envelope.pop("error", None)
        return

    error_code = str(envelope.get("error_code") or FS_INTERNAL_ERROR)
    error_message = str(envelope.get("error_message") or "Filesystem error")
    current = envelope.get("error")
    if isinstance(current, dict):
        merged = dict(build_standard_error_contract(error_code=error_code, message=error_message))
        merged.update({k: v for k, v in current.items() if v is not None})
        envelope["error"] = merged
        return
    envelope["error"] = build_standard_error_contract(error_code=error_code, message=error_message)


def _resolve_error_detail(payload: dict[str, Any], data: dict[str, Any] | None) -> Any:
    explicit_detail = payload.get("detail")
    if explicit_detail is not None:
        return explicit_detail
    if data:
        return data
    message = payload.get("error_message") or payload.get("error") or payload.get("message")
    if message:
        return {"message": str(message)}
    return None


def _pop_contract_meta(payload: dict[str, Any]) -> dict[str, Any]:
    meta = payload.pop(FS_CONTRACT_META_KEY, None)
    if isinstance(meta, dict):
        return meta
    return {}


def normalize_deprecated_result(
    result: Any,
    *,
    started_at: float,
    default_error_code: str,
    trace_id: str | None = None,
) -> dict[str, Any]:
    result = _coerce_dict_payload(result)

    if _is_contract_envelope(result):
        envelope = dict(result)
        if envelope.get("success") is False:
            envelope["meta"] = dict(envelope.get("meta") or {})
            envelope["meta"]["warnings"] = merge_warnings(
                envelope["meta"].get("warnings"),
                error_code=str(envelope.get("error_code") or ""),
                error_message=str(envelope.get("error_message") or ""),
            )
        _normalize_error_object(envelope)
        meta = dict(envelope.get("meta") or {})
        meta.setdefault("duration_ms", max(0, int((time.perf_counter() - started_at) * 1000)))
        meta.setdefault("truncated", False)
        meta.setdefault("warnings", [])
        if trace_id is not None:
            meta.setdefault("trace_id", trace_id)
        envelope["meta"] = meta
        return envelope

    if isinstance(result, dict):
        payload = dict(result)
        contract_meta = _pop_contract_meta(payload)

        truncated = bool(contract_meta.get("truncated", payload.get("truncated", False)))
        limits = contract_meta.get("limits")
        warnings = contract_meta.get("warnings")
        trace_id = contract_meta.get("trace_id") or trace_id

        deprecated_error_message = None
        if payload.get("success") is False:
            deprecated_error_message = (
                payload.get("error_message")
                or payload.get("error")
                or payload.get("message")
                or "Filesystem handler returned success=false"
            )
        elif "error" in payload and payload.get("error"):
            deprecated_error_message = str(payload.get("error"))
        elif payload.get("error_code"):
            deprecated_error_message = str(payload.get("error_message") or payload.get("message") or "Filesystem error")

        if deprecated_error_message:
            error_code = str(
                payload.get("error_code") or infer_error_code_from_message(deprecated_error_message, default_error_code)
            )
            data = {
                key: value
                for key, value in payload.items()
                if key not in {"success", "error", "error_code", "error_message", "meta"}
            }
            detail = _resolve_error_detail(payload, data or None)
            return error_envelope(
                error_code=error_code,
                error_message=deprecated_error_message,
                started_at=started_at,
                data=data or None,
                detail=detail,
                hint=payload.get("hint"),
                next_action=payload.get("next_action"),
                remediation=payload.get("remediation"),
                truncated=truncated,
                limits=limits,
                warnings=warnings,
                trace_id=trace_id,
            )

        success = success_envelope(
            payload,
            started_at=started_at,
            truncated=truncated,
            limits=limits,
            warnings=warnings,
            trace_id=trace_id,
        )
        _normalize_error_object(success)
        return success

    if result is None:
        success = success_envelope(None, started_at=started_at, trace_id=trace_id)
        _normalize_error_object(success)
        return success

    success = success_envelope({"value": result}, started_at=started_at, trace_id=trace_id)
    _normalize_error_object(success)
    return success


def _coerce_default_max_output_chars(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        coerced = int(value)
    except Exception:
        return None
    return max(MIN_MAX_OUTPUT_CHARS, min(MAX_MAX_OUTPUT_CHARS, coerced))


def resolve_max_output_chars(
    params: dict[str, Any] | None,
    *,
    default_max_output_chars: int | None = None,
) -> int:
    config_default = _coerce_default_max_output_chars(default_max_output_chars)
    if config_default is not None:
        env_default = config_default
    else:
        raw_default = os.getenv("FILESYSTEM_MAX_OUTPUT_CHARS", "").strip()
        try:
            env_default = int(raw_default) if raw_default else DEFAULT_MAX_OUTPUT_CHARS
        except Exception:
            env_default = DEFAULT_MAX_OUTPUT_CHARS
        env_default = max(MIN_MAX_OUTPUT_CHARS, min(MAX_MAX_OUTPUT_CHARS, env_default))

    params = params or {}
    validation_error = validate_max_output_chars_param(params)
    if validation_error is not None:
        raise FilesystemToolError(
            FS_VALIDATION_FAILED,
            str(validation_error.get("error") or "max_output_chars is invalid"),
            data=validation_error.get("detail") if isinstance(validation_error.get("detail"), dict) else None,
        )
    requested = params.get("max_output_chars")
    if requested is None:
        return env_default

    return int(requested)


def validate_max_output_chars_param(params: dict[str, Any] | None) -> dict[str, Any] | None:
    params = params or {}
    requested = params.get("max_output_chars")
    if requested is None:
        return None

    if isinstance(requested, bool) or not isinstance(requested, int):
        return {
            "error": f"max_output_chars must be an integer between {MIN_MAX_OUTPUT_CHARS} and {MAX_MAX_OUTPUT_CHARS}.",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {
                "field": "max_output_chars",
                "provided": requested,
                "minimum": MIN_MAX_OUTPUT_CHARS,
                "maximum": MAX_MAX_OUTPUT_CHARS,
            },
            "hint": f"Use max_output_chars={MIN_MAX_OUTPUT_CHARS}..{MAX_MAX_OUTPUT_CHARS}.",
        }

    if requested < MIN_MAX_OUTPUT_CHARS or requested > MAX_MAX_OUTPUT_CHARS:
        return {
            "error": f"max_output_chars must be between {MIN_MAX_OUTPUT_CHARS} and {MAX_MAX_OUTPUT_CHARS}.",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {
                "field": "max_output_chars",
                "provided": requested,
                "minimum": MIN_MAX_OUTPUT_CHARS,
                "maximum": MAX_MAX_OUTPUT_CHARS,
            },
            "hint": f"Use max_output_chars={MIN_MAX_OUTPUT_CHARS}..{MAX_MAX_OUTPUT_CHARS}.",
        }

    return None


def resolve_response_view(
    params: dict[str, Any] | None,
    *,
    default: str = DEFAULT_RESPONSE_VIEW,
) -> str:
    raw = (params or {}).get("view")
    view = str(raw if raw is not None else default).strip().lower()
    if view not in VALID_RESPONSE_VIEWS:
        return default
    return view


def resolve_include_normalized_size(params: dict[str, Any] | None) -> bool:
    raw = (params or {}).get("include_normalized_size")
    if raw is None:
        return False
    return coerce_bool_value(raw, default=False)


def apply_output_view(
    envelope: dict[str, Any],
    *,
    view: str,
    include_normalized_size: bool,
) -> dict[str, Any]:
    return apply_filesystem_view_to_envelope(
        envelope,
        view=view,
        include_normalized_size=include_normalized_size,
    )


def _has_direct_file_diff(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    candidate = data.get("file_diff")
    return isinstance(candidate, dict) and candidate.get("type") == "file_diff"


def apply_output_chars_cap(
    envelope: dict[str, Any],
    *,
    max_output_chars: int,
) -> dict[str, Any]:
    if not isinstance(envelope, dict):
        return envelope

    data = envelope.get("data")
    if data is None:
        return envelope

    # Canonical file diffs are mutation evidence, not compactable previews.
    # The handler already emits the only authoritative before/after projection;
    # replacing it with a middle-truncated generic preview would make the UI
    # display an incorrect change. Transport/UI layers may virtualize rendering,
    # but this protocol envelope remains lossless.
    if _has_direct_file_diff(data):
        return envelope

    try:
        serialized = safe_json_dumps(data, ensure_ascii=False)
    except Exception:
        serialized = '{"_non_serializable_payload":true}'

    used_chars = len(serialized)
    if used_chars <= max_output_chars:
        return envelope

    capped_read_file_payload = None
    if _looks_like_read_file_payload(data):
        capped_read_file_payload = _cap_read_file_payload(
            data,
            max_output_chars=max_output_chars,
        )

    if capped_read_file_payload is not None:
        envelope["data"] = capped_read_file_payload
    else:
        structured_preview_payload = _build_structured_preview_payload(
            data,
            max_output_chars=max_output_chars,
            used_chars=used_chars,
        )
        if structured_preview_payload is not None:
            envelope["data"] = structured_preview_payload
        else:
            preview_budget = max(128, min(max_output_chars // 2, 20_000))
            preview = truncate_text_middle(serialized, max_chars=preview_budget)

            envelope["data"] = {
                "truncated": True,
                "reason": "max_output_chars_exceeded",
                "preview_strategy": "string_middle",
                "max_output_chars": max_output_chars,
                "used_output_chars": used_chars,
                "preview": preview,
            }

    meta = envelope.get("meta")
    if not isinstance(meta, dict):
        meta = {}
        envelope["meta"] = meta

    meta["truncated"] = True
    warnings = list(meta.get("warnings") or [])
    cap_warning = (
        f"max_output_chars exceeded ({max_output_chars}). "
        "Large payload was replaced with a compact preview."
    )
    if cap_warning not in warnings:
        warnings.append(cap_warning)
    meta["warnings"] = warnings

    limits = meta.get("limits")
    if not isinstance(limits, dict):
        limits = {}
    limits["max_output_chars"] = max_output_chars
    limits["used_output_chars"] = used_chars
    meta["limits"] = limits
    return envelope


def ensure_filesystem_envelope(
    result: Any,
    *,
    started_at: float | None = None,
    default_error_code: str = FS_INTERNAL_ERROR,
    trace_id: str | None = None,
) -> dict[str, Any]:
    """Normalize arbitrary result into filesystem SSOT envelope."""
    return normalize_deprecated_result(
        result,
        started_at=started_at if started_at is not None else start_timer(),
        default_error_code=default_error_code,
        trace_id=trace_id,
    )


__all__ = [
    "DEFAULT_MAX_OUTPUT_CHARS",
    "DEFAULT_RESPONSE_VIEW",
    "VALID_RESPONSE_VIEWS",
    "apply_output_view",
    "apply_output_chars_cap",
    "ensure_filesystem_envelope",
    "normalize_deprecated_result",
    "resolve_include_normalized_size",
    "resolve_max_output_chars",
    "resolve_response_view",
    "validate_max_output_chars_param",
]
