"""Filesystem reading: batch/media handlers."""

from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Any

from kait_os_main.core.filesystem import FileService
from kait_os_main.services.assets import AssetContractError, get_assets_service

from ..core.base import _guess_mime_type
from ..contracts import attach_contract_meta, attach_contract_meta_with_guard, filesystem_public_handler
from ..core.access import resolve_accessible_path
from ..core.errors import FS_INTERNAL_ERROR, FS_NOT_FILE, FS_TOO_LARGE, FS_VALIDATION_FAILED
from ..core.file_version import FILE_VERSION_FIELD, file_version
from ..core.limits import build_limit_guard
from ..core.params import coerce_bool, coerce_int, coerce_str_list
from ..core.size_fields import apply_size_fields, utf8_size
from .common import (
    build_binary_preview_payload,
    decode_text_prefix_with_boundary_trim,
    normalize_text_newlines,
    read_limited_bytes,
)

logger = logging.getLogger(__name__)

_MAX_MEDIA_FILE_BYTES = 50 * 1024 * 1024
_DEFAULT_BASE64_MAX_BYTES = 1 * 1024 * 1024
_PDF_MIME_TYPE = "application/pdf"
_PAGE_SELECTION_ERROR_CODES = frozenset({"invalid_pages", "pdf_pages_out_of_range"})


def _build_text_batch_payload(
    *,
    content: str,
    raw_truncated: bool,
    returned_bytes: int,
    encoding: str,
    max_lines_per_file: int | None,
    normalize_newlines: bool,
    guard,
) -> dict:
    payload: dict = {}
    content = normalize_text_newlines(content, normalize_newlines)
    payload["encoding"] = encoding

    if max_lines_per_file:
        lines = content.splitlines(True)
        if len(lines) > max_lines_per_file:
            content = "".join(lines[:max_lines_per_file])
            payload["truncated"] = True
            payload["total_lines"] = len(lines)
            payload["returned_lines"] = max_lines_per_file
            guard.mark_truncated("max_lines_per_file applied to at least one file.")

    if raw_truncated:
        payload["truncated"] = True
        payload["truncation_reason"] = "max_total_bytes_exceeded"
        payload["truncation_info"] = {
            "mode": "max_total_bytes",
            "returned_bytes": returned_bytes,
        }
        guard.mark_truncated("max_total_bytes reached while reading multiple files.")

    payload["content"] = content
    return payload


def _build_skipped_batch_item(
    *,
    path_str: str,
    max_total_bytes: int,
) -> dict:
    payload = {
        "path": path_str,
        "skipped": True,
        "truncated": True,
        "content_omitted": True,
        "truncation_reason": "max_total_bytes_exceeded",
        "truncation_info": {
            "mode": "max_total_bytes",
            "returned_bytes": 0,
            "max_total_bytes": max_total_bytes,
            "skipped": True,
        },
    }
    apply_size_fields(payload, on_disk_bytes=0, normalized_utf8_bytes=0)
    return payload


def _build_budget_exhausted_placeholders(
    *,
    paths: list[str],
    max_total_bytes: int,
    max_results: int,
    current_result_count: int,
) -> list[dict]:
    remaining_capacity = max(0, max_results - current_result_count)
    if remaining_capacity <= 0:
        return []
    return [
        _build_skipped_batch_item(path_str=path_str, max_total_bytes=max_total_bytes)
        for path_str in paths[:remaining_capacity]
    ]


