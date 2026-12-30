"""
CRUD Operations for User Executor Config
사용자별 실행기 설정 CRUD
"""

from dataclasses import dataclass
from inspect import isawaitable
from typing import Any, Callable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.attachment_parsing_policy import (
    build_default_parser_settings_payload,
    ensure_parser_settings_defaults,
)
from kait_os_main.db_models.user_executor_config import UserExecutorConfig
from kait_os_main.schemas.user_executor_config import (
    AUXILIARY_INTELLIGENCE_CUSTOM_SETTINGS_KEY,
    UserExecutorConfigCreate,
    UserExecutorConfigUpdate,
    read_auxiliary_intelligence_settings,
)
from kait_os_main.utils.json_utils import clone_json_value

_TOOL_AUTHORIZATION_CUSTOM_SETTINGS_KEY = "tool_authorization"


@dataclass(frozen=True)
class ToolAuthorizationMutationResult:
    status: str
    document: dict[str, Any]
    current_revision: int


def _extract_tool_authorization_document(custom_settings: dict[str, Any] | None) -> dict[str, Any]:
    from kait_os_main.core.permissions.authorization_policy_document import (
        build_default_authorization_document,
        normalize_authorization_document,
    )

    if isinstance(custom_settings, dict):
        stored = custom_settings.get(_TOOL_AUTHORIZATION_CUSTOM_SETTINGS_KEY)
        if isinstance(stored, dict):
            return normalize_authorization_document(stored, require_digest=True)
    return build_default_authorization_document()


