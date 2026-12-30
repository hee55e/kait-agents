"""Human-facing Feedback API; native tool and Studio share the domain authority."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.services.feedback.service import FeedbackError, FeedbackService
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter()
_service = FeedbackService()


async def _execute(db: AsyncSession, user: User, action: str, payload: dict[str, Any]):
    mutation = action in {"submit", "update", "comment"}
    try:
        result = await _service.execute(db, user_id=user.user_id, action=action, payload=payload)
        if mutation:
            await db.commit()
        return result
    except FeedbackError as exc:
        if mutation:
            await db.rollback()
        code = (
            404 if exc.code == "NOT_FOUND" else 409 if exc.code in {"VERSION_CONFLICT", "IDEMPOTENCY_CONFLICT"} else 422
        )
        raise HTTPException(status_code=code, detail={"code": exc.code, "message": str(exc)}) from exc
    except BaseException:
        if mutation:
            await db.rollback()
        raise


@router.get("")
async def list_feedback(
    *,
    query: str | None = Query(None, max_length=255),
    kind: str | None = None,
    area: str | None = Query(None, max_length=120),
    statuses: str | None = None,
    include_closed: bool = False,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=1000000),
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_active_user)],
):
    payload = {"include_closed": include_closed, "limit": limit, "offset": offset}
    for key, value in (("query", query), ("kind", kind), ("area", area)):
        if value is not None:
            payload[key] = value
    if statuses is not None:
        payload["statuses"] = [value.strip() for value in statuses.split(",")]
    return await _execute(db, current_user, "list", payload)


@router.post("", status_code=201)
async def submit_feedback(
    payload: Annotated[dict[str, Any], Body()],
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_active_user)],
):
    return await _execute(db, current_user, "submit", payload)


@router.get("/{feedback_id}")
async def get_feedback(
    feedback_id: UUID,
    *,
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0, le=1000000),
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_active_user)],
):
    return await _execute(db, current_user, "get", {"feedback_id": str(feedback_id), "limit": limit, "offset": offset})


@router.patch("/{feedback_id}")
async def update_feedback(
    feedback_id: UUID,
    payload: Annotated[dict[str, Any], Body()],
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_active_user)],
):
    if "feedback_id" in payload:
        raise HTTPException(
            status_code=422, detail={"code": "INVALID_ARGUMENT", "message": "feedback_id belongs in the URL"}
        )
    return await _execute(db, current_user, "update", {**payload, "feedback_id": str(feedback_id)})


@router.post("/{feedback_id}/comments")
async def comment_feedback(
    feedback_id: UUID,
    payload: Annotated[dict[str, Any], Body()],
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_active_user)],
):
    if "feedback_id" in payload:
        raise HTTPException(
            status_code=422, detail={"code": "INVALID_ARGUMENT", "message": "feedback_id belongs in the URL"}
        )
    return await _execute(db, current_user, "comment", {**payload, "feedback_id": str(feedback_id)})