def _decode_batch_content(
    *,
    raw: bytes,
    raw_truncated: bool,
    encoding: str,
    max_lines_per_file: int | None,
    normalize_newlines: bool,
    guard,
) -> dict:
    payload: dict = {}
    try:
        return _build_text_batch_payload(
            content=raw.decode(encoding=encoding),
            raw_truncated=raw_truncated,
            returned_bytes=len(raw),
            encoding=encoding,
            max_lines_per_file=max_lines_per_file,
            normalize_newlines=normalize_newlines,
            guard=guard,
        )
    except UnicodeDecodeError:
        if raw_truncated:
            decoded = decode_text_prefix_with_boundary_trim(raw, encoding=encoding)
            if decoded is not None:
                content, returned_bytes = decoded
                return _build_text_batch_payload(
                    content=content,
                    raw_truncated=True,
                    returned_bytes=returned_bytes,
                    encoding=encoding,
                    max_lines_per_file=max_lines_per_file,
                    normalize_newlines=normalize_newlines,
                    guard=guard,
                )
        preview = build_binary_preview_payload(raw, encoding="base64")
        payload["content"] = preview["content"]
        payload["encoding"] = "base64"
        payload["binary"] = True
        payload["preview_bytes"] = preview["preview_bytes"]
        payload["content_omitted"] = preview["content_omitted"]
        if preview["content_omitted"]:
            payload["truncated"] = True
            payload["truncation_info"] = {
                "mode": "binary_preview",
                "preview_bytes": preview["preview_bytes"],
                "total_bytes": preview["total_bytes"],
            }
        if raw_truncated:
            payload["truncated"] = True
            payload["truncation_reason"] = "max_total_bytes_exceeded"
            payload["truncation_info"] = {
                "mode": "binary_max_total_bytes",
                "returned_bytes": len(raw),
                "preview_bytes": preview["preview_bytes"],
            }
            guard.mark_truncated("Binary payload exceeded max_total_bytes; partial payload returned.")
        return payload


async def _read_single_file_item(
    file_service: FileService,
    *,
    fs,
    path_str: str,
    context: dict[str, Any] | None,
    encoding: str,
    max_lines_per_file: int | None,
    normalize_newlines: bool,
    guard,
    remaining_bytes: int,
) -> tuple[dict, bool]:
    result_item: dict = {"path": path_str}
    try:
        if not isinstance(path_str, str):
            raise ValueError(f"Invalid path type: {type(path_str)}")

        path, path_error = await resolve_accessible_path(
            file_service,
            path_str,
            require_exists=True,
            require_file=True,
        )
        if path_error:
            result_item["error"] = str(path_error.get("error") or "Invalid path")
            result_item["error_code"] = str(path_error.get("error_code") or "FS_VALIDATION_FAILED")
            result_item["detail"] = path_error.get("detail")
            apply_size_fields(result_item, on_disk_bytes=0, normalized_utf8_bytes=0)
            return result_item, False
        assert path is not None
        result_item["path"] = str(path)

        stat = await fs.stat(path)
        file_size = int(stat["size"])
        per_file_budget = min(max(1, remaining_bytes), guard.max_total_bytes)
        raw, raw_truncated = await read_limited_bytes(fs, path, per_file_budget)
        result_item.update(
            _decode_batch_content(
                raw=raw,
                raw_truncated=raw_truncated,
                encoding=encoding,
                max_lines_per_file=max_lines_per_file,
                normalize_newlines=normalize_newlines,
                guard=guard,
            )
        )
        if not raw_truncated:
            result_item[FILE_VERSION_FIELD] = file_version(raw)
        if result_item.get("binary"):
            apply_size_fields(
                result_item,
                on_disk_bytes=file_size,
                normalized_utf8_bytes=file_size,
            )
        else:
            apply_size_fields(
                result_item,
                on_disk_bytes=file_size,
                normalized_utf8_bytes=utf8_size(result_item.get("content", "")),
            )
        guard.try_consume(add_nodes=1, add_bytes=len(raw), add_results=1)
        return result_item, True
    except Exception as e:
        result_item["error"] = str(e)
        result_item["error_code"] = FS_INTERNAL_ERROR
        result_item["detail"] = {"path": path_str}
        apply_size_fields(result_item, on_disk_bytes=0, normalized_utf8_bytes=0)
        return result_item, False


