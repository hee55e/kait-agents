"""Filesystem management: delete handler."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from kait_os_main.core.filesystem import FileService
from kait_os_main.core.runtime.mounts import RuntimeMountNotFound

from ..contracts import filesystem_public_handler
from ..core.errors import FS_INTERNAL_ERROR, FS_NOT_FOUND, FS_PERMISSION_DENIED, FS_VALIDATION_FAILED
from .common import emit_directory_event_safe, emit_file_event_safe, get_path_not_found_hint
from ..core.params import coerce_bool

logger = logging.getLogger(__name__)


async def _validate_directory_delete(
    file_service: FileService,
    *,
    target_path: Path,
    recursive: bool,
    force: bool,
) -> dict[str, Any] | None:
    if not recursive:
        entries = await file_service.iterdir(target_path)
        if any(True for _ in entries):
            return {
                "error": f"Directory is not empty. Use recursive=true to delete: {target_path}",
                "error_code": FS_VALIDATION_FAILED,
                "detail": {"path": str(target_path), "recursive": False},
                "hint": "Set recursive=true to delete directory and all contents",
            }
        return None

    if force:
        return None

    item_count = len(await file_service.glob(target_path, "*", recursive=True))
    if item_count > 100:
        return {
            "error": f"Directory contains {item_count} items. Use force=true to confirm deletion.",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"path": str(target_path), "item_count": item_count, "force": False},
            "item_count": item_count,
            "hint": "Set force=true to confirm deletion of many items",
        }
    return None


@filesystem_public_handler()
async def delete_file(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """파일 또는 디렉토리 삭제 (사용자별 권한)."""
    file_service = FileService.from_context(context)
    path = params.get("path")
    recursive = coerce_bool(params.get("recursive", False), False)
    force = coerce_bool(params.get("force", False), False)
    ignore_errors = coerce_bool(params.get("ignore_errors", False), False)

    if not path:
        return {
            "error": "Path is required",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "path", "expected": "non-empty string"},
        }

    try:
        target_path = await file_service.resolve_path(path, capability="write")
        if not await file_service.exists(target_path):
            if ignore_errors:
                return {
                    "path": str(target_path),
                    "deleted": False,
                    "message": f"Path does not exist (ignored): {target_path}",
                }
            hint = await get_path_not_found_hint(file_service, target_path)
            return {
                "error": f"Path does not exist: {target_path}{f' {hint}' if hint else ''}",
                "error_code": FS_NOT_FOUND,
                "detail": {"field": "path", "path": str(target_path)},
            }

        if await file_service.is_file(target_path):
            await file_service.unlink(target_path)
            await emit_file_event_safe(
                context,
                action="deleted",
                path=target_path,
                data={"type": "file"},
                warning_label="[OrganicSync] Failed to emit delete event",
            )
            return {
                "path": str(target_path),
                "type": "file",
                "deleted": True,
                "message": f"File deleted successfully: {target_path}",
            }

        if await file_service.is_dir(target_path):
            validation_error = await _validate_directory_delete(
                file_service,
                target_path=target_path,
                recursive=recursive,
                force=force,
            )
            if validation_error:
                return validation_error

            if recursive:
                await file_service.rmtree(target_path)
            else:
                await file_service.rmdir(target_path)
            await emit_directory_event_safe(
                context,
                action="deleted",
                path=target_path,
                data={"type": "directory", "recursive": recursive},
                warning_label="[OrganicSync] Failed to emit delete dir event",
            )
            return {
                "path": str(target_path),
                "type": "directory",
                "deleted": True,
                "recursive": recursive,
                "message": f"Directory deleted successfully: {target_path}",
            }

        return {
            "error": f"Unknown path type: {target_path}",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "path", "path": str(target_path)},
        }
    except RuntimeMountNotFound as e:
        return {"error": str(e), "error_code": FS_VALIDATION_FAILED}
    except PermissionError as e:
        return {"error": f"Permission denied: {str(e)}", "error_code": FS_PERMISSION_DENIED}
    except Exception as e:
        logger.error("Error deleting path: %s", e)
        return {"error": str(e), "error_code": FS_INTERNAL_ERROR}


__all__ = [
    "delete_file",
]
