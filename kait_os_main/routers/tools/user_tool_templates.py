# 파일명: routers/tools/user_tool_templates.py
# 사용자 도구 세트 템플릿 API 라우터

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.user import crud_user_tool_templates, crud_user_tools
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.user_tool_templates import (
    UserToolTemplate,
    UserToolTemplateCreate,
    UserToolTemplateList,
    UserToolTemplateResolveResult,
    UserToolTemplateUpdate,
)
from kait_os_main.services.system.authn import get_current_active_user
from kait_os_main.tools.tool_registry import get_all_tool_names
from kait_os_main.utils.logger import get_logger

logger = get_logger("routers.user_tool_templates")

router = APIRouter(prefix="/user/tool-templates", redirect_slashes=False)


def _is_missing_user_tool_templates_table_error(exc: Exception) -> bool:
    if not isinstance(exc, ProgrammingError):
        return False

    text = str(exc)
    lowered = text.lower()
    return (
        "user_tool_templates" in lowered
        and ("undefinedtable" in lowered or "does not exist" in lowered or "이름의 릴레이션(relation)이 없습니다" in lowered)
    )


def _collect_system_tool_names() -> set[str]:
    names: set[str] = set()
    try:
        names.update(get_all_tool_names())
    except Exception as exc:
        logger.warning("Failed to read system tool registry for template resolution: %s", exc)
    return names


@router.post("", response_model=UserToolTemplate)
@router.post("/", response_model=UserToolTemplate, include_in_schema=False)
async def create_user_tool_template(
    template_data: UserToolTemplateCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    try:
        template = await crud_user_tool_templates.create_user_tool_template(
            db=db,
            user_id=current_user.user_id,
            template_data=template_data,
        )
        await db.commit()
        return template
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        if _is_missing_user_tool_templates_table_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Database schema is outdated. Run alembic upgrade head (missing table: user_tool_templates).",
            )
        logger.error("Failed to create user tool template: %s", exc)
        raise HTTPException(status_code=500, detail="Failed to create tool template")


@router.get("", response_model=UserToolTemplateList)
@router.get("/", response_model=UserToolTemplateList, include_in_schema=False)
async def list_user_tool_templates(
    category: str | None = None,
    is_active: bool = True,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    try:
        templates = await crud_user_tool_templates.list_user_tool_templates(
            db=db,
            user_id=current_user.user_id,
            category=category,
            is_active=is_active,
        )
        return UserToolTemplateList(
            templates=[UserToolTemplate.model_validate(item) for item in templates],
            total=len(templates),
        )
    except Exception as exc:
        if _is_missing_user_tool_templates_table_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Database schema is outdated. Run alembic upgrade head (missing table: user_tool_templates).",
            )
        logger.error("Failed to list user tool templates: %s", exc)
        return UserToolTemplateList(templates=[], total=0)


@router.get("/{template_id}", response_model=UserToolTemplate)
async def get_user_tool_template(
    template_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    template = await crud_user_tool_templates.get_user_tool_template(
        db=db,
        user_id=current_user.user_id,
        template_id=template_id,
    )
    if not template:
        raise HTTPException(status_code=404, detail="Tool template not found")
    return template


@router.put("/{template_id}", response_model=UserToolTemplate)
async def update_user_tool_template(
    template_id: UUID,
    template_update: UserToolTemplateUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    try:
        template = await crud_user_tool_templates.update_user_tool_template(
            db=db,
            user_id=current_user.user_id,
            template_id=template_id,
            template_update=template_update,
        )
        if not template:
            raise HTTPException(status_code=404, detail="Tool template not found")
        await db.commit()
        return template
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        if _is_missing_user_tool_templates_table_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Database schema is outdated. Run alembic upgrade head (missing table: user_tool_templates).",
            )
        logger.error("Failed to update user tool template: %s", exc)
        raise HTTPException(status_code=500, detail="Failed to update tool template")


@router.delete("/{template_id}")
async def delete_user_tool_template(
    template_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    success = await crud_user_tool_templates.delete_user_tool_template(
        db=db,
        user_id=current_user.user_id,
        template_id=template_id,
    )
    if not success:
        raise HTTPException(status_code=404, detail="Tool template not found")
    await db.commit()
    return {"message": "Tool template deleted successfully"}


@router.post("/{template_id}/resolve", response_model=UserToolTemplateResolveResult)
async def resolve_user_tool_template(
    template_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    template = await crud_user_tool_templates.get_user_tool_template(
        db=db,
        user_id=current_user.user_id,
        template_id=template_id,
    )
    if not template:
        raise HTTPException(status_code=404, detail="Tool template not found")

    user_tools = await crud_user_tools.get_user_tools(
        db=db,
        user_id=current_user.user_id,
        is_active=True,
    )
    available_names = _collect_system_tool_names()
    available_names.update(tool.name for tool in user_tools if getattr(tool, "name", None))

    resolved: list[str] = []
    missing: list[str] = []
    for name in template.tool_names or []:
        if name in available_names:
            resolved.append(name)
        else:
            missing.append(name)

    return UserToolTemplateResolveResult(
        template_id=template.template_id,
        resolved_tool_names=resolved,
        missing_tool_names=missing,
        available_count=len(resolved),
        missing_count=len(missing),
    )