@filesystem_public_handler(default_view="compact")
async def read_multiple_files(params: dict, context: dict | None = None) -> dict:
    """여러 파일을 동시에 읽기."""
    file_service = FileService.from_context(context)
    fs = file_service.fs
    guard = build_limit_guard(params, tool_name="read_multiple_files")
    paths = coerce_str_list(params.get("paths"))

    if not paths:
        return {
            "error": "No paths provided",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "paths", "expected": "non-empty array"},
        }

    max_lines_per_file = params.get("max_lines_per_file")
    if max_lines_per_file is not None:
        max_lines_per_file = coerce_int(max_lines_per_file, guard.max_nodes, minimum=1)
    encoding = str(params.get("encoding", "utf-8"))
    normalize_newlines = coerce_bool(params.get("normalize_newlines", True), True)

    files = []
    successful_count = 0
    failed_count = 0

    for index, path_str in enumerate(paths):
        if not guard.can_continue():
            break
        if len(files) >= guard.max_results:
            guard.mark_truncated(f"max_results exceeded ({guard.max_results}).")
            break

        remaining_bytes = max(0, guard.max_total_bytes - guard.used_total_bytes)
        if remaining_bytes <= 0:
            guard.mark_truncated(f"max_total_bytes exceeded ({guard.max_total_bytes}).")
            placeholders = _build_budget_exhausted_placeholders(
                paths=paths[index:],
                max_total_bytes=guard.max_total_bytes,
                max_results=guard.max_results,
                current_result_count=len(files),
            )
            files.extend(placeholders)
            failed_count += len(placeholders)
            break

        item, ok = await _read_single_file_item(
            file_service,
            fs=fs,
            path_str=path_str,
            context=context,
            encoding=encoding,
            max_lines_per_file=max_lines_per_file,
            normalize_newlines=normalize_newlines,
            guard=guard,
            remaining_bytes=remaining_bytes,
        )
        if ok:
            successful_count += 1
        else:
            failed_count += 1
        files.append(item)

        remaining_bytes = max(0, guard.max_total_bytes - guard.used_total_bytes)
        if remaining_bytes <= 0 and index + 1 < len(paths):
            placeholders = _build_budget_exhausted_placeholders(
                paths=paths[index + 1 :],
                max_total_bytes=guard.max_total_bytes,
                max_results=guard.max_results,
                current_result_count=len(files),
            )
            files.extend(placeholders)
            failed_count += len(placeholders)
            break

    return attach_contract_meta_with_guard(
        {
            "files": files,
            "successful_count": successful_count,
            "failed_count": failed_count,
            "truncated": guard.truncated,
        },
        guard=guard,
    )


def _media_kind(mime_type: str) -> str | None:
    """image/audio/video, or pdf (perceived as page images); None for anything else."""
    if mime_type == _PDF_MIME_TYPE:
        return "pdf"
    kind = mime_type.split("/", 1)[0]
    return kind if kind in {"image", "audio", "video"} else None


def _perception_failure(error: AssetContractError) -> dict[str, Any]:
    """The first concrete source failure, falling back to the aggregate perception error."""
    failures = (error.detail or {}).get("failures") if isinstance(error.detail, dict) else None
    first = failures[0] if isinstance(failures, list) and failures and isinstance(failures[0], dict) else {}
    return {
        "error_code": str(first.get("error_code") or error.error_code),
        "message": str(first.get("error") or error),
        "detail": dict(first.get("detail") or error.detail or {}),
    }


