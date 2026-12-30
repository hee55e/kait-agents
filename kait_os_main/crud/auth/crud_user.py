from __future__ import annotations

# 파일명: crud/crud_user.py
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from kait_os_main.db_models.user import User
from kait_os_main.schemas.profile_image import (
    MAX_PROFILE_IMAGE_URLS,
    reconcile_profile_image_output,
    resolve_profile_image_state,
    sanitize_profile_image_url_output,
)

if TYPE_CHECKING:
    from kait_os_main.schemas.user import UserCreate, UserUpdate

async def get_user(db: AsyncSession, user_id: UUID) -> User | None:
    """ID로 사용자를 조회합니다."""
    result = await db.execute(select(User).where(User.user_id == user_id))
    return result.scalar_one_or_none()


async def get_user_by_email(db: AsyncSession, email: str) -> User | None:
    """이메일로 사용자를 조회합니다.

    정규화된 이메일과 정확히 일치하는 행을 먼저 찾는다. 이 경로는
    ``ix_users_email`` 유니크 btree를 타므로(0.26ms) 저장 시 소문자로
    정규화된 대부분의 사용자를 전수 스캔 없이 찾는다. 레거시 대소문자
    혼합 행이 남아 있을 때만 ``lower(email)`` 폴백으로 내려간다(6.2ms).
    """
    normalized_email = (email or "").strip().lower()
    if not normalized_email:
        return None
    result = await db.execute(select(User).where(User.email == normalized_email))
    user = result.scalar_one_or_none()
    if user is not None:
        return user
    fallback = await db.execute(
        select(User).where(func.lower(User.email) == normalized_email)
    )
    return fallback.scalar_one_or_none()


async def get_user_by_username(db: AsyncSession, username: str) -> User | None:
    """사용자 이름으로 사용자를 조회합니다."""
    result = await db.execute(select(User).where(User.username == username))
    return result.scalar_one_or_none()


async def create_user(db: AsyncSession, user_data: UserCreate) -> User:
    """새로운 사용자를 생성합니다.

    Note: CRUD 레이어는 flush만 수행합니다.
    호출자(router/service)가 commit을 처리해야 합니다.
    """
    # 인증 조회 경로에서 passlib를 강제 로드하지 않도록 지연 임포트한다.
    from kait_os_main.core.security.hashing import get_password_hash

    hashed_password = get_password_hash(user_data.password)
    # password는 User 모델에 없으므로 exclude하고, hashed_password를 명시적으로 설정
    data = user_data.model_dump(exclude={"password"})

    db_user = User(**data, hashed_password=hashed_password)
    db.add(db_user)
    await db.flush()
    await db.refresh(db_user)
    return db_user


async def update_user(db: AsyncSession, db_user: User, user_update: UserUpdate) -> User:
    """사용자 프로필 정보를 업데이트합니다.

    Note: CRUD 레이어는 flush만 수행합니다.
    호출자(router/service)가 commit을 처리해야 합니다.

    Raises:
        ValueError: 사용자 이름이 이미 사용 중인 경우
    """
    update_data = user_update.model_dump(exclude_unset=True)

    if "username" in update_data:
        new_username = update_data["username"]
        if new_username:
            existing_user = await get_user_by_username(db, new_username)
            if existing_user and existing_user.user_id != db_user.user_id:
                raise ValueError("이미 사용 중인 사용자 이름입니다.")

    if "profile_image_url" in update_data or "profile_image_urls" in update_data:
        # Auth may already have populated the identity map. Reload under lock
        # so a legacy scalar update cannot clobber a concurrently saved gallery.
        locked = await db.execute(
            select(User)
            .where(User.user_id == db_user.user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        db_user = locked.scalar_one()
        primary_supplied = "profile_image_url" in update_data
        gallery_supplied = "profile_image_urls" in update_data
        primary = update_data.get("profile_image_url")
        gallery = update_data.get("profile_image_urls")
        for value in ([primary] if primary is not None else []) + (gallery or []):
            if sanitize_profile_image_url_output(value) is None:
                raise ValueError("Unsupported profile image URL.")

        old_primary, old_gallery = reconcile_profile_image_output(
            db_user.profile_image_url, db_user.profile_image_urls
        )
        if primary_supplied and not gallery_supplied:
            if primary is None and len(old_gallery) > 1:
                raise ValueError("Use the profile image gallery to remove saved profile images.")
            if primary is not None and old_gallery and primary not in old_gallery:
                if len(old_gallery) >= MAX_PROFILE_IMAGE_URLS:
                    raise ValueError("Remove a saved profile image before adding another.")
                gallery = [*old_gallery, primary]
                gallery_supplied = True
        update_data["profile_image_url"], update_data["profile_image_urls"] = resolve_profile_image_state(
            existing_profile_image_url=old_primary,
            existing_profile_image_urls=old_gallery,
            profile_image_url_supplied=primary_supplied,
            profile_image_url=primary,
            profile_image_urls_supplied=gallery_supplied,
            profile_image_urls=gallery,
        )
    for field, value in update_data.items():
        setattr(db_user, field, value)

    await db.flush()
    await db.refresh(db_user)
    return db_user
