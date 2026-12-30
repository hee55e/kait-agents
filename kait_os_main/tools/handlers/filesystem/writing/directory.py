"""Filesystem writing: directory handlers."""

from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.filesystem import FileService

from ..contracts import filesystem_public_handler
from ..core.errors import FS_INTERNAL_ERROR, FS_VALIDATION_FAILED
from ..core.params import coerce_bool
from .common import get_emitter_from_context

logger = logging.getLogger(__name__)


async def _emit_directory_created(context: dict[str, Any] | None, path) -> None:
    try:
        emitter = get_emitter_from_context(context)
        await emitter.emit_directory_event(
            action="created",
            path=str(path),
            data={"name": path.name, "created": True},
        )
    except Exception as emit_err:
        logger.debug("Failed to emit directory event: %s", emit_err)


@filesystem_public_handler(default_view="compact")
async def create_directory(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """디렉토리 생성."""
    file_service = FileService.from_context(context)
    path = params.get("path")
    exist_ok = coerce_bool(params.get("exist_ok", True), True)

    if not path:
        return {
            "error": "Path is required",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "path", "expected": "non-empty string"},
        }

    try:
        path_obj = await file_service.resolve_path(path, capability="write")
        already_exists = await file_service.exists(path_obj)
        if already_exists and not exist_ok:
            return {
                "error": f"Path already exists: {path_obj}",
                "error_code": FS_VALIDATION_FAILED,
                "detail": {"path": str(path_obj), "exist_ok": False},
            }

        created = not already_exists
        if created:
            await file_service.mkdir(path_obj, parents=True, exist_ok=False)
            await _emit_directory_created(context, path_obj)

        return {
            "path": str(path_obj),
            "created": created,
            "message": f"{'Directory created successfully' if created else 'Directory already exists'}: {path_obj}",
        }
    except Exception as e:
        logger.error("Error creating directory: %s", e)
        return {"error": str(e), "error_code": FS_INTERNAL_ERROR}


__all__ = [
    "create_directory",
]
