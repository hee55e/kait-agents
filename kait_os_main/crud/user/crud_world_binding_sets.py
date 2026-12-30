from __future__ import annotations

from uuid import UUID

from sqlalchemy import and_, case, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.cognitive_architecture import ProcessorUnit
from kait_os_main.db_models.world_binding_set import WorldBindingSet
from kait_os_main.schemas.world_binding import WorldBindingSetCreate, WorldBindingSetUpdate, normalize_binding_set_name


def _coerce_uuid(value: str | UUID) -> UUID | None:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


async def create_binding_set(db: AsyncSession, user_id: UUID, payload: WorldBindingSetCreate) -> WorldBindingSet:
    record = WorldBindingSet(
        user_id=user_id,
        name=normalize_binding_set_name(payload.name),
        display_name=payload.display_name,
        description=payload.description,
        route_selections=dict(payload.route_selections or {}),
        is_default=bool(payload.is_default),
        is_active=bool(payload.is_active),
    )
    if record.is_default:
        await clear_default_binding_set(db, user_id)
    db.add(record)
    try:
        await db.flush()
        await db.refresh(record)
        return record
    except IntegrityError as exc:
        if "uq_world_binding_sets_user_name" in str(exc):
            raise ValueError(f"binding set '{payload.name}' already exists") from exc
        raise


async def get_binding_sets(db: AsyncSession, user_id: UUID, *, active_only: bool = False) -> list[WorldBindingSet]:
    stmt = select(WorldBindingSet).where(WorldBindingSet.user_id == user_id)
    if active_only:
        stmt = stmt.where(WorldBindingSet.is_active.is_(True))
    stmt = stmt.order_by(case((WorldBindingSet.is_default.is_(True), 0), else_=1), WorldBindingSet.name.asc())
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_binding_set(db: AsyncSession, user_id: UUID, binding_set: str | UUID) -> WorldBindingSet | None:
    stmt = select(WorldBindingSet).where(WorldBindingSet.user_id == user_id)
    binding_set_id = _coerce_uuid(binding_set)
    if binding_set_id is not None:
        stmt = stmt.where(WorldBindingSet.binding_set_id == binding_set_id)
    else:
        stmt = stmt.where(WorldBindingSet.name == normalize_binding_set_name(str(binding_set)))
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def update_binding_set(
    db: AsyncSession,
    user_id: UUID,
    binding_set: str | UUID,
    payload: WorldBindingSetUpdate,
) -> WorldBindingSet | None:
    record = await get_binding_set(db, user_id, binding_set)
    if record is None:
        return None
    data = payload.model_dump(exclude_unset=True)
    if data.get("is_default") is True:
        await clear_default_binding_set(db, user_id)
    for key, value in data.items():
        if key == "route_selections" and value is not None:
            setattr(record, key, dict(value))
        else:
            setattr(record, key, value)
    await db.flush()
    await db.refresh(record)
    return record


async def upsert_binding_set(db: AsyncSession, user_id: UUID, payload: WorldBindingSetCreate) -> WorldBindingSet:
    existing = await get_binding_set(db, user_id, payload.name)
    if existing is None:
        return await create_binding_set(db, user_id, payload)
    update_payload = WorldBindingSetUpdate(
        display_name=payload.display_name,
        description=payload.description,
        route_selections=payload.route_selections,
        is_default=payload.is_default,
        is_active=payload.is_active,
    )
    updated = await update_binding_set(db, user_id, existing.binding_set_id, update_payload)
    assert updated is not None
    return updated


async def delete_binding_set(db: AsyncSession, user_id: UUID, binding_set: str | UUID) -> bool:
    record = await get_binding_set(db, user_id, binding_set)
    if record is None:
        return False
    await db.delete(record)
    await db.flush()
    await clear_processor_activation(db, user_id, str(record.binding_set_id), record.name)
    return True


async def clear_default_binding_set(db: AsyncSession, user_id: UUID) -> None:
    await db.execute(
        update(WorldBindingSet)
        .where(and_(WorldBindingSet.user_id == user_id, WorldBindingSet.is_default.is_(True)))
        .values(is_default=False)
    )


async def activate_binding_set_for_processor(db: AsyncSession, user_id: UUID, processor_id: UUID, binding_set_id: UUID) -> dict[str, object] | None:
    result = await db.execute(
        select(ProcessorUnit).where(and_(ProcessorUnit.user_id == user_id, ProcessorUnit.processor_id == processor_id))
    )
    processor = result.scalar_one_or_none()
    if processor is None:
        return None
    config = dict(processor.config or {})
    world_cfg = dict(config.get("world") or {})
    world_cfg["active_binding_set_id"] = str(binding_set_id)
    config["world"] = world_cfg
    processor.config = config
    await db.flush()
    await db.refresh(processor)
    return {"processor_id": str(processor.processor_id), "world": world_cfg}


async def activate_binding_set_as_user_default(db: AsyncSession, user_id: UUID, binding_set_id: UUID) -> WorldBindingSet | None:
    result = await db.execute(
        select(WorldBindingSet).where(and_(WorldBindingSet.user_id == user_id, WorldBindingSet.binding_set_id == binding_set_id))
    )
    record = result.scalar_one_or_none()
    if record is None:
        return None
    await clear_default_binding_set(db, user_id)
    record.is_default = True
    await db.flush()
    await db.refresh(record)
    return record


async def clear_processor_activation(db: AsyncSession, user_id: UUID, binding_set_id: str, binding_set_name: str) -> None:
    result = await db.execute(select(ProcessorUnit).where(ProcessorUnit.user_id == user_id))
    processors = list(result.scalars().all())
    changed = False
    for processor in processors:
        config = dict(processor.config or {})
        world_cfg = dict(config.get("world") or {})
        current = str(world_cfg.get("active_binding_set_id") or "").strip()
        current_name = str(world_cfg.get("active_binding_set") or "").strip()
        if current == binding_set_id or current_name == binding_set_name:
            world_cfg.pop("active_binding_set_id", None)
            world_cfg.pop("active_binding_set", None)
            config["world"] = world_cfg
            processor.config = config
            changed = True
    if changed:
        await db.flush()
