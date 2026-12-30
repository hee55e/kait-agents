from __future__ import annotations

import json

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.database import get_db
from kait_os_main.routers.viewport.session import get_current_user_id
from kait_os_main.tools.handlers.viewport.app.catalog import (
    delete_persisted_app,
    get_persisted_app,
    get_persisted_app_version,
    list_persisted_apps,
    list_persisted_app_versions,
    migrate_legacy_namespaces,
)
from kait_os_main.tools.handlers.viewport.app.capture import resolve_capture_descriptor_snapshot
from kait_os_main.tools.handlers.viewport.app.namespace import format_user_app_namespace
from kait_os_main.tools.handlers.viewport.app.registry import _normalize_identifier

router = APIRouter(prefix="/viewport/apps")


async def _promote_owned_legacy_namespaces(db: AsyncSession, user_id: UUID) -> str:
    target_namespace = format_user_app_namespace(user_id)
    rows = await db.execute(select(ChatSession.session_id).where(ChatSession.user_id == user_id))
    source_namespaces = [str(value) for value in rows.scalars().all() if str(value) != target_namespace]
    if source_namespaces:
        migrate_legacy_namespaces(target_namespace, source_namespaces)
    return target_namespace


@router.get("")
async def list_viewport_apps(
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
    user_id: UUID = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    namespace = await _promote_owned_legacy_namespaces(db, user_id)
    apps = list_persisted_apps(namespace)
    return {
        "apps": apps[offset : offset + limit],
        "count": len(apps[offset : offset + limit]),
        "total_count": len(apps),
    }


@router.get("/capture-snapshot")
async def get_viewport_app_capture_snapshot(
    token: Annotated[str, Query(min_length=1)],
) -> Response:
    try:
        snapshot = resolve_capture_descriptor_snapshot(token)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail={"error_code": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error_code": "invalid_capture_descriptor", "message": str(exc)}) from exc
    return Response(
        content=json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")),
        media_type="application/json",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/{app_id}")
async def get_viewport_app(
    app_id: str,
    user_id: UUID = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    namespace = await _promote_owned_legacy_namespaces(db, user_id)
    normalized = _normalize_identifier(app_id)
    app = get_persisted_app(namespace, normalized)
    if app is None:
        raise HTTPException(status_code=404, detail={"error_code": "app_not_found", "app_id": normalized})
    return app


@router.get("/{app_id}/versions")
async def list_viewport_app_versions(
    app_id: str,
    user_id: UUID = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    namespace = await _promote_owned_legacy_namespaces(db, user_id)
    normalized = _normalize_identifier(app_id)
    versions = list_persisted_app_versions(namespace, normalized)
    if versions is None:
        raise HTTPException(status_code=404, detail={"error_code": "app_not_found", "app_id": normalized})
    return versions


@router.get("/{app_id}/versions/{version}")
async def get_viewport_app_version(
    app_id: str,
    version: Annotated[int, Path(ge=1)],
    user_id: UUID = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    namespace = await _promote_owned_legacy_namespaces(db, user_id)
    normalized = _normalize_identifier(app_id)
    if get_persisted_app(namespace, normalized) is None:
        raise HTTPException(status_code=404, detail={"error_code": "app_not_found", "app_id": normalized})
    snapshot = get_persisted_app_version(namespace, normalized, version)
    if snapshot is None:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "version_not_found", "app_id": normalized, "version": version},
        )
    return snapshot


@router.delete("/{app_id}")
async def delete_viewport_app(
    app_id: str,
    user_id: UUID = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    namespace = await _promote_owned_legacy_namespaces(db, user_id)
    normalized = _normalize_identifier(app_id)
    if not await delete_persisted_app(namespace, normalized):
        raise HTTPException(status_code=404, detail={"error_code": "app_not_found", "app_id": normalized})
    return {"success": True, "status": "deleted", "app_id": normalized}
