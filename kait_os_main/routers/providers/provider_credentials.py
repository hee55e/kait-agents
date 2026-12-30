"""Provider credential projection endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.services.system.authn import get_current_active_user
from kait_os_main.services.system.provider_credentials_projection import build_provider_credentials_projection

router = APIRouter(prefix="/providers")


@router.get("/credentials")
async def list_provider_credentials(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    return await build_provider_credentials_projection(db=db, user_id=current_user.user_id)
