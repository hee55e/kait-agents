"""Filesystem management: copy handler."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from kait_os_main.core.filesystem import FileService

from ..contracts import filesystem_public_handler
from ..core.errors import FS_INTERNAL_ERROR, FS_VALIDATION_FAILED
from ..core.size_fields import apply_size_fields
from .common import (
    copytree_replacing_target_safely,
    destination_exists_error,
    emit_directory_event_safe,
    emit_file_event_safe,
    resolve_path_relation,
    source_destination_overlap_error,
    source_destination_required_error,
    source_not_found_error,
)
from ..core.params import coerce_bool

logger = logging.getLogger(__name__)


async def _count_copied_files(file_service: FileService, dest_path: Path) -> int:
    descendants = await file_service.glob(dest_path, "*", recursive=True)
    file_count = 0
    for path in descendants:
        try:
            if await file_service.is_file(path):
                file_count += 1
        except Exception:
            continue
    return file_count


@filesystem_public_handler()
async def copy_file(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """파일/디렉토리 복사 (사용자별 권한)."""
    file_service = FileService.from_context(context)
    source = params.get("source")
    destination = params.get("destination")
    overwrite = coerce_bool(params.get("overwrite", False), False)

    if not source or not destination:
        return source_destination_required_error()

    try:
        source_path = await file_service.resolve_path(source, capability="read")
        dest_path = await file_service.resolve_path(destination, capability="write")
        if not await file_service.exists(source_path):
            return await source_not_found_error(file_service, source_path)

        source_is_file = await file_service.is_file(source_path)
        source_is_dir = await file_service.is_dir(source_path)
        target_path = dest_path
        if source_is_file and await file_service.exists(dest_path) and await file_service.is_dir(dest_path):
            target_path = dest_path / source_path.name

        relation = resolve_path_relation(source_path, target_path)
        if source_is_dir and relation != "disjoint":
            return source_destination_overlap_error(
                source_path,
                target_path,
                relation=relation,
                operation="copy",
            )
        if source_is_file and relation == "same":
            return source_destination_overlap_error(
                source_path,
                target_path,
                relation=relation,
                operation="copy",
            )

        if await file_service.exists(target_path) and not overwrite:
            return destination_exists_error(
                target_path,
                hint_text="Set overwrite=true to replace existing file/directory",
            )

        await file_service.mkdir(target_path.parent, parents=True, exist_ok=True)
        if source_is_file:
            await file_service.copy(source_path, target_path)
            file_size = (await file_service.stat(target_path))["size"]
            await emit_file_event_safe(
                context,
                action="created",
                path=target_path,
                data={"copied_from": str(source_path), "size": file_size},
                warning_label="[OrganicSync] Failed to emit copy event",
            )
            payload = {
                "source": str(source_path),
                "destination": str(target_path),
                "type": "file",
                "message": f"File copied successfully: {source_path.name} -> {target_path.name}",
            }
            apply_size_fields(payload, on_disk_bytes=int(file_size), normalized_utf8_bytes=int(file_size))
            return payload

        if source_is_dir:
            if await file_service.exists(target_path) and overwrite:
                await copytree_replacing_target_safely(file_service, source_path, target_path)
            else:
                await file_service.copytree(source_path, target_path)
            file_count = await _count_copied_files(file_service, target_path)
            await emit_directory_event_safe(
                context,
                action="created",
                path=target_path,
                data={"copied_from": str(source_path), "files_copied": file_count, "batch": True},
                warning_label="[OrganicSync] Failed to emit copy dir event",
            )
            return {
                "source": str(source_path),
                "destination": str(target_path),
                "type": "directory",
                "files_copied": file_count,
                "message": f"Directory copied successfully: {source_path.name} -> {target_path.name} ({file_count} files)",
            }

        return {
            "error": f"Unknown path type: {source_path}",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "source", "path": str(source_path)},
        }
    except Exception as error:
        logger.error("Error copying file: %s", error)
        return {"error": str(error), "error_code": FS_INTERNAL_ERROR}


__all__ = [
    "copy_file",
]
