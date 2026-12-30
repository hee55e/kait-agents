"""Filesystem management: move handler."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from kait_os_main.core.filesystem import FileService
from kait_os_main.core.runtime.mounts import RuntimeMountNotFound

from ..contracts import filesystem_public_handler
from ..core.errors import FS_INTERNAL_ERROR, FS_PERMISSION_DENIED, FS_VALIDATION_FAILED
from .common import (
    move_replacing_target_safely,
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


async def _resolve_move_target(file_service: FileService, source_path: Path, dest_path: Path) -> Path:
    target_path = dest_path
    if await file_service.exists(dest_path) and await file_service.is_dir(dest_path):
        target_path = dest_path / source_path.name
    return target_path


async def _emit_move_events(
    context: dict[str, Any] | None,
    *,
    source_path: Path,
    target_path: Path,
    source_is_dir: bool,
) -> None:
    if source_is_dir:
        await emit_directory_event_safe(
            context,
            action="deleted",
            path=source_path,
            data={"moved_to": str(target_path)},
            warning_label="[OrganicSync] Failed to emit move events",
        )
        await emit_directory_event_safe(
            context,
            action="created",
            path=target_path,
            data={"moved_from": str(source_path)},
            warning_label="[OrganicSync] Failed to emit move events",
        )
        return

    await emit_file_event_safe(
        context,
        action="deleted",
        path=source_path,
        data={"moved_to": str(target_path)},
        warning_label="[OrganicSync] Failed to emit move events",
    )
    await emit_file_event_safe(
        context,
        action="created",
        path=target_path,
        data={"moved_from": str(source_path)},
        warning_label="[OrganicSync] Failed to emit move events",
    )


@filesystem_public_handler(default_view="compact")
async def move_file(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """파일/디렉토리 이동."""
    file_service = FileService.from_context(context)
    source = params.get("source")
    destination = params.get("destination")
    overwrite = coerce_bool(params.get("overwrite", False), False)

    if not source or not destination:
        return source_destination_required_error()

    try:
        source_path = await file_service.resolve_path(source, capability="write")
        dest_path = await file_service.resolve_path(destination, capability="write")
        if not await file_service.exists(source_path):
            return await source_not_found_error(file_service, source_path)

        source_is_dir = await file_service.is_dir(source_path)
        source_type = "directory" if source_is_dir else "file"
        direct_relation = resolve_path_relation(source_path, dest_path)
        if direct_relation == "same":
            target_path = source_path
        else:
            target_path = await _resolve_move_target(file_service, source_path, dest_path)

        if resolve_path_relation(source_path, target_path) == "same":
            return {
                "source": str(source_path),
                "destination": str(target_path),
                "type": source_type,
                "message": f"No-op: source and destination are identical ({source_path})",
            }

        target_relation = resolve_path_relation(source_path, target_path)
        if source_is_dir and target_relation == "destination_within_source":
            return source_destination_overlap_error(
                source_path,
                target_path,
                relation=target_relation,
                operation="move",
            )

        target_exists = await file_service.exists(target_path)
        if target_exists and not overwrite:
            return destination_exists_error(
                target_path,
                hint_text="Set overwrite=true to replace existing file/directory",
            )

        await file_service.mkdir(target_path.parent, parents=True, exist_ok=True)
        if target_exists:
            await move_replacing_target_safely(file_service, source_path, target_path)
        else:
            await file_service.move(source_path, target_path)
        await _emit_move_events(
            context,
            source_path=source_path,
            target_path=target_path,
            source_is_dir=source_is_dir,
        )
        return {
            "source": str(source_path),
            "destination": str(target_path),
            "type": source_type,
            "message": f"Moved successfully: {source_path} -> {target_path}",
        }
    except RuntimeMountNotFound as e:
        return {"error": str(e), "error_code": FS_VALIDATION_FAILED}
    except PermissionError as e:
        return {"error": f"Permission denied: {str(e)}", "error_code": FS_PERMISSION_DENIED}
    except Exception as e:
        logger.error("Error moving file: %s", e)
        return {"error": str(e), "error_code": FS_INTERNAL_ERROR}


__all__ = [
    "move_file",
]
