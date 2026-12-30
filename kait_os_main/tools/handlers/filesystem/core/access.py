"""Filesystem handler path access checks (ACL SSOT)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from kait_os_main.core.filesystem import FileService

from ..management.common import get_path_not_found_suggestion_payload
from .errors import (
    FS_INTERNAL_ERROR,
    FS_NOT_DIR,
    FS_NOT_FILE,
    FS_NOT_FOUND,
    FS_PERMISSION_DENIED,
    FS_VALIDATION_FAILED,
    map_exception_to_error_code,
)


def build_path_error_payload(
    *,
    error_code: str,
    message: str,
    path: Path | None = None,
    hint: str | None = None,
    suggestions: list[dict[str, Any]] | None = None,
    next_action: str | None = None,
    remediation: str | None = None,
) -> dict[str, Any]:
    detail: dict[str, Any] = {"field": "path"}
    if path is not None:
        detail["path"] = str(path)
    payload: dict[str, Any] = {
        "error": message,
        "error_code": error_code,
        "detail": detail,
    }
    if path is not None:
        payload["path"] = str(path)
    if hint:
        payload["hint"] = hint
        detail["hint"] = hint
    if suggestions:
        detail["suggestions"] = suggestions
    if next_action:
        payload["next_action"] = next_action
    if remediation:
        payload["remediation"] = remediation
    return payload


def attach_mount_origin(payload: dict[str, Any], mount_metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Attach logical-mount origin metadata to filesystem tool responses.

    Filesystem public handlers often return the standardized envelope
    `{success, data, meta}`. In that case the origin belongs to `data`, not the
    envelope itself, so Studio/tool consumers see it beside the path/content
    payload. Raw payloads still receive the same fields at top level.
    """
    if not mount_metadata:
        return payload
    target = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if isinstance(target, dict):
        target["mount_origin"] = mount_metadata
        target.setdefault("logical_path", mount_metadata.get("logical_path"))
    return payload


async def resolve_accessible_path(
    file_service: FileService,
    raw_path: Any,
    *,
    default_path: str = ".",
    default_to_allowed: bool = True,
    require_exists: bool = False,
    require_file: bool = False,
    require_dir: bool = False,
    capability: str = "read",
    missing_error: str | None = None,
    not_file_error: str | None = None,
    not_dir_error: str | None = None,
) -> tuple[Path | None, dict[str, Any] | None]:
    """
    Resolve and validate path through one ACL code path.

    Returns:
    - (resolved_path, None) on success
    - (None, error_payload) on failure
    """
    path_text = str(raw_path or default_path).strip()
    if not path_text:
        return None, build_path_error_payload(
            error_code=FS_VALIDATION_FAILED,
            message="Path is required",
        )

    try:
        resolved = await file_service.resolve_path_checked(
            path_text,
            default_to_allowed=default_to_allowed,
            require_exists=require_exists,
            require_file=require_file,
            require_dir=require_dir,
            capability=capability,
        )
        return resolved, None
    except FileNotFoundError as error:
        missing_path = Path(path_text)
        resolved_path = Path(error.filename) if error.filename else None
        suggestion_payload = await get_path_not_found_suggestion_payload(
            file_service,
            resolved_path or missing_path,
            capability=capability,
            require_file=require_file,
            require_dir=require_dir,
        )
        hint = str(suggestion_payload.get("hint") or "") if isinstance(suggestion_payload, dict) else ""
        suggestions = suggestion_payload.get("suggestions") if isinstance(suggestion_payload, dict) else None
        payload = build_path_error_payload(
            error_code=FS_NOT_FOUND,
            message=missing_error or f"Path does not exist: {path_text}",
            path=missing_path,
            hint=hint or None,
            suggestions=suggestions if isinstance(suggestions, list) else None,
            next_action="path_fix",
            remediation="Use an existing path.",
        )
        if resolved_path is not None:
            payload["detail"]["resolved_path"] = str(resolved_path)
        return None, payload
    except IsADirectoryError:
        return None, build_path_error_payload(
            error_code=FS_NOT_FILE,
            message=not_file_error or f"Path is not a file: {path_text}",
            path=Path(path_text),
        )
    except NotADirectoryError:
        return None, build_path_error_payload(
            error_code=FS_NOT_DIR,
            message=not_dir_error or f"Path is not a directory: {path_text}",
            path=Path(path_text),
        )
    except PermissionError as error:
        return None, build_path_error_payload(
            error_code=FS_PERMISSION_DENIED,
            message=str(error),
        )
    except ValueError as error:
        return None, build_path_error_payload(
            error_code=FS_VALIDATION_FAILED,
            message=str(error),
        )
    except Exception as error:
        return None, build_path_error_payload(
            error_code=map_exception_to_error_code(error, default_code=FS_INTERNAL_ERROR),
            message=str(error) or "Filesystem path resolution failed.",
        )


__all__ = [
    "attach_mount_origin",
    "build_path_error_payload",
    "resolve_accessible_path",
]
