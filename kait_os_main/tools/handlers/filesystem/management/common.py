"""Filesystem management 공통 유틸."""

from __future__ import annotations

import difflib
import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

from kait_os_main.core.common.state_emitter import StateEmitter, get_global_channel
from kait_os_main.core.filesystem import FileService
from ..core.errors import FS_NOT_FOUND, FS_VALIDATION_FAILED

logger = logging.getLogger(__name__)


_MISSING_PATH_SUGGESTION_LIMIT = 3
_MISSING_PATH_CHILD_PREVIEW_LIMIT = 5


async def get_path_not_found_suggestion_payload(
    file_service: FileService,
    path: Path,
    *,
    capability: str = "read",
    require_file: bool = False,
    require_dir: bool = False,
) -> dict[str, Any]:
    """Suggest only candidates that work through the caller's filesystem scope."""
    try:
        target = await file_service.resolve_path(str(path), capability=capability)
        parent = await file_service.resolve_path_checked(
            str(target.parent), capability=capability, require_exists=True, require_dir=True,
        )
        siblings = [entry.name for entry in await file_service.glob(parent, "*")]
    except Exception as error:
        logger.debug("Failed to resolve missing-path suggestions: %s", error)
        return {}

    if not siblings:
        return {"hint": f"Parent directory is empty: {parent}"}

    suggestions: list[dict[str, Any]] = []
    for name in difflib.get_close_matches(target.name, siblings, n=_MISSING_PATH_SUGGESTION_LIMIT, cutoff=0.5):
        try:
            candidate = await file_service.resolve_path_checked(
                str(parent / name),
                capability=capability,
                require_exists=True,
                require_file=require_file,
                require_dir=require_dir,
            )
            if candidate == target:
                continue
            is_dir = await file_service.is_dir(candidate)
            suggestion: dict[str, Any] = {
                "path": str(candidate), "type": "directory" if is_dir else "file",
            }
            if is_dir:
                children = await file_service.glob(candidate, "*")
                if children:
                    suggestion["contains"] = [entry.name for entry in children[:_MISSING_PATH_CHILD_PREVIEW_LIMIT]]
            suggestions.append(suggestion)
        except (OSError, ValueError):
            continue

    if suggestions:
        first = suggestions[0]
        hint = f"Did you mean: {first['path']} ({first['type']})?"
        if first.get("contains"):
            hint += f" Contains: {', '.join(first['contains'])}"
        return {"hint": hint, "suggestions": suggestions}

    return {"hint": f"No matching path in {parent}."}


async def get_path_not_found_hint(file_service: FileService, path: Path) -> str:
    """Generate a helpful hint when a path is not found, suggesting siblings."""

    payload = await get_path_not_found_suggestion_payload(file_service, path)
    hint = payload.get("hint") if isinstance(payload, dict) else None
    return str(hint or "")


def get_emitter_from_context(context: dict[str, Any] | None) -> StateEmitter | None:
    """컨텍스트에서 StateEmitter 추출/생성."""
    if not context:
        return None

    user_id = context.get("user_id")
    if not user_id:
        return None

    sse_callback = context.get("sse_callback")
    if sse_callback:
        return StateEmitter(user_id=str(user_id), sse_callback=sse_callback)

    channel = get_global_channel()
    if channel:
        return StateEmitter(user_id=str(user_id), global_channel=channel)
    return None


def source_destination_required_error() -> dict[str, Any]:
    return {
        "error": "Source and destination are required",
        "error_code": FS_VALIDATION_FAILED,
        "detail": {"required": ["source", "destination"]},
    }


async def source_not_found_error(file_service: FileService, source_path: Path) -> dict[str, Any]:
    hint = await get_path_not_found_hint(file_service, source_path)
    return {
        "error": f"Source does not exist: {source_path}{hint}",
        "error_code": FS_NOT_FOUND,
        "detail": {"field": "source", "path": str(source_path)},
    }


def destination_exists_error(
    destination_path: Path,
    *,
    hint_text: str,
) -> dict[str, Any]:
    return {
        "error": f"Destination already exists: {destination_path}",
        "error_code": FS_VALIDATION_FAILED,
        "detail": {"field": "destination", "path": str(destination_path), "overwrite": False},
        "hint": hint_text,
    }


def resolve_path_relation(source_path: Path, destination_path: Path) -> str:
    source = source_path.resolve(strict=False)
    destination = destination_path.resolve(strict=False)
    if source == destination:
        return "same"
    if source in destination.parents:
        return "destination_within_source"
    if destination in source.parents:
        return "destination_ancestor_of_source"
    return "disjoint"


def source_destination_overlap_error(
    source_path: Path,
    destination_path: Path,
    *,
    relation: str,
    operation: str,
) -> dict[str, Any]:
    return {
        "error": (
            f"Cannot {operation} because source and destination overlap: "
            f"{source_path} -> {destination_path}"
        ),
        "error_code": FS_VALIDATION_FAILED,
        "detail": {
            "field": "destination",
            "source": str(source_path),
            "destination": str(destination_path),
            "reason": "source_destination_overlap",
            "relation": relation,
        },
        "hint": "Choose a destination outside the source tree.",
    }


