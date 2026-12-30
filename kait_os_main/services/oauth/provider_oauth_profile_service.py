from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from kait_os_main.crud.user import crud_provider_oauth_profiles
from kait_os_main.schemas.provider_oauth_profile import ProviderOAuthProfileUpdate


class ProviderOAuthProfileService:
    """Owns durable, non-secret metadata for provider OAuth token profiles."""

    @staticmethod
    def _is_missing_table_error(exc: BaseException) -> bool:
        text = str(exc).lower()
        return any(
            marker in text
            for marker in (
                "provider_oauth_profiles does not exist",
                "no such table: provider_oauth_profiles",
                'relation "provider_oauth_profiles" does not exist',
                "undefinedtable",
            )
        )

    @classmethod
    def _default_display_name(cls, profile: dict[str, Any], ordinal: int) -> str:
        provider_email = str(profile.get("provider_email") or "").strip()
        if provider_email:
            return provider_email
        account_id = str(profile.get("account_id") or "").strip()
        if account_id:
            if len(account_id) > 10:
                return f"Account …{account_id[-6:]}"
            return f"Account {account_id}"
        profile_id = str(profile.get("id") or "default")
        if profile_id == "default":
            return "Default account"
        return f"Account {ordinal}"

    @classmethod
    def sync_discovered_profiles_sync(
        cls,
        engine: Any,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profiles: list[dict[str, Any]],
    ) -> list[Any]:
        """Materialize legacy token profiles before the synchronous selector reads them."""
        from kait_os_main.db_models.provider_oauth_profile import ProviderOAuthProfile
        from kait_os_main.schemas.provider_oauth_profile import (
            normalize_oauth_auth_mode,
            normalize_oauth_profile_id,
            normalize_oauth_provider,
        )

        normalized_provider = normalize_oauth_provider(provider)
        normalized_auth_mode = normalize_oauth_auth_mode(auth_mode)
        with Session(engine) as session:
            existing_records = list(
                session.execute(
                    select(ProviderOAuthProfile).where(
                        and_(
                            ProviderOAuthProfile.user_id == user_id,
                            ProviderOAuthProfile.provider == normalized_provider,
                            ProviderOAuthProfile.auth_mode == normalized_auth_mode,
                        )
                    )
                ).scalars().all()
            )
            existing_by_id = {record.profile_id: record for record in existing_records}
            changed = False
            for ordinal, profile in enumerate(profiles, start=1):
                profile_id = normalize_oauth_profile_id(str(profile.get("id") or "default"))
                record = existing_by_id.get(profile_id)
                account_id = profile.get("account_id")
                if record is None:
                    record = ProviderOAuthProfile(
                        user_id=user_id,
                        provider=normalized_provider,
                        auth_mode=normalized_auth_mode,
                        profile_id=profile_id,
                        display_name=cls._default_display_name(profile, ordinal),
                        provider_account_id=account_id,
                        enabled=True,
                        priority=100,
                        profile_metadata={"migration_source": "user_env_suffix"},
                        last_connected_at=datetime.now(UTC),
                    )
                    session.add(record)
                    existing_by_id[profile_id] = record
                    changed = True
                elif account_id and record.provider_account_id != account_id:
                    record.provider_account_id = account_id
                    changed = True
            if changed:
                session.commit()
            return list(existing_by_id.values())
    @classmethod
    async def record_connected_profile(
        cls,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
        *,
        provider_account_id: str | None = None,
        provider_email: str | None = None,
    ):
        lookup_id = str(profile_id or "default")
        try:
            async with db.begin_nested():
                existing = await crud_provider_oauth_profiles.get_provider_oauth_profile(
                    db, user_id, provider, auth_mode, lookup_id
                )
                if existing is None:
                    seed = {
                        "id": lookup_id,
                        "account_id": provider_account_id,
                        "provider_email": provider_email,
                    }
                    return await crud_provider_oauth_profiles.upsert_provider_oauth_profile(
                        db,
                        user_id,
                        provider,
                        auth_mode,
                        lookup_id,
                        display_name=cls._default_display_name(seed, 1),
                        provider_account_id=provider_account_id,
                        provider_email=provider_email,
                        enabled=True,
                        priority=100,
                        profile_metadata={"migration_source": "oauth_connect"},
                        last_connected_at=datetime.now(UTC),
                    )

                if provider_account_id is not None:
                    existing.provider_account_id = provider_account_id
                if provider_email is not None:
                    existing.provider_email = provider_email
                existing.last_connected_at = datetime.now(UTC)
                await db.flush()
                await db.refresh(existing)
                return existing
        except (OperationalError, ProgrammingError) as exc:
            if cls._is_missing_table_error(exc):
                return None
            raise

    @classmethod
    async def sync_discovered_profiles(
        cls,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profiles: list[dict[str, Any]],
    ) -> list[Any]:
        for ordinal, profile in enumerate(profiles, start=1):
            profile_id = str(profile.get("id") or "default")
            existing = await crud_provider_oauth_profiles.get_provider_oauth_profile(
                db, user_id, provider, auth_mode, profile_id
            )
            if existing is None:
                await crud_provider_oauth_profiles.upsert_provider_oauth_profile(
                    db,
                    user_id,
                    provider,
                    auth_mode,
                    profile_id,
                    display_name=cls._default_display_name(profile, ordinal),
                    provider_account_id=profile.get("account_id"),
                    enabled=True,
                    priority=100,
                    profile_metadata={"migration_source": "user_env_suffix"},
                    last_connected_at=datetime.now(UTC),
                )
                continue

            changed = False
            account_id = profile.get("account_id")
            if account_id and existing.provider_account_id != account_id:
                existing.provider_account_id = account_id
                changed = True
            if changed:
                await db.flush()

        return await crud_provider_oauth_profiles.list_provider_oauth_profiles(
            db, user_id, provider, auth_mode
        )

    @classmethod
    async def overlay_profiles(
        cls,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        token_profiles: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        try:
            async with db.begin_nested():
                records = await cls.sync_discovered_profiles(db, user_id, provider, auth_mode, token_profiles)
        except (OperationalError, ProgrammingError) as exc:
            if cls._is_missing_table_error(exc):
                return [dict(profile) for profile in token_profiles]
            raise
        metadata_by_id = {record.profile_id: record for record in records}
        result: list[dict[str, Any]] = []
        for profile in token_profiles:
            item = dict(profile)
            record = metadata_by_id.get(str(profile.get("id") or "default"))
            if record is not None:
                item.update(
                    {
                        "oauth_profile_id": str(record.oauth_profile_id),
                        "display_name": record.display_name,
                        "label": record.display_name,
                        "enabled": bool(record.enabled),
                        "priority": int(record.priority),
                        "note": record.note,
                        "provider_email": record.provider_email,
                        "last_connected_at": record.last_connected_at,
                    }
                )
            result.append(item)
        return result

    @classmethod
    async def update_profile(
        cls,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str,
        payload: ProviderOAuthProfileUpdate,
    ):
        return await crud_provider_oauth_profiles.update_provider_oauth_profile(
            db, user_id, provider, auth_mode, profile_id, payload
        )

    @classmethod
    async def delete_profile_metadata(
        cls,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        profile_id: str,
    ) -> bool:
        return await crud_provider_oauth_profiles.delete_provider_oauth_profile(
            db, user_id, provider, auth_mode, profile_id
        )


    @classmethod
    async def clear_lifecycle_state(
        cls,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
        auth_mode: str | None,
        *,
        profile_id: str | None = None,
        clear_affinity: bool = True,
        clear_cursors: bool = True,
    ) -> None:
        """Clear durable runtime, affinity, and cursor state after account lifecycle changes."""
        from kait_os_main.db_models.provider_oauth_account_affinity import ProviderOAuthAccountAffinity
        from kait_os_main.db_models.provider_oauth_runtime_state import ProviderOAuthRuntimeState
        from kait_os_main.db_models.provider_oauth_selection_cursor import ProviderOAuthSelectionCursor
        from kait_os_main.schemas.provider_oauth_profile import (
            normalize_oauth_auth_mode,
            normalize_oauth_profile_id,
            normalize_oauth_provider,
        )
        from kait_os_main.services.oauth.runtime import get_oauth_account_selector

        normalized_provider = normalize_oauth_provider(provider)
        normalized_auth_mode = normalize_oauth_auth_mode(auth_mode)
        scope = [
            ProviderOAuthRuntimeState.user_id == user_id,
            ProviderOAuthRuntimeState.provider == normalized_provider,
            ProviderOAuthRuntimeState.auth_mode == normalized_auth_mode,
        ]
        affinity_scope = [
            ProviderOAuthAccountAffinity.user_id == user_id,
            ProviderOAuthAccountAffinity.provider == normalized_provider,
            ProviderOAuthAccountAffinity.auth_mode == normalized_auth_mode,
        ]
        if profile_id is not None:
            normalized_profile_id = normalize_oauth_profile_id(profile_id)
            scope.append(ProviderOAuthRuntimeState.profile_id == normalized_profile_id)
            affinity_scope.append(ProviderOAuthAccountAffinity.profile_id == normalized_profile_id)

        await db.execute(delete(ProviderOAuthRuntimeState).where(and_(*scope)))
        if clear_affinity:
            await db.execute(delete(ProviderOAuthAccountAffinity).where(and_(*affinity_scope)))
            get_oauth_account_selector().clear_account_pins(
                user_id=user_id,
                provider=normalized_provider,
                auth_mode=normalized_auth_mode,
                profile_id=profile_id,
            )
        if clear_cursors:
            await db.execute(
                delete(ProviderOAuthSelectionCursor).where(
                    and_(
                        ProviderOAuthSelectionCursor.user_id == user_id,
                        ProviderOAuthSelectionCursor.provider == normalized_provider,
                        ProviderOAuthSelectionCursor.auth_mode == normalized_auth_mode,
                    )
                )
            )
        await db.flush()
