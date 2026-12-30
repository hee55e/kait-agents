from __future__ import annotations

from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.custom_template import CustomTemplate
from kait_os_main.schemas.template_catalog import CustomTemplateCreate, CustomTemplateUpdate


async def create_custom_template(
    db: AsyncSession,
    user_id: UUID,
    template_data: CustomTemplateCreate,
) -> CustomTemplate:
    payload = template_data.model_dump()
    template = CustomTemplate(
        user_id=user_id,
        family=payload["family"],
        slug=payload["slug"],
        name=payload["name"],
        description=payload.get("description"),
        category=payload.get("category") or "general",
        tags=payload.get("tags") or [],
        status=payload.get("status") or "active",
        payload_schema_version=payload.get("payload_schema_version") or 1,
        payload=payload.get("payload") or {},
        source_kind=payload.get("source_kind"),
        source_ref=payload.get("source_ref"),
    )
    db.add(template)
    try:
        await db.flush()
        await db.refresh(template)
        return template
    except IntegrityError as exc:
        if "uq_custom_templates_user_family_slug" in str(exc):
            raise ValueError(
                f"Custom template with family='{template.family}' and slug='{template.slug}' already exists"
            )
        raise


async def list_custom_templates(
    db: AsyncSession,
    user_id: UUID,
    family: str | None = None,
    status: str | None = "active",
) -> list[CustomTemplate]:
    query = select(CustomTemplate).where(CustomTemplate.user_id == user_id)
    if family:
        query = query.where(CustomTemplate.family == family)
    if status:
        query = query.where(CustomTemplate.status == status)
    query = query.order_by(CustomTemplate.updated_at.desc())
    result = await db.execute(query)
    return list(result.scalars().all())


async def get_custom_template(
    db: AsyncSession,
    user_id: UUID,
    template_id: UUID,
) -> CustomTemplate | None:
    query = select(CustomTemplate).where(
        and_(
            CustomTemplate.user_id == user_id,
            CustomTemplate.template_id == template_id,
        )
    )
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def update_custom_template(
    db: AsyncSession,
    user_id: UUID,
    template_id: UUID,
    template_update: CustomTemplateUpdate,
) -> CustomTemplate | None:
    template = await get_custom_template(db=db, user_id=user_id, template_id=template_id)
    if not template:
        return None

    update_data = template_update.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(template, field, value)

    try:
        await db.flush()
        await db.refresh(template)
        return template
    except IntegrityError as exc:
        if "uq_custom_templates_user_family_slug" in str(exc):
            raise ValueError(
                f"Custom template with family='{template.family}' and slug='{template.slug}' already exists"
            )
        raise


async def delete_custom_template(
    db: AsyncSession,
    user_id: UUID,
    template_id: UUID,
) -> bool:
    template = await get_custom_template(db=db, user_id=user_id, template_id=template_id)
    if not template:
        return False
    await db.delete(template)
    await db.flush()
    return True
