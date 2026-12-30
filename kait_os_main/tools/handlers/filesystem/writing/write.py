"""Filesystem writing: write_file handler."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from kait_os_main.core.filesystem import FileService
from kait_os_main.core.filesystem.recovery import active_recovery

from ..contracts import attach_file_diff, build_file_diff, build_file_diff_file, filesystem_public_handler
from ..core.access import build_path_error_payload
from ..core.errors import FS_INTERNAL_ERROR, FS_NOT_FILE, FS_NOT_FOUND, FS_VALIDATION_FAILED, coerce_filesystem_error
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
    MAX_PREVIEW_LINES,
    MISSING_MUTATION_REASON,
    format_snippet,
    get_emitter_from_context,
    normalize_mutation_reason,
    validate_content,
)

try:
    from ..linting import validate_and_fix

    HAS_LINTING = True
except ImportError:
    HAS_LINTING = False

logger = logging.getLogger(__name__)


def _apply_fallback_validation(
    *,
    result: dict[str, Any],
    content: str,
    path: Path,
    skip_validation: bool,
) -> bool | None:
    validation_result = validate_content(content, str(path), skip_validation)
    if not validation_result:
        return None

    passed = validation_result.get("valid", True)
    result["validation"] = {
        "passed": passed,
        "checked": validation_result.get("checked", True),
        "language": validation_result.get("language"),
        "errors": validation_result.get("errors", []),
        "warnings": validation_result.get("warnings", []),
    }
    if validation_result.get("errors"):
        error_count = len(validation_result["errors"])
        result["validation_hint"] = (
            f"File saved but has {error_count} syntax error(s). "
            f"Consider fixing: {validation_result['errors'][0].get('message', '')}"
        )
    return passed


async def _apply_post_write_validation(
    *,
    file_service: FileService,
    path: Path,
    content: str,
    encoding: str,
    skip_validation: bool,
    context: dict[str, Any] | None,
    result: dict[str, Any],
) -> bool | None:
    if active_recovery() is not None or not HAS_LINTING or skip_validation:
        return _apply_fallback_validation(
            result=result,
            content=content,
            path=path,
            skip_validation=skip_validation,
        )

    try:
        lint_env = await validate_and_fix(
            {
                "path": str(path),
                "auto_fix": True,
                "language": None,
            },
            context,
        )
        lint_result = (lint_env.get("data") or {}) if isinstance(lint_env, dict) else {}
        if isinstance(lint_env, dict) and not lint_env.get("success"):
            lint_result = {
                "valid": False,
                "error": lint_env.get("error_message"),
                "hint": None,
                "language": None,
                "auto_fixed": False,
                "fix_tool": None,
            }

        if lint_result.get("valid"):
            if lint_result.get("auto_fixed"):
                new_content = await file_service.read_text(path, encoding=encoding)
                result["_normalized_content"] = new_content
                result["auto_fixed"] = True
                result["fix_tool"] = lint_result.get("fix_tool")
                result["message"] += f" (Auto-fixed by {lint_result.get('fix_tool')})"
            return True

        result["validation"] = {
            "passed": False,
            "language": lint_result.get("language"),
            "error": lint_result.get("error"),
        }
        result["validation_hint"] = (
            f"⚠️ Syntax error detected. {lint_result.get('hint', 'Please review and fix.')}\\n"
            f"Error: {lint_result.get('error')}"
        )
        return False
    except Exception as lint_err:
        logger.debug("Post-write lint check failed: %s", lint_err)
        return None


def _attach_preview(result: dict[str, Any], content: str, show_preview: bool) -> None:
    if not show_preview or not content:
        return
    content_lines = content.split("\n")
    preview_lines = content_lines[:MAX_PREVIEW_LINES]
    snippet_tuples = [(i + 1, line) for i, line in enumerate(preview_lines)]
    result["snippet"] = format_snippet(snippet_tuples)
    if len(content_lines) > MAX_PREVIEW_LINES:
        result["snippet"] += f"\n... ({len(content_lines) - MAX_PREVIEW_LINES} more lines)"


async def _emit_write_event(
    *,
    context: dict[str, Any] | None,
    path: Path,
    content: str,
    existed_before: bool,
    validation_passed: bool | None,
    reason: str | None = None,
) -> None:
    try:
        emitter = get_emitter_from_context(context)
        await emitter.emit_file_event(
            action="created" if not existed_before else "updated",
            path=str(path),
            data={
                "size": len(content),
                "lines": content.count("\n") + 1,
                "name": path.name,
                "validation_passed": validation_passed,
                **({"reason": reason} if reason else {}),
            },
        )
    except Exception as emit_err:
        logger.debug("Failed to emit file event: %s", emit_err)


@filesystem_public_handler(default_view="compact")
async def write_file(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """파일 쓰기 with preview snippet and validation."""
    file_service = FileService.from_context(context)
    path = params.get("path")
    content = params.get("content", "")
    encoding, encoding_error = parse_text_encoding_param(params.get("encoding", "utf-8"), default="utf-8")
    if encoding_error:
        return encoding_error
    create_dirs = coerce_bool(params.get("create_dirs", False), False)
    dry_run = coerce_bool(params.get("dry_run", False), False)
    overwrite = coerce_bool(params.get("overwrite", True), True)
    show_preview = coerce_bool(params.get("show_preview", True), True)
    skip_validation = coerce_bool(params.get("skip_validation", False), False)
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

    try:
        path_obj = await file_service.resolve_path(path, capability="write")
        recovery = active_recovery()
        existed_before = (recovery.original(path_obj) is not None if recovery is not None
                          else await file_service.exists(path_obj))
        if existed_before:
            if not await file_service.is_file(path_obj):
                return build_path_error_payload(
                    error_code=FS_NOT_FILE,
                    message=f"Path is not a file: {path_obj}",
                    path=path_obj,
                )
            if not overwrite:
                return {
                    "error": f"File already exists and overwrite=false: {path_obj}",
                    "error_code": FS_VALIDATION_FAILED,
                    "detail": {"field": "path", "path": str(path_obj), "overwrite": False},
                    "hint": "Set overwrite=true or omit overwrite to replace the existing file.",
                }

        if expected_version is not None and not existed_before:
            return file_changed_error(path=path_obj, expected=expected_version, current=None)

        is_crlf = False
        original_content = ""
        original_bytes: bytes | None = None

        parent_exists = await file_service.exists(path_obj.parent)
        if create_dirs and not dry_run and recovery is None:
            await file_service.mkdir(path_obj.parent, parents=True, exist_ok=True)
        elif not parent_exists and not (dry_run and create_dirs):
            return {
                "error": (
                    f"Parent directory does not exist: {path_obj.parent}. "
                    "Use create_dirs=true to create it automatically."
                ),
                "error_code": FS_NOT_FOUND,
                "detail": {
                    "field": "path",
                    "path": str(path_obj),
                    "parent": str(path_obj.parent),
                    "create_dirs_available": True,
                },
            }

        if existed_before:
            original_bytes = recovery.original(path_obj) if recovery else await file_service.read_bytes(path_obj)
            assert original_bytes is not None
            if expected_version is not None and file_version(original_bytes) != expected_version:
                return file_changed_error(path=path_obj, expected=expected_version, current=original_bytes)
            is_crlf = b"\r\n" in original_bytes
            original_content = original_bytes.decode(str(encoding), errors="replace")
            if is_crlf:
                original_content = original_content.replace("\r\n", "\n")

        final_content = content.replace("\n", "\r\n") if is_crlf else content
        final_bytes = final_content.encode(encoding)
        result = {
            "path": str(path_obj),
            "created": not existed_before,
            "dry_run": dry_run,
            "message": f"{'[DRY RUN] Would create' if dry_run and not existed_before else '[DRY RUN] Would update' if dry_run else 'Created' if not existed_before else 'Updated'}: {path_obj.name}",
        }
        if dry_run and create_dirs and not parent_exists:
            result["would_create_parent_dirs"] = True

        if dry_run:
            validation_passed = _apply_fallback_validation(
                result=result,
                content=content,
                path=path_obj,
                skip_validation=skip_validation,
            )
            normalized_text = content
            on_disk_size = len(final_bytes)
        else:
            if recovery is not None:
                result.update(await recovery.execute({path_obj: final_bytes}))
            elif original_bytes is not None and expected_version is not None:
                # Compare-and-swap: commit only over the exact bytes that were verified.
                if not await file_service.write_bytes_if_unchanged(path_obj, expected=original_bytes, content=final_bytes):
                    current = await file_service.read_bytes(path_obj) if await file_service.exists(path_obj) else None
                    return file_changed_error(path=path_obj, expected=expected_version, current=current)
            else:
                await file_service.write_bytes(path_obj, final_bytes)
            validation_passed = await _apply_post_write_validation(
                file_service=file_service,
                path=path_obj,
                content=content,
                encoding=str(encoding),
                skip_validation=skip_validation,
                context=context,
                result=result,
            )
            normalized_text = str(result.pop("_normalized_content", content))
            on_disk_stat = await file_service.stat(path_obj)
            on_disk_size = int(on_disk_stat["size"])
            # A formatter auto-fix rewrites the file after our write; version what is on disk.
            result[FILE_VERSION_FIELD] = file_version(
                await file_service.read_bytes(path_obj) if result.get("auto_fixed") else final_bytes
            )
        apply_size_fields(
            result,
            on_disk_bytes=on_disk_size,
            normalized_utf8_bytes=utf8_size(normalized_text),
        )
        _attach_preview(result, normalized_text, show_preview)
        attach_file_diff(
            result,
            build_file_diff(
                operation="write",
                dry_run=dry_run,
                files=[
                    build_file_diff_file(
                        path=path_obj,
                        before=original_content,
                        after=normalized_text,
                    )
                ],
            ),
        )
        if not dry_run:
            await _emit_write_event(
                context=context,
                path=path_obj,
                content=normalized_text,
                existed_before=existed_before,
                validation_passed=validation_passed,
                reason=reason,
            )
        return result
    except Exception as e:
        logger.error("Error writing file: %s", e)
        fs_error = coerce_filesystem_error(e, default_code=FS_INTERNAL_ERROR)
        detail = dict(fs_error.data or {})
        detail.setdefault("field", "path")
        if path:
            detail.setdefault("path", str(path))
        return {"error": fs_error.error_message, "error_code": fs_error.error_code, "detail": detail}


__all__ = [
    "write_file",
]
