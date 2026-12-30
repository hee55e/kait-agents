from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.context_filter import ContextFilter as ContextFilterModel


async def ensure_system_context_filters(
    db: AsyncSession,
    *,
    available_filters: dict[str, dict[str, Any]],
) -> dict[str, int]:
    """
    Ensure system (user_id=None) context filters exist in the database.

    Client-local SQLite runs start from an empty DB, but many flows assume the
    base system filters are present (e.g., default perception_pipeline).
    """

    if not available_filters:
        return {"created": 0, "skipped": 0}

    result = await db.execute(select(ContextFilterModel.name).where(ContextFilterModel.user_id.is_(None)))
    existing_names = {row[0] for row in result.all() if row and row[0]}

    created = 0
    skipped = 0

    for manifest in available_filters.values():
        filter_type = manifest.get("filter_type")
        name = manifest.get("name") or filter_type
        if not filter_type or not name:
            continue

        if name in existing_names:
            skipped += 1
            continue

        record = ContextFilterModel(
            user_id=None,
            name=name,
            description=manifest.get("description", "") or "",
            filter_type=filter_type,
            config=manifest.get("config", {}) or {},
        )
        db.add(record)
        existing_names.add(name)
        created += 1

    if created:
        await db.commit()

    return {"created": created, "skipped": skipped}


async def seed_filters_programmatically(
    db: AsyncSession,
    available_filters: dict[str, dict[str, Any]],
) -> dict[str, int]:
    """
    Seed system filters from manifests and remove duplicate system entries.
    """
    if not available_filters:
        return {"created_count": 0, "skipped_count": 0, "cleaned_count": 0}

    try:
        result = await db.execute(select(ContextFilterModel.name))
        existing_names = {row[0] for row in result.all() if row and row[0]}

        created_count = 0
        skipped_count = 0

        for manifest in available_filters.values():
            filter_type = manifest.get("filter_type")
            name = manifest.get("name") or filter_type
            if not filter_type or not name:
                continue

            if name in existing_names:
                skipped_count += 1
                continue

            record = ContextFilterModel(
                user_id=None,
                name=name,
                description=manifest.get("description", "") or "",
                filter_type=filter_type,
                config=manifest.get("config", {}) or {},
            )
            db.add(record)
            existing_names.add(name)
            created_count += 1

        if created_count:
            await db.flush()

        cleaned_count = await _cleanup_duplicate_system_filters(db, available_filters)

        if created_count or cleaned_count:
            await db.commit()

        return {
            "created_count": created_count,
            "skipped_count": skipped_count,
            "cleaned_count": cleaned_count,
        }
    except Exception:
        await db.rollback()
        raise


async def cleanup_obsolete_filters(
    db: AsyncSession,
    available_filters: dict[str, dict[str, Any]],
) -> dict[str, object]:
    """
    Remove system filters that no longer exist in manifests.
    """
    if not available_filters:
        return {"deleted_count": 0, "deleted_names": []}

    valid_types = {
        manifest.get("filter_type") for manifest in available_filters.values() if manifest.get("filter_type")
    }
    if not valid_types:
        return {"deleted_count": 0, "deleted_names": []}

    try:
        result = await db.execute(select(ContextFilterModel).where(ContextFilterModel.user_id.is_(None)))
        system_filters = result.scalars().all()

        deleted_names: list[str] = []
        for record in system_filters:
            if record.filter_type not in valid_types:
                await db.delete(record)
                deleted_names.append(record.name)

        deleted_count = len(deleted_names)
        if deleted_count:
            await db.commit()

        return {"deleted_count": deleted_count, "deleted_names": deleted_names}
    except Exception:
        await db.rollback()
        raise


async def _cleanup_duplicate_system_filters(
    db: AsyncSession,
    available_filters: dict[str, dict[str, Any]],
) -> int:
    filter_types = {
        manifest.get("filter_type") for manifest in available_filters.values() if manifest.get("filter_type")
    }
    if not filter_types:
        return 0

    result = await db.execute(
        select(ContextFilterModel).where(
            ContextFilterModel.user_id.is_(None),
            ContextFilterModel.filter_type.in_(filter_types),
        )
    )
    records = result.scalars().all()

    filters_by_type: dict[str, list[ContextFilterModel]] = {}
    for record in records:
        filters_by_type.setdefault(record.filter_type, []).append(record)

    cleaned_count = 0
    for filter_type, type_records in filters_by_type.items():
        if len(type_records) <= 1:
            continue

        manifest = available_filters.get(filter_type, {})
        preferred_name = manifest.get("name") or filter_type

        keep_record = next(
            (record for record in type_records if record.name == preferred_name),
            type_records[0],
        )

        for record in type_records:
            if record is keep_record:
                continue
            await db.delete(record)
            cleaned_count += 1

    if cleaned_count:
        await db.flush()

    return cleaned_count
