"""Single MCP connector tool reconcile helper."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kait_os_main.core.mcp import normalize_mcp_server_config
from kait_os_main.services.connector_handlers.tool_reconcile import (
    SYNC_CONFLICT,
    classify_existing_tool,
    get_definition_hash,
)

from .tool_sync import build_registered_tool_update

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

    from kait_os_main.schemas.user_tools import UserToolCreate


async def reconcile_single_existing_tool(
    *,
    owner: Any,
    db: AsyncSession,
    user_id: UUID,
    connector_id: str,
    existing: Any,
    tool_payload: UserToolCreate,
    target_tool_info: dict[str, Any],
    template_server_config: dict[str, Any],
    crud_user_tools: Any,
) -> dict[str, Any]:
    classification = classify_existing_tool(
        existing=existing,
        connector_id=connector_id,
        desired_definition=tool_payload.definition,
    )
    if classification == SYNC_CONFLICT:
        return {
            "status": SYNC_CONFLICT,
            "tool_id": str(existing.tool_id),
            "definition_hash": get_definition_hash(tool_payload.definition),
        }

    resource_uri, visibility = owner._extract_mcp_app_metadata(target_tool_info)
    existing_def, desired_description, desired_output_type, needs_update = build_registered_tool_update(
        existing=existing,
        connector_id=connector_id,
        normalized_server_config=normalize_mcp_server_config(template_server_config),
        tool_info=target_tool_info,
        tool_payload=tool_payload,
        resource_uri=resource_uri,
        visibility=visibility,
    )
    if not needs_update:
        return {
            "status": "already_registered",
            "tool_id": str(existing.tool_id),
            "definition_hash": get_definition_hash(existing.definition),
        }

    from kait_os_main.schemas.user_tools import UserToolUpdate

    await crud_user_tools.update_user_tool(
        db,
        user_id,
        existing.tool_id,
        UserToolUpdate(
            definition=existing_def,
            description=desired_description,
            output_type=desired_output_type,
        ),
    )
    return {
        "status": "updated",
        "tool_id": str(existing.tool_id),
        "definition_hash": get_definition_hash(existing_def),
    }
