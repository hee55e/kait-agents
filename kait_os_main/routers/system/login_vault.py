"""Owner login vault API — the read surface the settings UI is allowed to use.

The vault itself lives in ``services/identity/login_credential_vault.py``. This router is a
thin projection of it, and it deliberately exposes **no plaintext password exit**. The Owner
sees the site, the account identifier and a fixed password mask; filling a password into a
browser is a separate recipient-only path that never routes through HTTP.

A site is not an identity: one exact HTTPS origin may hold several saved sign-ins, because
the Owner's primary and secondary accounts for the same site are both real. Every entry is
therefore addressed by ``credential_id``. ``origin`` remains a convenience for the common case
of a site with one saved sign-in, and the delete endpoint refuses to guess when an origin has
more than one — deleting the wrong account silently is worse than asking which one.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.services.identity.login_credential_vault import (
    canonical_origin,
    describe_for_owner,
    revoke,
    save,
    update_metadata,
)
from kait_os_main.services.system.authn import get_current_active_user

logger = logging.getLogger(__name__)

router = APIRouter()


# ============================================================================
# Pydantic Schemas
# ============================================================================


class VaultEntryResponse(BaseModel):
    """One saved sign-in. The password half is a fixed mask, never its real length."""

    credential_id: str
    origin: str
    label: str
    description: str = ""
    identifier: str
    identifier_readable: bool = Field(
        ...,
        description="False when the sealed row cannot be opened under the current master key",
    )
    password_masked: str
    created_at: str | None = None
    updated_at: str | None = None
    last_used_at: str | None = None


class VaultListResponse(BaseModel):
    entries: list[VaultEntryResponse]
    total: int


class VaultEntryUpsert(BaseModel):
    """Save or replace the Owner's sign-in for one account on one exact HTTPS origin."""

    origin: str = Field(..., min_length=1, max_length=270, description="예: https://nid.naver.com")
    identifier: str = Field(..., min_length=1, max_length=512, description="이메일 또는 사용자 이름")
    password: str = Field(..., min_length=1, description="비밀번호 (저장 시에만 사용)")
    label: str = Field("", max_length=255, description="UI 표시용 이름 (선택)")
    description: str = Field("", max_length=500, description="간단한 설명 (선택)")


class VaultEntryMetadata(BaseModel):
    """Rename or describe one saved sign-in. Neither field touches the sealed secret."""

    credential_id: str = Field(..., description="어느 계정인지 지정")
    label: str | None = Field(None, max_length=255, description="표시용 이름 (선택)")
    description: str | None = Field(None, max_length=500, description="간단한 설명 (선택)")


# ============================================================================
# Endpoints
# ============================================================================


@router.get("/users/me/vault", response_model=VaultListResponse)
async def list_vault(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """저장된 로그인 목록. 비밀번호는 고정 마스크로만 노출된다."""
    entries = await describe_for_owner(db, user_id=current_user.user_id)
    return VaultListResponse(entries=entries, total=len(entries))


@router.put("/users/me/vault", response_model=VaultEntryResponse, status_code=status.HTTP_200_OK)
async def upsert_vault_entry(
    payload: VaultEntryUpsert,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """금고 항목 저장/교체. 같은 사이트라도 계정이 다르면 각각 보존된다.

    같은 계정을 다시 저장하면 그 계정만 교체된다(비밀번호 정정 경로).
    """
    canonical = canonical_origin(payload.origin)
    if canonical is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="origin은 경로·쿼리·포트 없는 정확한 HTTPS 주소여야 합니다 (예: https://nid.naver.com)",
        )
    saved_id = await save(
        db,
        user_id=current_user.user_id,
        origin=canonical,
        identifier=payload.identifier,
        password=payload.password,
        label=payload.label,
        description=payload.description,
    )
    if saved_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="저장할 수 없는 값입니다 (식별자 또는 비밀번호 형식 확인)",
        )
    entries = await describe_for_owner(db, user_id=current_user.user_id)
    for entry in entries:
        if entry["credential_id"] == str(saved_id):
            return VaultEntryResponse(**entry)
    raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="저장 후 조회 실패")


@router.patch("/users/me/vault", status_code=status.HTTP_204_NO_CONTENT)
async def update_vault_entry_metadata(
    payload: VaultEntryMetadata,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """저장된 로그인의 이름·설명만 바꾼다. 비밀번호는 건드리지 않고 다시 받지도 않는다."""
    from uuid import UUID

    try:
        target = UUID(payload.credential_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="credential_id 형식이 올바르지 않습니다",
        )
    if payload.label is None and payload.description is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="label 또는 description 중 하나는 있어야 합니다",
        )
    updated = await update_metadata(
        db, user_id=current_user.user_id, credential_id=target,
        label=payload.label, description=payload.description,
    )
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="저장된 로그인이 없습니다")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/users/me/vault", status_code=status.HTTP_204_NO_CONTENT)
async def delete_vault_entry(
    origin: str | None = None,
    credential_id: str | None = None,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """금고 항목 삭제. 봉인 물질을 지우고 tombstone만 남겨 stale 클라이언트의 재생성을 막는다.

    ``credential_id``가 정확한 주소다. ``origin``만 준 경우 그 사이트에 저장된 로그인이
    하나뿐일 때만 삭제하고, 여럿이면 409로 되돌려 어느 계정인지 묻는다 — 남의 계정을
    조용히 지우는 것보다 한 번 묻는 편이 낫다.
    """
    from uuid import UUID

    if credential_id is not None:
        try:
            target = UUID(credential_id)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="credential_id 형식이 올바르지 않습니다",
            )
        if not await revoke(db, user_id=current_user.user_id, credential_id=target):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="저장된 로그인이 없습니다")
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    if origin is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="credential_id 또는 origin이 필요합니다",
        )
    canonical = canonical_origin(origin)
    if canonical is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="origin은 경로·쿼리·포트 없는 정확한 HTTPS 주소여야 합니다",
        )
    entries = await describe_for_owner(db, user_id=current_user.user_id)
    matches = [e for e in entries if e["origin"] == canonical]
    if not matches:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="저장된 로그인이 없습니다")
    if len(matches) > 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"이 사이트에는 저장된 로그인이 {len(matches)}개 있습니다. "
                "credential_id로 어느 계정인지 지정하세요."
            ),
        )
    if not await revoke(db, user_id=current_user.user_id,
                        credential_id=UUID(matches[0]["credential_id"])):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="저장된 로그인이 없습니다")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
