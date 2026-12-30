from __future__ import annotations

import logging
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.services.tools.tool_app_bridge import execute_tool_app_bridge
from kait_os_main.services.tools.tool_app_state import tool_app_state_service


async def execute_app_bridge(
    *,
    payload: Any,
    current_user: Any,
    db: AsyncSession,
) -> Any:
    return await execute_tool_app_bridge(payload=payload, current_user=current_user, db=db)


async def load_app_state(
    *,
    user_id: str,
    tool_name: str,
    key: str,
    namespace: str | None,
    logger: logging.Logger,
    app_label: str,
) -> dict[str, Any]:
    try:
        return await tool_app_state_service.get_state(
            user_id=user_id,
            tool_name=tool_name,
            key=key,
            namespace=namespace,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Failed to load %s state: %s", app_label, exc)
        raise HTTPException(status_code=500, detail=f"Failed to load {app_label} state") from exc


async def save_app_state(
    *,
    user_id: str,
    tool_name: str,
    key: str,
    namespace: str | None,
    value: Any,
    logger: logging.Logger,
    app_label: str,
) -> dict[str, Any]:
    try:
        return await tool_app_state_service.set_state(
            user_id=user_id,
            tool_name=tool_name,
            key=key,
            namespace=namespace,
            value=value,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Failed to save %s state: %s", app_label, exc)
        raise HTTPException(status_code=500, detail=f"Failed to save {app_label} state") from exc


async def remove_app_state(
    *,
    user_id: str,
    tool_name: str,
    key: str,
    namespace: str | None,
    logger: logging.Logger,
    app_label: str,
) -> dict[str, Any]:
    try:
        return await tool_app_state_service.delete_state(
            user_id=user_id,
            tool_name=tool_name,
            key=key,
            namespace=namespace,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Failed to delete %s state: %s", app_label, exc)
        raise HTTPException(status_code=500, detail=f"Failed to delete {app_label} state") from exc
