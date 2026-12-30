"""Finite owner and anonymous Portfolio routes; private notes never reach public serializers."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.portfolio import (
    ArchiveRequest,
    AssetUpload,
    CommitRequest,
    CreateWork,
    Reorder,
    RevisionRequest,
    Settings,
    UpdateWork,
)
from kait_os_main.services.portfolio.service import PortfolioError, PortfolioService
from kait_os_main.services.system.authn import get_current_active_user


class BoundedPortfolioRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def bounded(request: Request):
            if request.method in {"POST", "PATCH", "PUT"}:
                maximum = 12 * 1024 * 1024 if request.url.path.endswith("/assets") else 2 * 1024 * 1024
                pieces = []
                size = 0
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > maximum:
                        raise HTTPException(413, "Portfolio request exceeds bounded payload limit")
                    pieces.append(chunk)
                request._body = b"".join(pieces)
            response = await original(request)
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response

        return bounded


router = APIRouter(route_class=BoundedPortfolioRoute)
service = PortfolioService()
DB = Annotated[AsyncSession, Depends(get_db)]
Owner = Annotated[User, Depends(get_current_active_user)]
BASE = "/ai/instances/{ai_instance_id}/portfolio"
PUBLIC = "/public/ai/{ai_instance_id}/portfolio"


def http_error(e):
    status = (
        404
        if e.code == "NOT_FOUND"
        else 409
        if e.code in {"VERSION_CONFLICT", "IDEMPOTENCY_CONFLICT"}
        else 403
        if e.code == "OWNER_PUBLICATION_REQUIRED"
        else 422
    )
    return HTTPException(status_code=status, detail={"code": e.code, "message": str(e)})


async def invoke(db, user, ai, action, payload=None):
    from kait_os_main.services.portfolio.service import MUTATIONS

    mutation = action in MUTATIONS
    try:
        result = await service.execute(
            db, user_id=user.user_id, ai_instance_id=ai, action=action, payload=payload or {}, owner_publication=True
        )
        if mutation:
            await db.commit()
        return result
    except PortfolioError as e:
        if mutation:
            await db.rollback()
        raise http_error(e) from e
    except BaseException:
        if mutation:
            await db.rollback()
        raise


@router.get(BASE)
async def list_portfolio(
    ai_instance_id: UUID,
    db: DB,
    current_user: Owner,
    query: str | None = Query(None, max_length=160),
    include_archived: bool = False,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=100000),
):
    return await invoke(
        db,
        current_user,
        ai_instance_id,
        "list",
        dict(query=query, include_archived=include_archived, limit=limit, offset=offset),
    )


@router.patch(BASE)
async def settings(ai_instance_id: UUID, payload: Settings, db: DB, current_user: Owner):
    return await invoke(
        db, current_user, ai_instance_id, "settings", payload.model_dump(mode="json", exclude_unset=True)
    )


@router.post(BASE + "/works", status_code=201)
async def create_work(ai_instance_id: UUID, payload: CreateWork, db: DB, current_user: Owner):
    return await invoke(db, current_user, ai_instance_id, "create", payload.model_dump(mode="json"))


@router.get(BASE + "/preview")
async def preview(
    ai_instance_id: UUID,
    db: DB,
    current_user: Owner,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=100000),
):
    return await invoke(db, current_user, ai_instance_id, "preview", dict(limit=limit, offset=offset))


@router.post(BASE + "/reorder")
async def reorder(ai_instance_id: UUID, payload: Reorder, db: DB, current_user: Owner):
    return await invoke(db, current_user, ai_instance_id, "reorder", payload.model_dump(mode="json"))


@router.get(BASE + "/works/{work_id}")
async def get_work(ai_instance_id: UUID, work_id: UUID, db: DB, current_user: Owner):
    return await invoke(db, current_user, ai_instance_id, "get", {"work_id": str(work_id)})


@router.patch(BASE + "/works/{work_id}")
async def update_work(ai_instance_id: UUID, work_id: UUID, payload: UpdateWork, db: DB, current_user: Owner):
    return await invoke(
        db,
        current_user,
        ai_instance_id,
        "update",
        {"work_id": str(work_id), **payload.model_dump(mode="json", exclude_unset=True)},
    )


@router.post(BASE + "/works/{work_id}/archive")
async def archive(ai_instance_id: UUID, work_id: UUID, payload: ArchiveRequest, db: DB, current_user: Owner):
    return await invoke(
        db, current_user, ai_instance_id, "archive", {"work_id": str(work_id), **payload.model_dump(mode="json")}
    )


@router.post(BASE + "/works/{work_id}/publish")
async def publish(ai_instance_id: UUID, work_id: UUID, payload: RevisionRequest, db: DB, current_user: Owner):
    return await invoke(
        db, current_user, ai_instance_id, "publish", {"work_id": str(work_id), **payload.model_dump(mode="json")}
    )


@router.post(BASE + "/works/{work_id}/unpublish")
async def unpublish(ai_instance_id: UUID, work_id: UUID, payload: RevisionRequest, db: DB, current_user: Owner):
    return await invoke(
        db, current_user, ai_instance_id, "unpublish", {"work_id": str(work_id), **payload.model_dump(mode="json")}
    )


@router.get(BASE + "/works/{work_id}/revisions")
async def revisions(
    ai_instance_id: UUID,
    work_id: UUID,
    db: DB,
    current_user: Owner,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=100000),
):
    return await invoke(
        db, current_user, ai_instance_id, "revisions", dict(work_id=str(work_id), limit=limit, offset=offset)
    )


@router.post(BASE + "/assets", status_code=201)
async def upload_asset(ai_instance_id: UUID, payload: AssetUpload, db: DB, current_user: Owner):
    return await invoke(db, current_user, ai_instance_id, "asset_upload", payload.model_dump(mode="json"))


def asset_response(a):
    # Images have been decoded/re-encoded. Everything else is download-only.
    disposition = "inline" if a.mime_type.startswith("image/") else "attachment"
    from urllib.parse import quote

    return Response(
        a.body,
        media_type=a.mime_type,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(a.filename, safe='')}",
        },
    )


@router.get(BASE + "/assets/{asset_id}")
async def get_asset(ai_instance_id: UUID, asset_id: UUID, db: DB, current_user: Owner):
    return asset_response(await invoke(db, current_user, ai_instance_id, "asset_get", {"asset_id": str(asset_id)}))


@router.get(PUBLIC)
async def public_portfolio(
    ai_instance_id: UUID, db: DB, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0, le=100000)
):
    try:
        return await service.public(db, ai_instance_id, limit=limit, offset=offset)
    except PortfolioError as e:
        raise http_error(e) from e


@router.get(PUBLIC + "/works/{work_id}")
async def public_work(ai_instance_id: UUID, work_id: UUID, db: DB):
    try:
        return await service.public(db, ai_instance_id, work_id)
    except PortfolioError as e:
        raise http_error(e) from e


@router.get(PUBLIC + "/assets/{asset_id}")
async def public_asset(ai_instance_id: UUID, asset_id: UUID, db: DB):
    try:
        return asset_response(await service.public_asset(db, ai_instance_id, asset_id))
    except PortfolioError as e:
        raise http_error(e) from e


@router.post(BASE + "/commit")
async def commit_portfolio(ai_instance_id: UUID, payload: CommitRequest, db: DB, current_user: Owner):
    return await invoke(db, current_user, ai_instance_id, "commit", payload.model_dump(mode="json"))


@router.delete(BASE + "/assets/{asset_id}")
async def remove_orphan_asset(ai_instance_id: UUID, asset_id: UUID, db: DB, current_user: Owner):
    return await invoke(db, current_user, ai_instance_id, "asset_delete", {"asset_id": str(asset_id)})
