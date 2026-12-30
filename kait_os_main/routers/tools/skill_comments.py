"""Skill community board REST surface: comments, replies and reactions.

Thin transport adapter. Domain truth lives in
``kait_os_main/core/skills/comments.py``. This module authenticates the
account, maps domain error codes to HTTP status, and owns the transaction
boundary (commit/rollback).

A comment is community evidence only. These routes never bind, activate,
grant, trash or invoke a Skill.

Prefix ``/user/skills/comments`` keeps these paths clear of the existing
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

logger = get_logger("routers.skill_comments")

router = APIRouter(prefix="/user/skills/comments", redirect_slashes=False)

MAX_COMMENT_LIMIT = 200

_ERROR_STATUS: dict[str, int] = {
    "invalid_user_id": 422,
    "invalid_name": 422,
    "invalid_body": 422,
    "invalid_author_kind": 422,
    "invalid_author_id": 422,
    "invalid_rater_kind": 422,
    "invalid_rater_id": 422,
    "invalid_comment_id": 422,
    "invalid_limit": 422,
    "invalid_verdict": 422,
    "invalid_reaction": 422,
    "parent_not_found": 404,
    "comment_not_found": 404,
    "not_author": 403,
    "rating_comment_cannot_reply": 422,
}


class SkillCommentRequest(BaseModel):
    """Owner comment/reply on one Skill name."""

    model_config = ConfigDict(extra="forbid")

    name: str
    body: str
    parent_id: str | None = None


class SkillCommentReactionRequest(BaseModel):
    """Owner reaction on one comment: like/dislike or a palette emoji."""

    model_config = ConfigDict(extra="forbid")

    comment_id: str
    reaction: str


def _comments() -> ModuleType:
    try:
        return importlib.import_module("kait_os_main.core.skills.comments")
    except ImportError as exc:
        logger.error("Skill comments module unavailable", exc_info=True)
        raise HTTPException(status_code=503, detail="skill_comments_unavailable") from exc


def _http_error(exc: ValueError) -> HTTPException:
    code = getattr(exc, "code", None) or str(exc).strip() or "skill_comment_error"
    return HTTPException(status_code=_ERROR_STATUS.get(code, 400), detail=code)


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


@router.get("/list")
async def list_skill_comments(
    response: Response,
    name: str | None = Query(None),
    limit: int = Query(200, ge=1, le=MAX_COMMENT_LIMIT),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """List comments for this account, oldest first. Read-only."""
    _no_store(response)
    try:
        items = await _comments().list_comments(
            db, current_user.user_id, name=name, limit=limit,
            viewer_kind="owner_user", viewer_id=None,
        )
    except ValueError as exc:
        raise _http_error(exc) from exc
    return {
        "items": items,
        "limit": limit,
        "name": name,
        "emoji_reactions": list(_comments().EMOJI_REACTIONS),
    }


@router.post("/comment")
async def create_skill_comment(
    payload: SkillCommentRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Record the account owner's comment or reply on one Skill name."""
    _no_store(response)
    try:
        result = await _comments().create_comment(
            db,
            current_user.user_id,
            name=payload.name,
            body=payload.body,
            author_kind="owner_user",
            author_id=None,
            parent_id=payload.parent_id,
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
        logger.error("Failed to create Skill comment", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create Skill comment") from exc


@router.delete("/comment")
async def delete_skill_comment(
    response: Response,
    comment_id: str = Query(..., min_length=1),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Remove one comment (and its replies) from this account's board."""
    _no_store(response)
    try:
        result = await _comments().delete_comment(
            db, current_user.user_id, comment_id=comment_id, author_kind="owner_user",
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
        logger.error("Failed to delete Skill comment", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete Skill comment") from exc


@router.put("/reaction")
async def set_skill_comment_reaction(
    payload: SkillCommentReactionRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Toggle the account owner's reaction on one comment."""
    _no_store(response)
    try:
        result = await _comments().set_reaction(
            db,
            current_user.user_id,
            comment_id=payload.comment_id,
            reaction=payload.reaction,
            rater_kind="owner_user",
            rater_id=None,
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
        logger.error("Failed to set Skill comment reaction", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to set Skill comment reaction") from exc
