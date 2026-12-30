"""API key management router."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.auth import crud_api_keys
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.api_keys import (
    APIKeyCreate,
    APIKeyCreateResponse,
    APIKeyListResponse,
    APIKeyResponse,
    APIKeyUpdate,
)
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter()


def _serialize_key(key) -> APIKeyResponse:
    """Convert ORM objects to Pydantic responses."""

    return APIKeyResponse.model_validate(key, from_attributes=True)


@router.get("", response_model=APIKeyListResponse)
async def list_api_keys(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIKeyListResponse:
    """Return every API key owned by the authenticated user."""

    keys = await crud_api_keys.get_user_api_keys(db, current_user.user_id)
    return APIKeyListResponse(keys=[_serialize_key(key) for key in keys])


@router.get("/{key_id}", response_model=APIKeyResponse)
async def get_api_key_detail(
    key_id: UUID,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIKeyResponse:
    """Fetch a single API key the user owns."""

    key = await crud_api_keys.get_api_key(db, key_id)
    if not key or key.user_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API 키를 찾을 수 없습니다")
    return _serialize_key(key)


@router.post("", response_model=APIKeyCreateResponse, status_code=status.HTTP_201_CREATED)
async def create_api_key(
    request: APIKeyCreate,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIKeyCreateResponse:
    """Create a new API key for the authenticated user."""

    name = request.name.strip()
    if not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="API 키 이름은 필수입니다")

    key_obj, raw_key = await crud_api_keys.create_api_key(
        db=db,
        user_id=current_user.user_id,
        name=name,
        description=request.description,
        scopes=request.scopes,
    )

    await db.commit()
    await db.refresh(key_obj)

    base_response = _serialize_key(key_obj)
    return APIKeyCreateResponse(**base_response.model_dump(), key=raw_key)


@router.put("/{key_id}", response_model=APIKeyResponse)
async def update_api_key(
    key_id: UUID,
    payload: APIKeyUpdate,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIKeyResponse:
    """Update metadata or scopes for an existing API key."""

    if not any(value is not None for value in (payload.name, payload.description, payload.scopes, payload.is_active)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="수정할 필드를 지정하세요")

    name = payload.name.strip() if isinstance(payload.name, str) else payload.name
    if payload.name is not None and not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="API 키 이름은 비워둘 수 없습니다")

    updated = await crud_api_keys.update_api_key(
        db=db,
        key_id=key_id,
        user_id=current_user.user_id,
        name=name,
        description=payload.description,
        scopes=payload.scopes,
        is_active=payload.is_active,
    )

    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API 키를 찾을 수 없습니다")

    await db.commit()
    return _serialize_key(updated)


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_api_key(
    key_id: UUID,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Soft-delete (revoke) an API key."""

    revoked = await crud_api_keys.revoke_api_key(db, key_id=key_id, user_id=current_user.user_id)
    if not revoked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API 키를 찾을 수 없습니다")

    await db.commit()
    return None