async def get_user_config_for_update(db: AsyncSession, user_id: UUID) -> UserExecutorConfig | None:
    """Lock and refresh the user's row for one read-modify-write operation."""

    result = await db.execute(
        select(UserExecutorConfig)
        .where(UserExecutorConfig.user_id == user_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    config = result.scalar_one_or_none()
    if isawaitable(config):
        config = await config
    return config


async def update_tool_authorization_document(
    db: AsyncSession,
    *,
    user_id: UUID,
    expected_revision: int,
    document: dict[str, Any],
) -> ToolAuthorizationMutationResult:
    """Replace the active policy document under a row lock with revision CAS."""

    db_config = await get_user_config_for_update(db, user_id)
    if db_config is None:
        return ToolAuthorizationMutationResult(
            status="not_found",
            document={},
            current_revision=0,
        )

    current = _extract_tool_authorization_document(db_config.custom_settings)
    current_revision = int(current["revision"])
    if current_revision != int(expected_revision):
        return ToolAuthorizationMutationResult(
            status="revision_conflict",
            document=current,
            current_revision=current_revision,
        )

    from kait_os_main.core.permissions.authorization_policy_document import normalize_authorization_document

    normalized = normalize_authorization_document(document, require_digest=True)
    if int(normalized["revision"]) != current_revision + 1:
        raise ValueError("next_revision_mismatch")

    next_settings = clone_json_value(db_config.custom_settings or {})
    next_settings[_TOOL_AUTHORIZATION_CUSTOM_SETTINGS_KEY] = clone_json_value(normalized)
    db_config.custom_settings = ensure_parser_settings_defaults(next_settings)
    await db.flush()
    await db.refresh(db_config)
    return ToolAuthorizationMutationResult(
        status="updated",
        document=clone_json_value(normalized),
        current_revision=int(normalized["revision"]),
    )


class ToolAuthorizationRevisionRequiredError(ValueError):
    """A generic settings write attempted to mutate the revision-owned policy."""


def _reject_generic_tool_authorization_mutation(update: dict[str, Any]) -> None:
    if _TOOL_AUTHORIZATION_CUSTOM_SETTINGS_KEY in update:
        raise ToolAuthorizationRevisionRequiredError("tool_authorization_requires_revisioned_api")


class AuxiliaryIntelligenceDedicatedApiRequiredError(ValueError):
    """A generic settings write attempted to inject or overwrite auxiliary routing."""


def _reject_generic_auxiliary_intelligence_mutation(
    custom_settings_update: dict[str, Any],
    existing_custom_settings: dict[str, Any] | None,
) -> dict[str, Any]:
    """Keep auxiliary routing on its dedicated endpoint.

    A full-settings client may echo the value it just read back, so an identical
    round-trip stays valid (the echoed key is dropped and the stored value is
    preserved untouched). Any different value is a policy injection attempt and
    rejects the whole request before sibling fields are applied.
    """

    if AUXILIARY_INTELLIGENCE_CUSTOM_SETTINGS_KEY not in custom_settings_update:
        return custom_settings_update

    existing = existing_custom_settings if isinstance(existing_custom_settings, dict) else {}
    incoming = custom_settings_update.get(AUXILIARY_INTELLIGENCE_CUSTOM_SETTINGS_KEY)
    if incoming != existing.get(AUXILIARY_INTELLIGENCE_CUSTOM_SETTINGS_KEY):
        raise AuxiliaryIntelligenceDedicatedApiRequiredError("auxiliary_intelligence_requires_dedicated_api")

    sanitized = dict(custom_settings_update)
    sanitized.pop(AUXILIARY_INTELLIGENCE_CUSTOM_SETTINGS_KEY)
    return sanitized


@dataclass(frozen=True)
class AuxiliaryIntelligenceMutationResult:
    status: str
    settings: dict[str, Any]


async def get_auxiliary_intelligence_settings(db: AsyncSession, user_id: UUID) -> dict[str, Any]:
    """Read-only projection. Absent config or corrupt storage projects to OFF/null."""

    config = await get_user_config(db, user_id)
    return read_auxiliary_intelligence_settings(config.custom_settings if config is not None else None)


async def update_auxiliary_intelligence_settings(
    db: AsyncSession,
    *,
    user_id: UUID,
    settings: dict[str, Any],
    validate: Callable[[dict[str, Any]], None] | None = None,
) -> AuxiliaryIntelligenceMutationResult:
    """Replace only the auxiliary block under a row lock, preserving neighbours.

    ``validate`` runs while the row lock is held and receives the *stored* canonical
    settings, so an enumeration or baseline check cannot be raced by another writer
    between read and write.
    """

    db_config = await get_user_config_for_update(db, user_id)
    if db_config is None:
        return AuxiliaryIntelligenceMutationResult(status="not_found", settings={})

    if validate is not None:
        validate(read_auxiliary_intelligence_settings(db_config.custom_settings))

    next_settings = clone_json_value(db_config.custom_settings or {})
    if not isinstance(next_settings, dict):
        next_settings = {}
    next_settings[AUXILIARY_INTELLIGENCE_CUSTOM_SETTINGS_KEY] = clone_json_value(settings)
    db_config.custom_settings = ensure_parser_settings_defaults(next_settings)
    await db.flush()
    await db.refresh(db_config)
    return AuxiliaryIntelligenceMutationResult(
        status="updated",
        settings=read_auxiliary_intelligence_settings(db_config.custom_settings),
    )


def _deep_merge_dict(base: dict, update: dict) -> dict:
    """Deep-merge dicts for JSON settings updates (nested dicts only)."""
    merged = clone_json_value(base or {})
    for key, value in (update or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge_dict(merged[key], value)
        else:
            merged[key] = clone_json_value(value)
    return merged


async def get_user_encrypted_secrets(db: AsyncSession, user_id: UUID) -> str | None:
    """Read only the current ciphertext, not a stale ORM identity or public env."""
    result = await db.execute(
        select(UserExecutorConfig.encrypted_secrets).where(UserExecutorConfig.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def get_user_config(db: AsyncSession, user_id: UUID) -> UserExecutorConfig | None:
    """사용자 설정 조회"""
    result = await db.execute(select(UserExecutorConfig).where(UserExecutorConfig.user_id == user_id))
    config = result.scalar_one_or_none()
    if isawaitable(config):
        config = await config
    return config


async def create_user_config(db: AsyncSession, user_id: UUID, config: UserExecutorConfigCreate) -> UserExecutorConfig:
    """사용자 설정 생성"""
    if isinstance(config.custom_settings, dict) and "category_filesystem_scopes" in config.custom_settings:
        raise ValueError("category_filesystem_scopes_requires_validated_category_api")
    db_config = UserExecutorConfig(user_id=user_id, **config.model_dump())
    db.add(db_config)
    await db.flush()
    await db.refresh(db_config)  # Get updated fields (id, timestamps, etc.)
    # Note: Caller (router/service) is responsible for commit/rollback
    return db_config


async def update_user_config(
    db: AsyncSession, user_id: UUID, config: UserExecutorConfigUpdate
) -> UserExecutorConfig | None:
    """사용자 설정 업데이트"""
    db_config = await get_user_config(db, user_id)

    if not db_config:
        return None

    # 업데이트할 값만 적용
    # IMPORTANT:
    # - Frontends may send explicit nulls; do not overwrite non-nullable DB columns with None.
    # - Keep booleans/zeros: exclude_none only removes actual None values.
    update_data = config.model_dump(exclude_unset=True, exclude_none=True)
    custom_settings_update = update_data.get("custom_settings")
    if isinstance(custom_settings_update, dict):
        # A partial update still writes the entire JSON column. Merge into the locked,
        # current row even when the client did not echo the auxiliary section.
        _reject_generic_tool_authorization_mutation(custom_settings_update)
        _reject_generic_auxiliary_intelligence_mutation(custom_settings_update, db_config.custom_settings)
        db_config = await get_user_config_for_update(db, user_id)
        if db_config is None:
            return None
        # Full-settings clients may echo an unchanged validated scope document.
        if "category_filesystem_scopes" in custom_settings_update:
            current_scopes = (db_config.custom_settings or {}).get("category_filesystem_scopes")
            if custom_settings_update["category_filesystem_scopes"] != current_scopes:
                raise ValueError("category_filesystem_scopes_requires_validated_category_api")
            custom_settings_update = dict(custom_settings_update)
            custom_settings_update.pop("category_filesystem_scopes")
            update_data["custom_settings"] = custom_settings_update
        # An identical echo may have become stale while acquiring the lock.
        custom_settings_update = _reject_generic_auxiliary_intelligence_mutation(
            custom_settings_update,
            db_config.custom_settings,
        )
        update_data["custom_settings"] = custom_settings_update
    for field, value in update_data.items():
        if field == "custom_settings" and isinstance(value, dict):
            existing = db_config.custom_settings if isinstance(db_config.custom_settings, dict) else {}
            merged = _deep_merge_dict(existing, value)
            db_config.custom_settings = ensure_parser_settings_defaults(merged)
            continue
        setattr(db_config, field, value)

    # Ensure parser_settings defaults exist even if custom_settings wasn't updated this call.
    db_config.custom_settings = ensure_parser_settings_defaults(db_config.custom_settings)

    await db.flush()
    await db.refresh(db_config)  # Get updated fields (id, timestamps, etc.)
    # Note: Caller (router/service) is responsible for commit/rollback
    return db_config


async def get_or_create_user_config(db: AsyncSession, user_id: UUID) -> UserExecutorConfig:
    """사용자 설정 조회 또는 기본값으로 생성"""
    config = await get_user_config(db, user_id)

    if not config:
        # 기본 설정으로 생성
        default_parser_settings = build_default_parser_settings_payload()

        defaults = UserExecutorConfigCreate(custom_settings=default_parser_settings)
        if db.get_bind().dialect.name == "sqlite":
            from sqlalchemy.dialects.sqlite import insert

            # Resolve only the first-login user_id race; never overwrite the
            # winner or close the caller's transaction. Other constraints fail.
            await db.execute(
                insert(UserExecutorConfig)
                .values(user_id=user_id, **defaults.model_dump())
                .on_conflict_do_nothing(index_elements=[UserExecutorConfig.user_id])
            )
            result = await db.execute(select(UserExecutorConfig).where(UserExecutorConfig.user_id == user_id))
            config = result.scalar_one()
        else:
            config = await create_user_config(db, user_id, defaults)

    if config is not None:
        # 기존 설정에 parser_settings 기본값이 누락되면 보강
        fixed = ensure_parser_settings_defaults(config.custom_settings)
        if fixed != (config.custom_settings or {}):
            config.custom_settings = fixed
            await db.flush()
            await db.refresh(config)  # Get updated fields (id, timestamps, etc.)
            # Note: Caller (router/service) is responsible for commit/rollback

    return config


async def delete_user_config(db: AsyncSession, user_id: UUID) -> bool:
    """사용자 설정 삭제"""
    db_config = await get_user_config(db, user_id)

    if not db_config:
        return False

    await db.delete(db_config)
    await db.flush()
    # Note: Caller (router/service) is responsible for commit/rollback
    return True
