"""Skill icon REST surface: account-scoped presentation icons per Skill name.

Thin transport adapter. Domain truth lives in ``kait_os_main/core/skills/icons.py``.
This module authenticates the account, maps domain error codes to HTTP status,
and owns the transaction boundary (commit/rollback).

An icon is presentation metadata only. These routes never bind, activate,
grant, trash or invoke a Skill, and never touch the runtime Skill manifest.

Prefix ``/user/skills/icons`` keeps these paths clear of the existing
single-segment ``/user/skills/{skill_id}`` route: every route below adds a
second segment so the ``{skill_id}`` UUID route can never swallow it.
"""
from __future__ import annotations

import importlib
from types import ModuleType

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.services.system.authn import get_current_active_user
from kait_os_main.utils.logger import get_logger

logger = get_logger("routers.skill_icons")

router = APIRouter(prefix="/user/skills/icons", redirect_slashes=False)

_ERROR_STATUS: dict[str, int] = {
    "invalid_user_id": 422,
    "invalid_name": 422,
    "invalid_icon_url": 422,
    "icon_record_conflict": 409,
}


class SkillIconRequest(BaseModel):
    """Owner icon for one Skill name.

    ``icon_url`` is an http(s) URL, an uploaded ``/api/v1/assets/images/...``
    path, or a base64 ``data:image`` URL. It is stored and rendered as an image
    reference only, never as HTML.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    icon_url: str


def _icons() -> ModuleType:
    try:
        return importlib.import_module("kait_os_main.core.skills.icons")
    except ImportError as exc:
        logger.error("Skill icons module unavailable", exc_info=True)
        raise HTTPException(status_code=503, detail="skill_icons_unavailable") from exc


def _http_error(exc: ValueError) -> HTTPException:
    code = getattr(exc, "code", None) or str(exc).strip() or "skill_icon_error"
    message = getattr(exc, "message", None)
    # Domain codes stay stable for clients; the human message explains limits
    # (size, accepted schemes) instead of leaking a bare code.
    detail = message if message and message != f"skill_icon:{code}" else code
    return HTTPException(status_code=_ERROR_STATUS.get(code, 400), detail=detail)


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


@router.get("/list")
async def list_skill_icons(
    response: Response,
    name: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """List this account's Skill icons. Read-only."""
    _no_store(response)
    try:
        names = [name] if name is not None else None
        items = await _icons().list_icons(db, current_user.user_id, names=names)
    except ValueError as exc:
        raise _http_error(exc) from exc
    return {"items": items, "name": name}


@router.put("/icon")
async def set_skill_icon(
    payload: SkillIconRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Record or replace the account owner's icon for one Skill name."""
    _no_store(response)
    try:
        result = await _icons().set_icon(
            db,
            current_user.user_id,
            name=payload.name,
            icon_url=payload.icon_url,
        )
        await db.commit()
        return result
    except ValueError as exc:
        await db.rollback()
        raise _http_error(exc) from exc
    except HTTPException:
        await db.rollback()
        raise
    except Exception as exc:  # noqa: BLE001 - transport boundary
        await db.rollback()
        logger.error("Failed to set Skill icon", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to set Skill icon") from exc


@router.delete("/icon")
async def clear_skill_icon(
    response: Response,
    name: str = Query(..., min_length=1),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Remove the account owner's icon for one Skill name."""
    _no_store(response)
    try:
        result = await _icons().clear_icon(db, current_user.user_id, name=name)
        await db.commit()
        return result
    except ValueError as exc:
        await db.rollback()
        raise _http_error(exc) from exc
    except HTTPException:
        await db.rollback()
        raise
    except Exception as exc:  # noqa: BLE001 - transport boundary
        await db.rollback()
        logger.error("Failed to clear Skill icon", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to clear Skill icon") from exc
