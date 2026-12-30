from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.template_catalog import (
    CustomTemplateCreate,
    CustomTemplateRecord,
    CustomTemplateUpdate,
    TemplateCaptureAIStateRequest,
    TemplateCatalogEntry,
    TemplateCatalogListResponse,
    TemplateForkRequest,
    TemplateMaterializeRequest,
    TemplateMaterializeResponse,
    TemplatePromoteSystemRequest,
    TemplatePromoteSystemResponse,
    TemplateResolveRequest,
    TemplateResolveResponse,
)
from kait_os_main.services.system.authn import get_current_active_user
from kait_os_main.services.templates.template_catalog_service import TemplateCatalogService

router = APIRouter()


def _is_missing_custom_templates_table_error(exc: Exception) -> bool:
    if not isinstance(exc, ProgrammingError):
        return False

    text = str(exc)
    lowered = text.lower()
    return (
        "custom_templates" in lowered
        and ("undefinedtable" in lowered or "does not exist" in lowered or "이름의 릴레이션(relation)이 없습니다" in lowered)
    )


@router.get("", response_model=TemplateCatalogListResponse)
async def list_templates(
    scope: Literal["system", "custom", "all"] = Query(default="all"),
    family: str | None = Query(default=None),
    status: str | None = Query(default="active"),
    q: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    service = TemplateCatalogService(db=db, user_id=current_user.user_id)
    items = await service.list_templates(scope=scope, family=family, status=status, q=q)
    return TemplateCatalogListResponse(templates=items, total=len(items))


@router.get("/{template_id}", response_model=TemplateCatalogEntry)
async def get_template(
    template_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    service = TemplateCatalogService(db=db, user_id=current_user.user_id)
    item = await service.get_template(template_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Template not found")
    return item


@router.post("/resolve", response_model=TemplateResolveResponse)
async def resolve_template(
    request: TemplateResolveRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    service = TemplateCatalogService(db=db, user_id=current_user.user_id)
    try:
        return await service.resolve_template(
            template_id=request.template_id,
            target_type=request.target_type,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/ai-instances/{ai_instance_id}/capture", response_model=CustomTemplateRecord)
async def capture_ai_state_template(
    ai_instance_id: UUID,
    request: TemplateCaptureAIStateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    service = TemplateCatalogService(db=db, user_id=current_user.user_id)
    try:
        row = await service.capture_ai_state_template(ai_instance_id=ai_instance_id, request=request)
        await db.commit()
        return row
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        if _is_missing_custom_templates_table_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Database schema is outdated. Run alembic upgrade head (missing table: custom_templates).",
            )
        raise


@router.post("/custom", response_model=CustomTemplateRecord)
async def create_custom_template(
    template_data: CustomTemplateCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    service = TemplateCatalogService(db=db, user_id=current_user.user_id)
    try:
        row = await service.create_custom_template(template_data)
        await db.commit()
        return row
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        if _is_missing_custom_templates_table_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Database schema is outdated. Run alembic upgrade head (missing table: custom_templates).",
            )
        raise


@router.patch("/custom/{template_id}", response_model=CustomTemplateRecord)
async def update_custom_template(
    template_id: UUID,
    template_update: CustomTemplateUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    service = TemplateCatalogService(db=db, user_id=current_user.user_id)
    try:
        row = await service.update_custom_template(template_id, template_update)
        if row is None:
            raise HTTPException(status_code=404, detail="Custom template not found")
        await db.commit()
        return row
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        if _is_missing_custom_templates_table_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Database schema is outdated. Run alembic upgrade head (missing table: custom_templates).",
            )
        raise


@router.delete("/custom/{template_id}")
async def delete_custom_template(
    template_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    service = TemplateCatalogService(db=db, user_id=current_user.user_id)
    try:
        deleted = await service.delete_custom_template(template_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Custom template not found")
        await db.commit()
        return {"message": "Custom template deleted successfully"}
    except HTTPException:
        raise
    except Exception as exc:
        if _is_missing_custom_templates_table_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Database schema is outdated. Run alembic upgrade head (missing table: custom_templates).",
            )
        raise


@router.post("/{template_id}/promote-system", response_model=TemplatePromoteSystemResponse)
async def promote_template_to_system(
    template_id: str,
    request: TemplatePromoteSystemRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    if not bool(getattr(current_user, "is_admin", False)):
        raise HTTPException(status_code=403, detail="System template promotion requires admin privileges")
    service = TemplateCatalogService(db=db, user_id=current_user.user_id)
    try:
        return await service.promote_template_to_system(template_id=template_id, request=request)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/{template_id}/fork", response_model=CustomTemplateRecord)
async def fork_template(
    template_id: str,
    request: TemplateForkRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    service = TemplateCatalogService(db=db, user_id=current_user.user_id)
    try:
        row = await service.fork_template(template_id, request)
        await db.commit()
        return row
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        if _is_missing_custom_templates_table_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Database schema is outdated. Run alembic upgrade head (missing table: custom_templates).",
            )
        raise


@router.post("/materialize", response_model=TemplateMaterializeResponse)
async def materialize_template(
    request: TemplateMaterializeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    service = TemplateCatalogService(db=db, user_id=current_user.user_id)
    try:
        return await service.materialize_template(
            template_id=request.template_id,
            target_type=request.target_type,
            target_id=request.target_id,
            trigger_id=request.trigger_id,
            new_name=request.new_name,
            skip_existing=request.skip_existing,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
