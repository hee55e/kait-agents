# 파일명: crud/user/crud_user_skills.py
# 사용자 Skill CRUD 작업

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from kait_os_main.core.skills.contracts import (
    normalize_allowed_skill_names,
    normalize_skill_name,
    SkillActorKind,
    SkillCreationOrigin,
    SkillManifest,
    SkillSourceKind,
)
from kait_os_main.db_models.user_skills import UserSkill
from kait_os_main.schemas.user_skills import UserSkillCreate, UserSkillUpdate
from kait_os_main.utils.logger import get_logger

logger = get_logger("crud.user_skills")


async def create_user_skill(
    db: AsyncSession,
    user_id: UUID,
    skill_data: UserSkillCreate,
    *,
    creation_origin: SkillCreationOrigin | str = SkillCreationOrigin.OWNER_USER_AUTHORED,
    creator_actor_kind: SkillActorKind | str = SkillActorKind.OWNER_USER,
    creator_ai_id: UUID | None = None,
    creator_display_name: str | None = None,
    authorship_verified: bool = True,
) -> UserSkill:
    """Create a user-owned Skill.

    CRUD layer flushes only. Caller owns commit/rollback.
    """
    skill = UserSkill(
        user_id=user_id,
        name=normalize_skill_name(skill_data.name),
        display_name=skill_data.display_name or skill_data.name,
        description=skill_data.description,
        when_to_use=skill_data.when_to_use,
        category=skill_data.category or "custom",
        tags=skill_data.tags or [],
        frontmatter=dict(skill_data.frontmatter or {}),
        body=skill_data.body or "",
        source_kind=SkillSourceKind.USER.value,
        source_ref=skill_data.source_ref,
        version=skill_data.version,
        creation_origin=str(getattr(creation_origin, "value", creation_origin)),
        creator_actor_kind=str(getattr(creator_actor_kind, "value", creator_actor_kind)),
        creator_ai_id=creator_ai_id,
        creator_display_name=creator_display_name,
        last_modified_actor_kind=str(getattr(creator_actor_kind, "value", creator_actor_kind)),
        last_modified_ai_id=creator_ai_id,
        last_modified_display_name=creator_display_name,
        authorship_verified=bool(authorship_verified),
        priority=skill_data.priority,
        is_active=True,
    )
    db.add(skill)
    try:
        await db.flush()
        await db.refresh(skill)
        logger.info("Created user skill: %s for user %s", skill.name, user_id)
        return skill
    except IntegrityError as exc:
        if "uq_user_skills_user_name" in str(exc):
            raise ValueError(f"Skill with name '{skill_data.name}' already exists") from exc
        raise


async def get_user_skills(
    db: AsyncSession,
    user_id: UUID,
    *,
    category: str | None = None,
    is_active: bool | None = True,
    creator_ai_id: UUID | None = None,
    creation_origin: SkillCreationOrigin | str | None = None,
) -> list[UserSkill]:
    """List user-owned Skills."""
    query = select(UserSkill).where(UserSkill.user_id == user_id)
    if category:
        query = query.where(UserSkill.category == category)
    if is_active is not None:
        query = query.where(UserSkill.is_active == bool(is_active))
    if creator_ai_id is not None:
        query = query.where(UserSkill.creator_ai_id == creator_ai_id)
    if creation_origin is not None:
        origin_value = str(getattr(creation_origin, "value", creation_origin)).strip()
        query = query.where(UserSkill.creation_origin == origin_value)
    query = query.order_by(UserSkill.priority.asc(), UserSkill.created_at.desc())
    result = await db.execute(query)
    return list(result.scalars().all())


async def get_user_owned_ai_instance(db: AsyncSession, user_id: UUID, ai_instance_id: UUID):
    """Resolve an AI actor only inside the authenticated owner scope."""
    from kait_os_main.db_models.cognitive_architecture import AIInstance

    result = await db.execute(
        select(AIInstance).where(
            AIInstance.ai_instance_id == ai_instance_id,
            AIInstance.user_id == user_id,
        )
    )
    return result.scalar_one_or_none()


