"""Skill lifecycle REST surface: use-ledger review, trash listing, and restore.

Thin transport adapter. Domain truth lives in
``kait_os_main/core/skills/lifecycle.py`` (data-lifecycle owner). This module
authenticates the account, maps domain error codes to HTTP status, and owns the
transaction boundary (commit/rollback). It never reads Skill bodies itself and
never fetches an external URL.

Contract pinned to the delivered domain module:

* ``revision`` is a 64-char hex content digest, not a UUID. Trash and restore
  are keyed by ``(user_id, revision)``; there is no separate ``trash_id``.
* ``review_use(verdict="reject")`` immediately trashes the original revision
  and returns ``{"use": ..., "trash": ...}``. ``keep`` leaves it usable.
  Evidence and project files are preserved either way.
* Expiry is a restore gate, never a purge trigger.
* Domain failures raise ``SkillLifecycleError`` (a ``ValueError``) carrying a
  fixed ``.code``.

The domain module is imported lazily so this router registers before that
module ships and an import failure degrades to 503 on these routes only.

Registration is in ``kait_os_main/startup/router_specs.py`` ROUTER_SPECS::

    RouterSpec(
        "kait_os_main.routers.tools.skill_lifecycle",
        prefix=API_V1_PREFIX,
        tags=("Skill Lifecycle",),
    )

Prefix ``/user/skills/lifecycle`` keeps these multi-segment paths clear of the
existing single-segment ``/user/skills/{skill_id}`` route.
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

logger = get_logger("routers.skill_lifecycle")

router = APIRouter(prefix="/user/skills/lifecycle", redirect_slashes=False)

# Bounds mirror the domain module's own limits so a bad request fails at the
# edge with a clear 422 instead of surfacing as a domain code.
MAX_TRASH_LIMIT = 100
MAX_USE_LIMIT = 50

# Domain error code -> HTTP status. Codes are fixed by the domain module.
_ERROR_STATUS: dict[str, int] = {
    "revision_not_found": 404,
    "use_not_found": 404,
    # Restore window closed: a conflict with current state, not a bad request.
    "revision_expired": 409,
    "revision_name_conflict": 409,
    "trash_record_conflict": 409,
    "use_record_conflict": 409,
    # A different verdict was already recorded; re-review is not a retry.
    "use_already_reviewed": 409,
    "invalid_revision": 422,
    "invalid_revisions": 422,
    "invalid_name": 422,
    "invalid_use_id": 422,
    "invalid_verdict": 422,
    "invalid_user_id": 422,
    "invalid_updated_at": 422,
    "invalid_limit": 422,
    "invalid_offset": 422,
}


class UseReviewRequest(BaseModel):
    """Owner review evidence for one recorded invocation.

    Evidence is the reviewer's own text. It is stored as untrusted data by the
    domain module and is never fetched from the network or rendered as HTML.
    """

    model_config = ConfigDict(extra="forbid")

    verdict: Literal["keep", "reject"]
    before: str | None = None
    after: str | None = None
    reference: str | None = None
    note: str | None = None


def _lifecycle() -> ModuleType:
    """Resolve the domain module at call time, not at import time.

    ``importlib.import_module`` is used instead of ``from ... import lifecycle``
    so resolution goes through ``sys.modules`` and a missing module raises a
    clean ``ImportError`` rather than an attribute error on the package.
    """
    try:
        return importlib.import_module("kait_os_main.core.skills.lifecycle")
    except ImportError as exc:
        logger.error("Skill lifecycle module unavailable", exc_info=True)
        raise HTTPException(status_code=503, detail="skill_lifecycle_unavailable") from exc
    return lifecycle


def _http_error(exc: ValueError) -> HTTPException:
    """Map a domain failure to HTTP without parsing prose."""
    code = getattr(exc, "code", None) or str(exc).strip() or "skill_lifecycle_error"
    return HTTPException(status_code=_ERROR_STATUS.get(code, 400), detail=code)


def _no_store(response: Response) -> None:
    # Account-scoped lifecycle data must not be cached by shared proxies.
    response.headers["Cache-Control"] = "private, no-store"


@router.get("/trash")
async def list_skill_trash(
    response: Response,
    limit: int = Query(20, ge=1, le=MAX_TRASH_LIMIT),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """List retired revisions still inside their 30-day window. Read-only."""
    _no_store(response)
    try:
        items = await _lifecycle().list_trash(db, current_user.user_id, limit=limit, offset=offset)
    except ValueError as exc:
        raise _http_error(exc) from exc
    return {"items": items, "limit": limit, "offset": offset}


@router.get("/uses")
async def list_skill_uses(
    response: Response,
    name: str | None = Query(None),
    limit: int = Query(10, ge=1, le=MAX_USE_LIMIT),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """List recorded invocations, newest first. Read-only.

    Only uses already recorded by the execution path appear here; this surface
    cannot invent a use to evaluate.
    """
    _no_store(response)
    try:
        items = await _lifecycle().list_uses(db, current_user.user_id, name=name, limit=limit)
    except ValueError as exc:
        raise _http_error(exc) from exc
    return {"items": items, "limit": limit, "name": name}


@router.post("/uses/{use_id}/review")
async def review_skill_use(
    use_id: str,
    payload: UseReviewRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Record an owner verdict on one recorded use.

    ``reject`` immediately trashes that revision; the use row, its evidence,
    and the project files are preserved.
    """
    _no_store(response)
    try:
        result = await _lifecycle().review_use(
            db,
            current_user.user_id,
            use_id=use_id,
            verdict=payload.verdict,
            before=payload.before,
            after=payload.after,
            reference=payload.reference,
            note=payload.note,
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
        logger.error("Failed to review Skill use", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to review Skill use") from exc


@router.post("/trash/{revision}/restore")
async def restore_skill_revision(
    revision: str,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Restore one revision while it is still inside its window."""
    _no_store(response)
    try:
        result = await _lifecycle().restore(db, current_user.user_id, revision=revision)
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
        logger.error("Failed to restore Skill revision", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to restore Skill revision") from exc