async def _remove_path_if_present(file_service: FileService, path: Path) -> None:
    if not await file_service.exists(path):
        return
    if await file_service.is_file(path):
        await file_service.unlink(path)
        return
    if await file_service.is_dir(path):
        await file_service.rmtree(path)


async def _unique_sibling_backup_path(
    file_service: FileService,
    target_path: Path,
    *,
    operation: str,
) -> Path:
    for _ in range(8):
        candidate = target_path.parent / f".{target_path.name}.kait-{operation}-backup-{uuid4().hex}"
        if not await file_service.exists(candidate):
            return candidate
    raise RuntimeError(f"Unable to reserve a rollback path for {target_path}")


def _raise_with_rollback_errors(error: Exception, rollback_errors: list[str]) -> None:
    if rollback_errors:
        raise RuntimeError(f"{error}; rollback failed: {'; '.join(rollback_errors)}") from error
    raise error


async def copytree_replacing_target_safely(
    file_service: FileService,
    source_path: Path,
    target_path: Path,
) -> None:
    """Replace a directory target without losing the prior tree on copy failure."""

    backup_path = await _unique_sibling_backup_path(file_service, target_path, operation="copy")
    try:
        await file_service.move(target_path, backup_path)
    except Exception as error:
        rollback_errors: list[str] = []
        try:
            if await file_service.exists(backup_path) and not await file_service.exists(target_path):
                await file_service.move(backup_path, target_path)
        except Exception as rollback_error:
            rollback_errors.append(f"restore destination: {rollback_error}")
        _raise_with_rollback_errors(error, rollback_errors)

    try:
        await file_service.copytree(source_path, target_path)
        await _remove_path_if_present(file_service, backup_path)
    except Exception as error:
        rollback_errors = []
        try:
            await _remove_path_if_present(file_service, target_path)
        except Exception as rollback_error:
            rollback_errors.append(f"remove partial destination: {rollback_error}")
        try:
            if await file_service.exists(backup_path):
                await file_service.move(backup_path, target_path)
        except Exception as rollback_error:
            rollback_errors.append(f"restore destination: {rollback_error}")
        _raise_with_rollback_errors(error, rollback_errors)


async def move_replacing_target_safely(
    file_service: FileService,
    source_path: Path,
    target_path: Path,
) -> None:
    """Replace a move target while preserving both prior paths on failure."""

    backup_path = await _unique_sibling_backup_path(file_service, target_path, operation="move")
    try:
        await file_service.move(target_path, backup_path)
    except Exception as error:
        rollback_errors: list[str] = []
        try:
            if await file_service.exists(backup_path) and not await file_service.exists(target_path):
                await file_service.move(backup_path, target_path)
        except Exception as rollback_error:
            rollback_errors.append(f"restore destination: {rollback_error}")
        _raise_with_rollback_errors(error, rollback_errors)

    try:
        await file_service.move(source_path, target_path)
        await _remove_path_if_present(file_service, backup_path)
    except Exception as error:
        rollback_errors = []
        try:
            source_exists = await file_service.exists(source_path)
            target_exists = await file_service.exists(target_path)
            if target_exists and source_exists:
                await _remove_path_if_present(file_service, target_path)
            elif target_exists:
                await file_service.mkdir(source_path.parent, parents=True, exist_ok=True)
                await file_service.move(target_path, source_path)
        except Exception as rollback_error:
            rollback_errors.append(f"restore source: {rollback_error}")
        try:
            if await file_service.exists(backup_path):
                await file_service.move(backup_path, target_path)
        except Exception as rollback_error:
            rollback_errors.append(f"restore destination: {rollback_error}")
        _raise_with_rollback_errors(error, rollback_errors)


async def emit_file_event_safe(
    context: dict[str, Any] | None,
    *,
    action: str,
    path: Path,
    data: dict[str, Any],
    warning_label: str,
) -> None:
    emitter = get_emitter_from_context(context)
    if not emitter:
        return
    try:
        await emitter.emit_file_event(action=action, path=str(path), data=data)
    except Exception as e:
        logger.warning("%s: %s", warning_label, e)


async def emit_directory_event_safe(
    context: dict[str, Any] | None,
    *,
    action: str,
    path: Path,
    data: dict[str, Any],
    warning_label: str,
) -> None:
    emitter = get_emitter_from_context(context)
    if not emitter:
        return
    try:
        await emitter.emit_directory_event(action=action, path=str(path), data=data)
    except Exception as e:
        logger.warning("%s: %s", warning_label, e)


__all__ = [
    "destination_exists_error",
    "emit_directory_event_safe",
    "emit_file_event_safe",
    "get_emitter_from_context",
    "get_path_not_found_hint",
    "get_path_not_found_suggestion_payload",
    "copytree_replacing_target_safely",
    "move_replacing_target_safely",
    "source_destination_required_error",
    "resolve_path_relation",
    "source_destination_overlap_error",
    "source_not_found_error",
]
