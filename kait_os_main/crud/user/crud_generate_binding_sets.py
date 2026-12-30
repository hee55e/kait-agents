from __future__ import annotations

from uuid import UUID

from sqlalchemy import and_, case, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.cognitive_architecture import ProcessorUnit
from kait_os_main.db_models.generate_binding_set import GenerateBindingSet
from kait_os_main.core.generate_direct.binding_sets import (
    build_binding_storage_payload,
    normalize_engine_env_key_refs_payload,
    normalize_engine_options_payload,
    normalize_slot_selections_payload,
)
from kait_os_main.schemas.generate_binding import GenerateBindingSetCreate, GenerateBindingSetUpdate, normalize_binding_set_name


async def create_binding_set(db: AsyncSession, user_id: UUID, payload: GenerateBindingSetCreate) -> GenerateBindingSet:
    record = GenerateBindingSet(
        user_id=user_id,
        name=normalize_binding_set_name(payload.name),
        display_name=payload.display_name,
        description=payload.description,
        slot_selections=build_binding_storage_payload(
            slot_selections=dict(payload.slot_selections or {}),
            engine_env_key_refs=dict(payload.engine_env_key_refs or {}),
            engine_options=dict(payload.engine_options or {}),
        ),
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
        if "uq_generate_binding_sets_user_name" in str(exc):
            raise ValueError(f"binding set '{payload.name}' already exists") from exc
        raise


async def get_binding_sets(db: AsyncSession, user_id: UUID, *, active_only: bool = False) -> list[GenerateBindingSet]:
    stmt = select(GenerateBindingSet).where(GenerateBindingSet.user_id == user_id)
    if active_only:
        stmt = stmt.where(GenerateBindingSet.is_active.is_(True))
    stmt = stmt.order_by(case((GenerateBindingSet.is_default.is_(True), 0), else_=1), GenerateBindingSet.name.asc())
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_binding_set(db: AsyncSession, user_id: UUID, binding_set: str | UUID) -> GenerateBindingSet | None:
    stmt = select(GenerateBindingSet).where(GenerateBindingSet.user_id == user_id)
    if isinstance(binding_set, UUID):
        stmt = stmt.where(GenerateBindingSet.binding_set_id == binding_set)
    else:
        stmt = stmt.where(GenerateBindingSet.name == normalize_binding_set_name(binding_set))
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def update_binding_set(
    db: AsyncSession,
    user_id: UUID,
    binding_set: str | UUID,
    payload: GenerateBindingSetUpdate,
) -> GenerateBindingSet | None:
    record = await get_binding_set(db, user_id, binding_set)
    if record is None:
        return None
    data = payload.model_dump(exclude_unset=True)
    if "slot_selections" in data or "engine_env_key_refs" in data or "engine_options" in data:
        existing_storage = record.slot_selections if isinstance(record.slot_selections, dict) else {}
        existing_slots, _ = normalize_slot_selections_payload(existing_storage)
        existing_refs = normalize_engine_env_key_refs_payload(existing_storage)
        existing_options = normalize_engine_options_payload(existing_storage)
        slot_selections = data.pop("slot_selections", None)
        engine_env_key_refs = data.pop("engine_env_key_refs", None)
        engine_options = data.pop("engine_options", None)
        record.slot_selections = build_binding_storage_payload(
            slot_selections=dict(slot_selections if slot_selections is not None else existing_slots),
            engine_env_key_refs=dict(engine_env_key_refs if engine_env_key_refs is not None else existing_refs),
            engine_options=dict(engine_options if engine_options is not None else existing_options),
        )
    if data.get("is_default") is True:
        await clear_default_binding_set(db, user_id)
    for key, value in data.items():
        setattr(record, key, value)
    await db.flush()
    await db.refresh(record)
    return record


async def upsert_binding_set(db: AsyncSession, user_id: UUID, payload: GenerateBindingSetCreate) -> GenerateBindingSet:
    existing = await get_binding_set(db, user_id, payload.name)
    if existing is None:
        return await create_binding_set(db, user_id, payload)
    update_data: dict[str, object] = {}
    fields_set = payload.model_fields_set
    for field in ("display_name", "description", "is_default", "is_active"):
        if field in fields_set:
            update_data[field] = getattr(payload, field)
    if payload.slot_selections is not None:
        update_data["slot_selections"] = payload.slot_selections
    if payload.engine_env_key_refs is not None:
        update_data["engine_env_key_refs"] = payload.engine_env_key_refs
    if payload.engine_options is not None:
        update_data["engine_options"] = payload.engine_options
    update_payload = GenerateBindingSetUpdate(**update_data)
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
        update(GenerateBindingSet)
        .where(and_(GenerateBindingSet.user_id == user_id, GenerateBindingSet.is_default.is_(True)))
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
    generate_cfg = dict(config.get("generate") or {})
    generate_cfg["active_binding_set_id"] = str(binding_set_id)
    config["generate"] = generate_cfg
    processor.config = config
    await db.flush()
    await db.refresh(processor)
    return {"processor_id": str(processor.processor_id), "generate": generate_cfg}


async def activate_binding_set_as_user_default(db: AsyncSession, user_id: UUID, binding_set_id: UUID) -> GenerateBindingSet | None:
    result = await db.execute(
        select(GenerateBindingSet).where(and_(GenerateBindingSet.user_id == user_id, GenerateBindingSet.binding_set_id == binding_set_id))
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
        generate_cfg = dict(config.get("generate") or {})
        current = str(generate_cfg.get("active_binding_set_id") or "").strip()
        current_name = str(generate_cfg.get("active_binding_set") or "").strip()
        if current == binding_set_id or current_name == binding_set_name:
            generate_cfg.pop("active_binding_set_id", None)
            generate_cfg.pop("active_binding_set", None)
            config["generate"] = generate_cfg
            processor.config = config
            changed = True
    if changed:
        await db.flush()