async def get_user_skill(db: AsyncSession, user_id: UUID, skill_id: UUID) -> UserSkill | None:
    """Get a user-owned Skill by id."""
    result = await db.execute(
        select(UserSkill).where(and_(UserSkill.skill_id == skill_id, UserSkill.user_id == user_id))
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def get_user_skill_by_name(db: AsyncSession, user_id: UUID, skill_name: str) -> UserSkill | None:
    """Get a user-owned Skill by canonical name."""
    result = await db.execute(
        select(UserSkill).where(
            and_(UserSkill.user_id == user_id, UserSkill.name == normalize_skill_name(skill_name))
        )
    )
    return result.scalar_one_or_none()


async def update_user_skill(
    db: AsyncSession,
    user_id: UUID,
    skill_id: UUID,
    skill_update: UserSkillUpdate,
    *,
    modifier_actor_kind: SkillActorKind | str | None = None,
    modifier_ai_id: UUID | None = None,
    modifier_display_name: str | None = None,
) -> UserSkill | None:
    """Patch a user-owned Skill.

    CRUD layer flushes only. Caller owns commit/rollback.
    """
    skill = await get_user_skill(db, user_id, skill_id)
    if not skill:
        return None

    update_data = skill_update.model_dump(exclude_unset=True)
    examples_supplied = "usage_examples" in update_data
    examples = update_data.pop("usage_examples", None)
    if examples_supplied or "frontmatter" in update_data:
        previous = dict(skill.frontmatter or {})
        incoming = update_data.get("frontmatter")
        frontmatter = dict(incoming) if isinstance(incoming, dict) else previous.copy()
        if examples_supplied:
            frontmatter["usage_examples"] = examples
        elif "usage_examples" not in frontmatter and "usage_examples" in previous:
            # Editing unrelated frontmatter must not silently erase examples.
            frontmatter["usage_examples"] = previous["usage_examples"]
        update_data["frontmatter"] = frontmatter
    if modifier_actor_kind is not None:
        skill.last_modified_actor_kind = str(getattr(modifier_actor_kind, "value", modifier_actor_kind))
        skill.last_modified_ai_id = modifier_ai_id
        skill.last_modified_display_name = modifier_display_name

    for field, value in update_data.items():
        if value is None:
            setattr(skill, field, value)
        elif field == "tags":
            setattr(skill, field, list(value or []))
        elif field == "frontmatter":
            setattr(skill, field, dict(value or {}))
        else:
            setattr(skill, field, value)

    try:
        await db.flush()
        await db.refresh(skill)
        logger.info("Updated user skill %s for user %s", skill_id, user_id)
        return skill
    except IntegrityError as exc:
        if "uq_user_skills_user_name" in str(exc):
            raise ValueError(f"Skill with name '{skill.name}' already exists for this user") from exc
        raise


async def delete_user_skill(db: AsyncSession, user_id: UUID, skill_id: UUID) -> bool:
    """Delete a user-owned Skill and remove dangling processor profile bindings."""
    skill = await get_user_skill(db, user_id, skill_id)
    if not skill:
        return False

    deleted_name = str(skill.name)
    await db.delete(skill)
    await db.flush()
    removed = await _remove_skill_binding_from_processors(db, user_id, deleted_name)
    if removed:
        logger.info(
            "Removed deleted skill '%s' from %s processor skill profile(s) for user %s",
            deleted_name,
            removed,
            user_id,
        )
    return True


async def get_active_user_skill_manifests(
    db: AsyncSession,
    user_id: UUID,
    *,
    include_body: bool = False,
    allowed_skill_names: Iterable[str] | None = None,
) -> dict[str, SkillManifest]:
    """Return active user Skills as runtime-neutral Skill manifests keyed by name.

    ``allowed_skill_names`` is a ProcessorUnit binding guard, not a storage
    owner. ``None`` preserves the existing all-active-skill catalog behavior;
    an empty iterable intentionally returns no rows.
    """
    normalized_allowed = normalize_allowed_skill_names(allowed_skill_names)
    if normalized_allowed == set():
        return {}

    query = select(UserSkill).where(UserSkill.user_id == user_id, UserSkill.is_active.is_(True))
    if not include_body:
        query = query.options(defer(UserSkill.body, raiseload=True)).execution_options(populate_existing=True)
    if normalized_allowed is not None:
        query = query.where(UserSkill.name.in_(sorted(normalized_allowed)))
    query = query.order_by(UserSkill.priority.asc(), UserSkill.created_at.desc())
    result = await db.execute(query)
    skills = list(result.scalars().all())
    return {skill.name: skill.to_skill_manifest(include_body=include_body) for skill in skills}


async def set_processor_skill_binding(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    skill_name: str,
    enabled: bool = True,
    require_user_skill_exists: bool = False,
) -> dict[str, object] | None:
    """Activate/deactivate a Skill for a specific ProcessorUnit config profile.

    `require_user_skill_exists=False` is intentional: processor binding may point
    to file-backed project/system skills that do not have a UserSkill DB row.
    """
    from kait_os_main.db_models.cognitive_architecture import ProcessorUnit

    normalized = normalize_skill_name(skill_name)
    processor_result = await db.execute(
        select(ProcessorUnit).where(ProcessorUnit.user_id == user_id, ProcessorUnit.processor_id == processor_id)
    )
    processor = processor_result.scalar_one_or_none()
    if processor is None:
        return None

    if require_user_skill_exists:
        skill = await get_user_skill_by_name(db, user_id, normalized)
        if skill is None:
            raise ValueError(f"Skill with name '{normalized}' was not found for this user")

    config = dict(getattr(processor, "config", None) or {})
    skill_profile = dict(config.get("skills") or {})
    allowed = _normalize_skill_binding_list(skill_profile.get("allowed_skills"))
    if enabled:
        if normalized not in allowed:
            allowed.append(normalized)
        skill_profile["enabled"] = True
    else:
        allowed = [item for item in allowed if item != normalized]
        # Runtime intentionally interprets enabled=True + allowed_skills=[] as
        # "all Skills are bound" for legacy/global opt-in profiles. A per-skill
        # OFF action that removes the final explicit binding must therefore
        # collapse the processor Skill surface to enabled=False; otherwise
        # Studio can show 0 active while preflight exposes every Skill.
        if not allowed:
            skill_profile["enabled"] = False
        elif skill_profile.get("enabled") is not True:
            skill_profile["enabled"] = False
    skill_profile["allowed_skills"] = allowed
    config["skills"] = skill_profile
    processor.config = config
    await db.flush()
    await db.refresh(processor)
    return {"processor_id": str(processor.processor_id), "skills": skill_profile}


async def set_processor_skill_bindings_bulk(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    skill_names: Iterable[str],
    mode: str = "enable",
    require_user_skill_exists: bool = False,
) -> dict[str, object] | None:
    """Atomically apply a binding delta or replacement with one flush/refresh."""
    from kait_os_main.db_models.cognitive_architecture import ProcessorUnit

    normalized_names = _normalize_skill_binding_list(list(skill_names))
    if mode not in {"enable", "disable", "replace"}:
        raise ValueError(f"Unsupported bulk Skill binding mode: {mode}")

    processor_result = await db.execute(
        select(ProcessorUnit).where(ProcessorUnit.user_id == user_id, ProcessorUnit.processor_id == processor_id)
    )
    processor = processor_result.scalar_one_or_none()
    if processor is None:
        return None

    if require_user_skill_exists and normalized_names:
        result = await db.execute(
            select(UserSkill.name).where(
                UserSkill.user_id == user_id,
                UserSkill.is_active.is_(True),
                UserSkill.name.in_(normalized_names),
            )
        )
        found = set(result.scalars().all())
        missing = [name for name in normalized_names if name not in found]
        if missing:
            raise ValueError(f"User Skills not found: {', '.join(missing)}")

    config = dict(getattr(processor, "config", None) or {})
    skill_profile = dict(config.get("skills") or {})
    current = _normalize_skill_binding_list(skill_profile.get("allowed_skills"))

    if mode == "replace":
        allowed = normalized_names
    elif mode == "enable":
        allowed = list(current)
        for name in normalized_names:
            if name not in allowed:
                allowed.append(name)
    else:
        disabled = set(normalized_names)
        allowed = [name for name in current if name not in disabled]

    skill_profile["allowed_skills"] = allowed
    skill_profile["enabled"] = bool(allowed)
    config["skills"] = skill_profile
    processor.config = config
    await db.flush()
    await db.refresh(processor)
    return {
        "processor_id": str(processor.processor_id),
        "skills": skill_profile,
        "mode": mode,
        "affected": normalized_names,
    }


async def _remove_skill_binding_from_processors(db: AsyncSession, user_id: UUID, skill_name: str) -> int:
    """Remove deleted Skill references from ProcessorUnit.config['skills']['allowed_skills']."""
    from kait_os_main.db_models.cognitive_architecture import ProcessorUnit

    normalized = normalize_skill_name(skill_name)
    result = await db.execute(select(ProcessorUnit).where(ProcessorUnit.user_id == user_id))
    processors = result.scalars().all()

    changed = 0
    for processor in processors:
        config = dict(getattr(processor, "config", None) or {})
        skill_profile = dict(config.get("skills") or {})
        allowed = _normalize_skill_binding_list(skill_profile.get("allowed_skills"))
        if normalized not in allowed:
            continue
        next_allowed = [item for item in allowed if item != normalized]
        skill_profile["allowed_skills"] = next_allowed
        if not next_allowed:
            skill_profile["enabled"] = False
        config["skills"] = skill_profile
        processor.config = config
        changed += 1

    if changed:
        await db.flush()
    return changed


def _normalize_skill_binding_list(value: object) -> list[str]:
    """Normalize ProcessorUnit.config['skills']['allowed_skills'] preserving order."""
    if not isinstance(value, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        try:
            normalized = normalize_skill_name(str(item))
        except ValueError:
            continue
        if normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result
