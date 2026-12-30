from __future__ import annotations

from typing import Any, Awaitable, Callable
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.user import get_connector_by_instance_id, get_user_tool_by_name
from kait_os_main.tools.tool_registry import get_utcp_manual

ManualResolver = Callable[[str], dict[str, Any] | None]
UserToolLoader = Callable[[AsyncSession, UUID, str], Awaitable[Any]]
ConnectorLoader = Callable[[AsyncSession, UUID, UUID], Awaitable[Any]]


def tool_authorization_http_error(
    *,
    status_code: int,
    code: str,
    message: str,
    **details: Any,
) -> HTTPException:
    payload: dict[str, Any] = {"code": code, "message": message}
    payload.update(details)
    return HTTPException(status_code=status_code, detail=payload)


async def resolve_authorization_manual(
    db: AsyncSession,
    *,
    user_id: UUID,
    tool_name: str,
    manual_resolver: Callable[..., dict[str, Any] | None] = get_utcp_manual,
    user_tool_loader: UserToolLoader = get_user_tool_by_name,
) -> dict[str, Any]:
    """Resolve one current canonical tool contract without exposing credentials."""

    canonical_tool = str(tool_name).strip().lower()
    manual = manual_resolver(canonical_tool, enforce_policy=False)
    if isinstance(manual, dict):
        return manual

    user_tool = await user_tool_loader(db, user_id, canonical_tool)
    if user_tool is not None and bool(getattr(user_tool, "is_active", False)):
        to_manual = getattr(user_tool, "to_utcp_manual", None)
        candidate = to_manual() if callable(to_manual) else getattr(user_tool, "definition", None)
        if isinstance(candidate, dict):
            return candidate

    raise tool_authorization_http_error(
        status_code=status.HTTP_404_NOT_FOUND,
        code="tool_authorization_tool_not_found",
        message="The selected tool is not available to the authenticated user.",
        tool_name=canonical_tool,
    )


def validate_authorization_action(
    *,
    manual: dict[str, Any],
    tool_name: str,
    action: str | None,
) -> None:
    if action is None:
        return

    metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
    action_contract = metadata.get("action_contract") if isinstance(metadata, dict) else None
    actions = action_contract.get("actions") if isinstance(action_contract, dict) else None
    if not isinstance(actions, dict) or action not in actions:
        raise tool_authorization_http_error(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="tool_authorization_action_not_supported",
            message="The selected action is not declared by the tool action contract.",
            tool_name=tool_name,
            action=action,
        )


async def validate_authorization_scope(
    db: AsyncSession,
    *,
    user_id: UUID,
    connector_instance_id: str | None,
    tool_name: str | None,
    action: str | None,
    connector_loader: ConnectorLoader = get_connector_by_instance_id,
    manual_resolver: Callable[..., dict[str, Any] | None] = get_utcp_manual,
    user_tool_loader: UserToolLoader = get_user_tool_by_name,
) -> None:
    """Validate selector ownership and the current canonical tool/action surface."""

    if connector_instance_id is not None:
        connector = await connector_loader(
            db,
            user_id,
            UUID(str(connector_instance_id)),
        )
        if connector is None:
            raise tool_authorization_http_error(
                status_code=status.HTTP_404_NOT_FOUND,
                code="tool_authorization_connector_not_found",
                message="The connector instance is not owned by the authenticated user.",
                connector_instance_id=str(connector_instance_id),
            )

    if tool_name is not None:
        canonical_tool = str(tool_name).strip().lower()
        canonical_action = str(action).strip().lower() if action is not None else None
        manual = await resolve_authorization_manual(
            db,
            user_id=user_id,
            tool_name=canonical_tool,
            manual_resolver=manual_resolver,
            user_tool_loader=user_tool_loader,
        )
        validate_authorization_action(
            manual=manual,
            tool_name=canonical_tool,
            action=canonical_action,
        )


async def validate_authorization_document_scopes(
    db: AsyncSession,
    *,
    user_id: UUID,
    document: dict[str, Any],
    connector_loader: ConnectorLoader = get_connector_by_instance_id,
    manual_resolver: Callable[..., dict[str, Any] | None] = get_utcp_manual,
    user_tool_loader: UserToolLoader = get_user_tool_by_name,
) -> None:
    for rule in document.get("rules", []):
        await validate_authorization_scope(
            db,
            user_id=user_id,
            connector_instance_id=rule.get("connector_instance_id"),
            tool_name=rule.get("tool_name"),
            action=rule.get("action"),
            connector_loader=connector_loader,
            manual_resolver=manual_resolver,
            user_tool_loader=user_tool_loader,
        )


__all__ = [
    "resolve_authorization_manual",
    "tool_authorization_http_error",
    "validate_authorization_action",
    "validate_authorization_document_scopes",
    "validate_authorization_scope",
]
