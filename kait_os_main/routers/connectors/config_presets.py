"""Snapshot preset CRUD; load/preview is not an activation endpoint."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.connector_config_presets import (
    PresetCapture,
    PresetCollection,
    PresetCreate,
    PresetDefault,
    PresetPreview,
    PresetRecord,
    PresetUpdate,
    SnapshotResult,
)
from kait_os_main.services.connector_profiles import presets
from kait_os_main.services.connector_profiles.service import ConnectorProfileServiceError
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter(prefix="/connectors/config-presets")


@router.get("", response_model=PresetCollection)
async def list_presets(
    db: Annotated[AsyncSession, Depends(get_db)], user: Annotated[User, Depends(get_current_active_user)]
):
    return await presets.list_presets(db, user.user_id)


async def _mutate(db, user, **kwargs):
    try:
        result = await presets.mutate(db, user.user_id, **kwargs)
        await db.commit()
        return result
    except Exception:
        await db.rollback()
        raise


@router.post("", response_model=PresetCollection, status_code=201)
async def create(
    payload: PresetCreate,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_active_user)],
):
    return await _mutate(db, user, action="create", payload=payload.model_dump())


@router.put("/default", response_model=PresetCollection)
async def set_default(
    payload: PresetDefault,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_active_user)],
):
    return await _mutate(db, user, action="default", payload=payload.model_dump())


@router.post("/preview", response_model=SnapshotResult)
async def preview(
    payload: PresetPreview,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_active_user)],
):
    return await presets.preview(db, user.user_id, payload)


@router.post("/capture", response_model=SnapshotResult)
async def capture(
    payload: PresetCapture,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_active_user)],
):
    try:
        return await presets.capture(db, user.user_id, payload)
    except ConnectorProfileServiceError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@router.get("/{preset_id}", response_model=PresetRecord)
async def get(
    preset_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_active_user)],
):
    return presets._find(await presets.list_presets(db, user.user_id), preset_id)


@router.patch("/{preset_id}", response_model=PresetCollection)
async def update(
    preset_id: UUID,
    payload: PresetUpdate,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_active_user)],
):
    return await _mutate(db, user, action="update", preset_id=preset_id, payload=payload.model_dump(exclude_unset=True))


@router.delete("/{preset_id}", response_model=PresetCollection)
async def delete(
    preset_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_active_user)],
):
    return await _mutate(db, user, action="delete", preset_id=preset_id)
