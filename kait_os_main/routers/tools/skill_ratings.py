"""Skill rating REST surface: accumulated like/dislike verdicts per account.

Thin transport adapter. Domain truth lives in ``kait_os_main/core/skills/ratings.py``.
This module authenticates the account, maps domain error codes to HTTP status,
and owns the transaction boundary (commit/rollback).

A rating is evaluation evidence only. These routes never bind, activate,
grant, trash or invoke a Skill.

Prefix ``/user/skills/ratings`` keeps these paths clear of the existing
single-segment ``/user/skills/{skill_id}`` route: every route below adds a
second segment so the ``{skill_id}`` UUID route can never swallow it.
"""
from __future__ import annotations

import importlib
from types import ModuleType
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.services.system.authn import get_current_active_user
from kait_os_main.utils.logger import get_logger

logger = get_logger("routers.skill_ratings")

router = APIRouter(prefix="/user/skills/ratings", redirect_slashes=False)

MAX_RATING_LIMIT = 100

_ERROR_STATUS: dict[str, int] = {
    "invalid_user_id": 422,
    "invalid_name": 422,
    "invalid_verdict": 422,
    "invalid_rater_kind": 422,
    "invalid_rater_id": 422,
    "invalid_revision": 422,
    "invalid_limit": 422,
    "rating_record_conflict": 409,
}


class SkillRatingRequest(BaseModel):
    """Owner verdict on one Skill name.

    ``note`` is the owner's own text. It is stored as untrusted data by the
    domain module and is never fetched from the network or rendered as HTML.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    verdict: Literal["like", "dislike"]
    revision: str | None = None
    note: str | None = None


def _ratings() -> ModuleType:
    try:
        return importlib.import_module("kait_os_main.core.skills.ratings")
    except ImportError as exc:
        logger.error("Skill ratings module unavailable", exc_info=True)
        raise HTTPException(status_code=503, detail="skill_ratings_unavailable") from exc


def _http_error(exc: ValueError) -> HTTPException:
    code = getattr(exc, "code", None) or str(exc).strip() or "skill_rating_error"
    return HTTPException(status_code=_ERROR_STATUS.get(code, 400), detail=code)


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


@router.get("/list")
async def list_skill_ratings(
    response: Response,
    name: str | None = Query(None),
    limit: int = Query(20, ge=1, le=MAX_RATING_LIMIT),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """List rating rows for this account, newest first. Read-only."""
    _no_store(response)
    try:
        items = await _ratings().list_ratings(db, current_user.user_id, name=name, limit=limit)
    except ValueError as exc:
        raise _http_error(exc) from exc
    return {"items": items, "limit": limit, "name": name}


@router.get("/summary")
async def skill_rating_summary(
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Accumulated like/dislike counts per Skill name for this account. Read-only."""
    _no_store(response)
    try:
        summary = await _ratings().rating_summary(db, current_user.user_id)
    except ValueError as exc:
        raise _http_error(exc) from exc
    return {"items": list(summary.values())}


async def _mirror_rating_comment(
    db: AsyncSession,
    user_id,
    *,
    name: str,
    verdict: str | None,
    note: str | None,
    clear: bool = False,
) -> None:
    """Best-effort board projection of the owner's rating note.

    The rating row is the authority; the board post is derived. A failure here
    rolls back only its own savepoint and never fails the rating write.
    """
    begin_nested = getattr(db, "begin_nested", None)
    if not callable(begin_nested):
        return
    try:
        module = importlib.import_module("kait_os_main.core.skills.comments")
        async with begin_nested():
            if clear:
                await module.remove_rating_comment(
                    db, user_id, name=name, rater_kind="owner_user", rater_id=None,
                )
            else:
                await module.sync_rating_comment(
                    db, user_id, name=name, verdict=verdict, note=note,
                    rater_kind="owner_user", rater_id=None,
                )
    except Exception:  # noqa: BLE001 - derived projection, never blocks the vote
        logger.warning("Skill rating board mirror skipped", exc_info=True)


@router.put("/vote")
async def set_skill_rating(
    payload: SkillRatingRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Record or replace the account owner's verdict on one Skill name."""
    _no_store(response)
    try:
        result = await _ratings().set_rating(
            db,
            current_user.user_id,
            name=payload.name,
            verdict=payload.verdict,
            rater_kind="owner_user",
            rater_id=None,
            revision=payload.revision,
            note=payload.note,
        )
        await _mirror_rating_comment(
            db, current_user.user_id, name=payload.name, verdict=payload.verdict, note=payload.note,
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
        logger.error("Failed to set Skill rating", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to set Skill rating") from exc


@router.delete("/vote")
async def clear_skill_rating(
    response: Response,
    name: str = Query(..., min_length=1),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Remove the account owner's verdict on one Skill name."""
    _no_store(response)
    try:
        result = await _ratings().clear_rating(
            db,
            current_user.user_id,
            name=name,
            rater_kind="owner_user",
            rater_id=None,
        )
        await _mirror_rating_comment(
            db, current_user.user_id, name=name, verdict=None, note=None, clear=True,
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
        logger.error("Failed to clear Skill rating", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to clear Skill rating") from exc
