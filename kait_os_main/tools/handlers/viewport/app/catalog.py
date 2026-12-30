from __future__ import annotations

import asyncio
from typing import Any

from .registry import (
    _delete_artifact_internal,
    _get_artifact,
    _get_artifact_version,
    _get_version_count,
    _list_artifacts_internal,
    _list_versions,
    _merge_artifact_namespaces,
)


def _summary(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "app_id": data.get("identifier"),
        "title": data.get("title") or "Untitled App",
        "type": data.get("artifact_type") or "html",
        "version": int(data.get("version") or 1),
        "persisted_at": data.get("updated_at"),
        "created_at": data.get("created_at"),
        "viewport_id": data.get("viewport_id"),
    }


def list_persisted_apps(namespace: str) -> list[dict[str, Any]]:
    apps = _list_artifacts_internal(namespace)
    apps.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return [_summary(app) for app in apps]


def get_persisted_app(namespace: str, app_id: str) -> dict[str, Any] | None:
    data = _get_artifact(namespace, app_id)
    if not isinstance(data, dict):
        return None
    return {
        **_summary(data),
        "code": data.get("content") or "",
        "styles": data.get("styles") or "",
        "language": data.get("language") or "javascript",
    }


def list_persisted_app_versions(namespace: str, app_id: str) -> dict[str, Any] | None:
    current = _get_artifact(namespace, app_id)
    if not isinstance(current, dict):
        return None
    versions = sorted(_list_versions(namespace, app_id), key=lambda item: int(item.get("version") or 0))
    return {
        "app_id": app_id,
        "current_version": _get_version_count(namespace, app_id),
        "versions": versions,
    }


def get_persisted_app_version(namespace: str, app_id: str, version: int) -> dict[str, Any] | None:
    current = _get_artifact(namespace, app_id)
    if not isinstance(current, dict):
        return None
    current_version = _get_version_count(namespace, app_id)
    snapshot = _get_artifact_version(namespace, app_id, version)
    if not isinstance(snapshot, dict):
        return None
    return {
        "app_id": snapshot.get("identifier") or app_id,
        "title": snapshot.get("title") or "Untitled App",
        "type": snapshot.get("artifact_type") or "html",
        "version": version,
        "current_version": current_version,
        "persisted_at": snapshot.get("_persisted_at") or snapshot.get("updated_at"),
        "created_at": snapshot.get("created_at"),
        "viewport_id": snapshot.get("viewport_id"),
        "code": snapshot.get("content") or "",
        "styles": snapshot.get("styles") or "",
        "language": snapshot.get("language") or "javascript",
    }


async def delete_persisted_app(namespace: str, app_id: str) -> bool:
    return await asyncio.to_thread(_delete_artifact_internal, namespace, app_id)


def migrate_legacy_namespaces(target_namespace: str, source_namespaces: list[str]) -> dict[str, int]:
    return _merge_artifact_namespaces(target_namespace, source_namespaces)