async def _perceive_for_model(
    path_obj: Path,
    *,
    media_kind: str,
    byte_size: int,
    pages: Any,
    context: dict | None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Model-visible segments from the assets perception owner.

    A local ``file://`` URL is not loadable at the provider boundary, so the part
    the model sees is materialized as a canonical ``/files`` asset instead.
    """
    budget = max(1024, byte_size)
    request: dict[str, Any] = {
        "source": str(path_obj),
        "target_type": "image" if media_kind == "pdf" else media_kind,
        "max_bytes_per_source": budget,
        "max_total_bytes": budget,
    }
    if pages not in (None, "", []):
        request["pages"] = pages
    try:
        perceived = await get_assets_service().perceive(request, context=context)
    except AssetContractError as error:
        return [], _perception_failure(error)
    return list(perceived.get("segments") or []), None


@filesystem_public_handler()
async def read_media_file(params: dict, context: dict | None = None) -> dict:
    """미디어 파일(이미지, 오디오, 비디오, PDF 페이지) 읽기."""
    file_service = FileService.from_context(context)
    fs = file_service.fs
    path = params.get("path")
    include_base64 = coerce_bool(params.get("include_base64", False), False)
    base64_max_bytes = coerce_int(
        params.get("base64_max_bytes", _DEFAULT_BASE64_MAX_BYTES),
        _DEFAULT_BASE64_MAX_BYTES,
        minimum=1024,
        maximum=_MAX_MEDIA_FILE_BYTES,
    )
    pages = params.get("pages")

    if not path:
        return {
            "error": "Path is required",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "path", "expected": "non-empty string"},
        }

    try:
        path_obj, path_error = await resolve_accessible_path(
            file_service,
            path,
            require_exists=True,
            require_file=True,
        )
        if path_error:
            return path_error
        assert path_obj is not None

        mime_type = _guess_mime_type(path_obj)
        media_kind = _media_kind(mime_type)
        if media_kind is None:
            return {
                "error": f"Not a media file: {mime_type}",
                "error_code": FS_NOT_FILE,
                "detail": {"path": str(path_obj), "mime_type": mime_type},
                "hint": "read_media_file reads image, audio, video and PDF files; use file_ops.read for text.",
            }
        if media_kind != "pdf" and pages not in (None, "", []):
            return {
                "error": "pages applies to PDF files only",
                "error_code": FS_VALIDATION_FAILED,
                "detail": {"field": "pages", "path": str(path_obj), "mime_type": mime_type},
            }
        file_size = int((await fs.stat(path_obj))["size"])
        if file_size > _MAX_MEDIA_FILE_BYTES:
            return {
                "error": "File too large (>50MB)",
                "error_code": FS_TOO_LARGE,
                "detail": {"path": str(path_obj), "max_size_bytes": _MAX_MEDIA_FILE_BYTES},
            }

        payload = {
            "path": str(path_obj),
            "mime_type": mime_type,
            "media_type": mime_type,
            "size_bytes": file_size,
            "binary": True,
            "base64_included": False,
            "truncated": False,
        }
        warnings: list[str] = []
        output_segments: list[dict[str, Any]] | None = None

        if include_base64:
            content_bytes, truncated = await read_limited_bytes(fs, path_obj, base64_max_bytes)
            content_base64 = base64.b64encode(content_bytes).decode("ascii")
            payload.update(
                {
                    "content": content_base64,
                    "content_base64": content_base64,
                    "encoding": "base64",
                    "base64_included": True,
                    "base64_max_bytes": base64_max_bytes,
                    "included_bytes": len(content_bytes),
                    "truncated": truncated,
                }
            )

            if truncated:
                payload["truncation_info"] = {
                    "mode": "base64_max_bytes",
                    "returned_bytes": len(content_bytes),
                    "max_bytes": base64_max_bytes,
                    "total_bytes": file_size,
                }
                payload["next"] = {
                    "hint": "Increase base64_max_bytes to include full media payload, or use include_base64=false for compact metadata.",
                }
                warnings.append(
                    f"Base64 payload exceeded base64_max_bytes ({base64_max_bytes}); partial payload returned."
                )
            elif media_kind != "pdf":
                # The complete bytes are inline already; a data URL is directly model-visible.
                segment_type = "image_url" if media_kind == "image" else media_kind
                data_url = f"data:{mime_type};base64,{content_base64}"
                output_segments = [
                    {
                        "type": segment_type,
                        f"{media_kind}_url": {"url": data_url} if media_kind == "image" else data_url,
                        "mime_type": mime_type,
                    }
                ]
        else:
            payload["base64_max_bytes"] = base64_max_bytes
            payload["next"] = {
                "hint": "Set include_base64=true to include inline base64 payload when required.",
            }
            warnings.append("Base64 payload omitted by default (include_base64=false).")

        if output_segments is None:
            output_segments, failure = await _perceive_for_model(
                path_obj,
                media_kind=media_kind,
                byte_size=file_size,
                pages=pages,
                context=context,
            )
            if failure is not None:
                if failure["error_code"] in _PAGE_SELECTION_ERROR_CODES:
                    return {
                        "error": failure["message"],
                        "error_code": FS_VALIDATION_FAILED,
                        "detail": {"field": "pages", "path": str(path_obj), **failure["detail"]},
                    }
                warnings.append(
                    f"Media is not attached for model perception ({failure['error_code']}): {failure['message']}"
                )
        if output_segments:
            payload["output_segments"] = output_segments

        apply_size_fields(payload, on_disk_bytes=file_size, normalized_utf8_bytes=file_size)
        return attach_contract_meta(
            payload,
            truncated=bool(payload.get("truncated")),
            limits={
                "base64_max_bytes": base64_max_bytes,
                "max_media_file_bytes": _MAX_MEDIA_FILE_BYTES,
            },
            warnings=warnings,
        )
    except Exception as e:
        logger.error("Error reading media file: %s", e)
        return {"error": str(e), "error_code": FS_INTERNAL_ERROR}


__all__ = [
    "read_media_file",
    "read_multiple_files",
]
