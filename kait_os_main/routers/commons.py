"""Studio: account-authenticated, non-public Commons routes. The AI adapter cannot edit a roster."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.routing import APIRoute
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.commons import Room
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.commons import READS, Command, Roster
from kait_os_main.services.commons import access, media, service
from kait_os_main.services.system.authn import get_current_active_user


class PrivateRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def private(request: Request):
            if request.method in ("POST", "PUT"):
                cap = 128 * 1024 + (media.MAX_BYTES if request.url.path.endswith("/publish") else 0)
                chunks = []
                size = 0
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > cap:
                        raise HTTPException(413, "media_size")
                    chunks.append(chunk)
                request._body = b"".join(chunks)
            try:
                response = await handler(request)
            except access.CommonsError as exc:
                raise HTTPException(exc.status, exc.code) from exc
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response

        return private


router = APIRouter(prefix="/commons", route_class=PrivateRoute)
DB = Annotated[AsyncSession, Depends(get_db)]
Owner = Annotated[User, Depends(get_current_active_user)]


async def _transaction(db, work):
    try:
        result = await work
        await db.commit()
        return result
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "version_conflict") from exc
    except BaseException:
        await db.rollback()
        raise


@router.get("/directory")
async def directory(db: DB, user: Owner):
    account = user.user_id
    rooms = (await db.scalars(select(Room).where(Room.user_id == account).order_by(Room.space))).all()
    return {
        "candidates": await access.directory(db, account),
        "rooms": [
            {
                "space": r.space,
                "title": r.title,
                "version": r.version,
                "members": [p["id"] for p in await access.people(db, r, all_members=True) if p["id"] != access.OWNER],
            }
            for r in rooms
        ],
    }


@router.put("/space")
async def configure(payload: Roster, db: DB, user: Owner):
    return await _transaction(db, access.configure(db, user.user_id, payload))


@router.post("/action")
async def action(payload: Command, db: DB, user: Owner):
    if payload.action == "perceive":
        raise HTTPException(422, "use_media_route")
    actor = await access.identity(db, user.user_id, None)
    work = service.execute(db, actor, payload)
    if payload.action in READS:
        return await work
    return await _transaction(db, work)


@router.post("/publish")
async def publish(
    command: Annotated[str, Form(max_length=32768)], file: Annotated[UploadFile, File()], db: DB, user: Owner
):
    try:
        cmd = Command.model_validate_json(command)
    except ValidationError as exc:
        raise HTTPException(422, "invalid_command") from exc
    actor = await access.identity(db, user.user_id, None)
    data = await file.read(media.MAX_BYTES + 1)
    if not 0 < len(data) <= media.MAX_BYTES:
        raise HTTPException(413, "media_size")
    return await _transaction(db, service.execute(db, actor, cmd, upload=data))


@router.get("/media/{post_id}")
async def attachment(post_id: UUID, db: DB, user: Owner):
    info, data = await media.retrieve(db, user.user_id, post_id)
    return Response(
        content=data,
        media_type=info["mime"],
        headers={"Content-Security-Policy": "default-src 'none'; sandbox", "Content-Disposition": "inline"},
    )
