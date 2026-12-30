from __future__ import annotations

import asyncio
from typing import Any

from kait_os_main.services.system.storage_factory import get_storage_router

from .namespace import get_app_storage_namespace
from .registry import _get_artifact, _get_artifact_version, _get_version_count
from .tools import _resolve_lookup_identifier, _validate_app_id, _validate_version

_TYPE_EXTENSION = {
    "html": "html",
    "react": "tsx",
    "svg": "svg",
    "mermaid": "mmd",
}
_LANGUAGE_EXTENSION = {
    "bash": "sh",
    "css": "css",
    "html": "html",
    "javascript": "js",
    "js": "js",
    "json": "json",
    "jsx": "jsx",
    "markdown": "md",
    "md": "md",
    "mermaid": "mmd",
    "py": "py",
    "python": "py",
    "shell": "sh",
    "sql": "sql",
    "svg": "svg",
    "text": "txt",
    "ts": "ts",
    "tsx": "tsx",
    "typescript": "ts",
    "xml": "xml",
    "yaml": "yml",
    "yml": "yml",
}


def _error(*, code: str, message: str, app_id: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "success": False,
        "status": "error",
        "error": {"code": code, "message": message},
    }
    if app_id is not None:
        payload["app_id"] = app_id
    return payload


def _normalize_validation_error(payload: dict[str, Any], *, app_id: str | None = None) -> dict[str, Any]:
    return _error(
        code=str(payload.get("error_code") or "INVALID_EXPORT_REQUEST"),
        message=str(payload.get("error_message") or payload.get("message") or "Invalid UI App export request."),
        app_id=app_id or (str(payload.get("app_id")) if payload.get("app_id") else None),
    )


def _source_extension(artifact_type: str, language: str) -> str:
    if artifact_type == "code":
        return _LANGUAGE_EXTENSION.get(language.strip().lower(), "txt")
    return _TYPE_EXTENSION.get(artifact_type, "txt")


def _source_mime_type(artifact_type: str) -> str:
    if artifact_type == "html":
        return "text/html; charset=utf-8"
    if artifact_type == "svg":
        return "image/svg+xml; charset=utf-8"
    return "text/plain; charset=utf-8"


def _files_storage(context: dict[str, Any]):
    provider = context.get("files_storage_provider")
    if callable(provider):
        return provider()
    return get_storage_router(context=context).get_storage("files")


def _read_export_snapshot(
    namespace: str,
    app_id: str,
    version: int | None,
) -> tuple[str, dict[str, Any] | None, int, int, dict[str, Any] | None]:
    """Resolve one export snapshot in a worker thread."""
    identifier, _ = _resolve_lookup_identifier(namespace, app_id)
    current = _get_artifact(namespace, identifier)
    if not isinstance(current, dict):
        return identifier, None, 0, 0, None
    current_version = _get_version_count(namespace, identifier)
    resolved_version = current_version if version is None else version
    snapshot = current if resolved_version == current_version else _get_artifact_version(
        namespace,
        identifier,
        resolved_version,
    )
    return identifier, current, current_version, resolved_version, snapshot


async def export_app(
    app_id: str,
    version: Any = None,
    *,
    _context: dict[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    del kwargs
    validated_app_id, app_id_error = _validate_app_id(app_id)
    if app_id_error or validated_app_id is None:
        return _normalize_validation_error(app_id_error or {}, app_id=str(app_id or "") or None)

    context = dict(_context or {})
    namespace = get_app_storage_namespace(context)
    requested_version: int | None = None
    if version is not None:
        requested_version, version_error = _validate_version(version)
        if version_error or requested_version is None:
            return _normalize_validation_error(version_error or {}, app_id=validated_app_id)

    identifier, current, current_version, resolved_version, snapshot = await asyncio.to_thread(
        _read_export_snapshot,
        namespace,
        validated_app_id,
        requested_version,
    )
    if not isinstance(current, dict):
        return _error(code="APP_NOT_FOUND", message=f"App '{identifier}' not found.", app_id=identifier)
    if not isinstance(snapshot, dict):
        return _error(
            code="VERSION_NOT_FOUND",
            message=f"Version {resolved_version} not found. App has versions 1-{current_version}.",
            app_id=identifier,
        )

    artifact_type = str(snapshot.get("artifact_type") or "html").strip().lower()
    language = str(snapshot.get("language") or "javascript")
    extension = _source_extension(artifact_type, language)
    filename = f"{identifier}-v{resolved_version}.{extension}"
    file_key = f"ui-app/exports/{identifier}/v{resolved_version}/{filename}"
    source_bytes = str(snapshot.get("content") or "").encode("utf-8")

    try:
        await _files_storage(context).write_bytes(file_key, source_bytes)
    except Exception:
        return _error(
            code="EXPORT_FAILED",
            message=f"Failed to export app '{identifier}' version {resolved_version}.",
            app_id=identifier,
        )

    return {
        "status": "exported",
        "app_id": identifier,
        "version": int(resolved_version),
        "current_version": int(current_version),
        "type": artifact_type,
        "file": {
            "name": filename,
            "url": f"/files/{file_key}",
            "mime_type": _source_mime_type(artifact_type),
            "size_bytes": len(source_bytes),
        },
        "persisted_at": snapshot.get("_persisted_at") or snapshot.get("updated_at"),
    }


__all__ = ["export_app"]
