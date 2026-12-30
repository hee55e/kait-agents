"""User storage API router."""

from copy import deepcopy
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status

from kait_os_main.db_models.user import User
from kait_os_main.schemas.user_storage import (
    StoredToolListResponse,
    StoredToolSummary,
    ToolCreateRequest,
    ToolFileResponse,
    ToolUpdateRequest,
)
from kait_os_main.services.data.user_storage import user_storage_service
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter(prefix="/user/storage")


@router.get("/tools", response_model=StoredToolListResponse)
async def list_user_tools(current_user: User = Depends(get_current_active_user)) -> StoredToolListResponse:
    tools = await user_storage_service.load_user_tools(str(current_user.user_id))

    summaries = []
    for tool in tools:
        storage_meta = tool.get("_storage", {})
        modified_raw = storage_meta.get("modified")
        try:
            modified = datetime.fromisoformat(modified_raw) if modified_raw else datetime.utcnow()
        except ValueError:
            modified = datetime.utcnow()

        summaries.append(
            StoredToolSummary(
                namespace=tool.get("_namespace", tool.get("name", "")),
                name=tool.get("name", ""),
                category=storage_meta.get("category", "uncategorized"),
                description=tool.get("description"),
                modified=modified,
                metadata=tool.get("_metadata") or {},
            )
        )

    return StoredToolListResponse(tools=summaries)


@router.get("/tools/{category}/{tool_name}", response_model=ToolFileResponse)
async def get_tool_file(
    category: str, tool_name: str, current_user: User = Depends(get_current_active_user)
) -> ToolFileResponse:
    try:
        payload = await user_storage_service.load_tool_file(str(current_user.user_id), category, tool_name)
        return ToolFileResponse(**payload)
    except FileNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tool not found")


@router.post("/tools", status_code=status.HTTP_201_CREATED)
async def create_tool(request: ToolCreateRequest, current_user: User = Depends(get_current_active_user)) -> dict:
    result = await user_storage_service.create_tool(
        str(current_user.user_id),
        category=request.category,
        tool_name=request.name,
        tool_data=deepcopy(request.definition),
    )
    return result


@router.put("/tools/{category}/{tool_name}")
async def update_tool(
    category: str, tool_name: str, request: ToolUpdateRequest, current_user: User = Depends(get_current_active_user)
) -> dict:
    result = await user_storage_service.create_tool(
        str(current_user.user_id),
        category=category,
        tool_name=tool_name,
        tool_data=deepcopy(request.definition),
    )
    return result


@router.delete("/tools/{category}/{tool_name}")
async def delete_tool(category: str, tool_name: str, current_user: User = Depends(get_current_active_user)) -> dict:
    result = await user_storage_service.delete_tool(str(current_user.user_id), category, tool_name)
    if result.get("status") == "not_found":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tool not found")
    return result


@router.post("/tools/export")
async def export_tools(category: str | None = None, current_user: User = Depends(get_current_active_user)) -> dict:
    return await user_storage_service.export_tools(str(current_user.user_id), category)


@router.post("/tools/import")
async def import_tools(import_data: dict, current_user: User = Depends(get_current_active_user)) -> dict:
    return await user_storage_service.import_tools(
        str(current_user.user_id),
        import_data=import_data,
    )


@router.get("/stats")
async def get_storage_stats(current_user: User = Depends(get_current_active_user)) -> dict:
    return await user_storage_service.get_storage_stats(str(current_user.user_id))
