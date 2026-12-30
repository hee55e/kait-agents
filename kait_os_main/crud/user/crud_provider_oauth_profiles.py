from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.provider_oauth_profile import ProviderOAuthProfile
from kait_os_main.schemas.provider_oauth_profile import (
    ProviderOAuthProfileUpdate,
    normalize_oauth_auth_mode,
    normalize_oauth_profile_id,
    normalize_oauth_provider,
)


async def get_provider_oauth_profile(
    db: AsyncSession,
    user_id: UUID,
    provider: str,
    auth_mode: str | None,
    profile_id: str | None,
) -> ProviderOAuthProfile | None:
    result = await db.execute(
        select(ProviderOAuthProfile).where(
            and_(
                ProviderOAuthProfile.user_id == user_id,
                ProviderOAuthProfile.provider == normalize_oauth_provider(provider),
                ProviderOAuthProfile.auth_mode == normalize_oauth_auth_mode(auth_mode),
                ProviderOAuthProfile.profile_id == normalize_oauth_profile_id(profile_id),
            )
        )
    )
    return result.scalar_one_or_none()


async def list_provider_oauth_profiles(
    db: AsyncSession,
    user_id: UUID,
    provider: str,
    auth_mode: str | None,
) -> list[ProviderOAuthProfile]:
    stmt = (
        select(ProviderOAuthProfile)
        .where(
            and_(
                ProviderOAuthProfile.user_id == user_id,
                ProviderOAuthProfile.provider == normalize_oauth_provider(provider),
                ProviderOAuthProfile.auth_mode == normalize_oauth_auth_mode(auth_mode),
            )
        )
        .order_by(
            ProviderOAuthProfile.priority.desc(),
            ProviderOAuthProfile.created_at.asc(),
            ProviderOAuthProfile.profile_id.asc(),
        )
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def upsert_provider_oauth_profile(
    db: AsyncSession,
    user_id: UUID,
    provider: str,
    auth_mode: str | None,
    profile_id: str | None,
    *,
    display_name: str,
    provider_account_id: str | None = None,
    provider_email: str | None = None,
    enabled: bool = True,
    priority: int = 100,
    note: str | None = None,
    profile_metadata: dict | None = None,
    last_connected_at: datetime | None = None,
) -> ProviderOAuthProfile:
    record = await get_provider_oauth_profile(db, user_id, provider, auth_mode, profile_id)
    if record is None:
        record = ProviderOAuthProfile(
            user_id=user_id,
            provider=normalize_oauth_provider(provider),
            auth_mode=normalize_oauth_auth_mode(auth_mode),
            profile_id=normalize_oauth_profile_id(profile_id),
            display_name=display_name.strip(),
            enabled=bool(enabled),
            priority=int(priority),
        )
        db.add(record)

    if display_name.strip():
        record.display_name = display_name.strip()
    if provider_account_id is not None:
        record.provider_account_id = provider_account_id
    if provider_email is not None:
        record.provider_email = provider_email
    record.enabled = bool(enabled)
    record.priority = int(priority)
    record.note = note
    if profile_metadata is not None:
        record.profile_metadata = dict(profile_metadata)
    if last_connected_at is not None:
        record.last_connected_at = last_connected_at

    try:
        await db.flush()
        await db.refresh(record)
    except IntegrityError as exc:
        if "uq_provider_oauth_profiles_identity" in str(exc):
            raise ValueError("provider OAuth profile already exists") from exc
        raise
    return record


async def update_provider_oauth_profile(
    db: AsyncSession,
    user_id: UUID,
    provider: str,
    auth_mode: str | None,
    profile_id: str | None,
    payload: ProviderOAuthProfileUpdate,
) -> ProviderOAuthProfile | None:
    record = await get_provider_oauth_profile(db, user_id, provider, auth_mode, profile_id)
    if record is None:
        return None
    for key, value in payload.model_dump(exclude_unset=True).items():
        if key in {"display_name", "enabled", "priority"} and value is None:
            continue
        setattr(record, key, value)
    await db.flush()
    await db.refresh(record)
    return record


async def delete_provider_oauth_profile(
    db: AsyncSession,
    user_id: UUID,
    provider: str,
    auth_mode: str | None,
    profile_id: str | None,
) -> bool:
    record = await get_provider_oauth_profile(db, user_id, provider, auth_mode, profile_id)
    if record is None:
        return False
    await db.delete(record)
    await db.flush()
    return True
