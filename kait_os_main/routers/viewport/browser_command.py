"""Authenticated exact-owner endpoint for one whole browser command."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from kait_os_main.core.viewport.manager import (
    RemoteViewportOwnerRoutingError,
    resolve_local_viewport_owner_routing_metadata,
)
from kait_os_main.services.browser.command_owner import (
    BrowserCommandEnvelopeError,
    BrowserCommandOwnerError,
    build_owner_command_context,
    parse_browser_command_envelope,
    verify_browser_command_token,
)
from kait_os_main.services.browser.login_control import PROTECTED_LOGIN_PATH

router = APIRouter(prefix="/viewport")
PayloadDict = dict[str, object]


class BrowserCommandRequestModel(BaseModel):
    contract_version: int | None = None
    command: PayloadDict = Field(default_factory=dict)
    extra_params: PayloadDict = Field(default_factory=dict)
    context: PayloadDict = Field(default_factory=dict)
    config: PayloadDict | None = None
    upload_sources: list[str] = Field(default_factory=list, max_length=100)
    login_slot: list[object] | None = Field(default=None, max_length=7)


def get_browser_command_executor():
    from kait_os_main.tools.handlers.browser.manager import browser

    return browser


@router.post("/browser-command", include_in_schema=False)
async def execute_browser_command(
    http_request: Request,
    request: BrowserCommandRequestModel,
) -> dict[str, object]:
    try:
        command_request = parse_browser_command_envelope(request.model_dump())
    except BrowserCommandEnvelopeError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error_code": exc.error_code, "message": str(exc)},
        ) from exc

    local_owner_instance_id: str | None = None
    try:
        local_route = resolve_local_viewport_owner_routing_metadata()
        local_owner_instance_id = local_route.runtime_instance_id
        await verify_browser_command_token(
            headers=http_request.headers,
            request=command_request,
            local_runtime_instance_id=local_route.runtime_instance_id,
        )
    except RemoteViewportOwnerRoutingError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": exc.error_code,
                "message": "Local browser owner route is unavailable",
            },
        ) from exc
    except BrowserCommandOwnerError as exc:
        status_code = 421 if exc.error_code == "browser_command_token_audience_mismatch" else 403
        if exc.error_code in {
            "browser_command_owner_credential_unconfigured",
            "browser_command_replay_store_unavailable",
        }:
            status_code = 503
        detail_payload: dict[str, object] = {
            "error_code": exc.error_code,
            "message": str(exc),
            **({"detail": exc.detail} if exc.detail else {}),
        }
        if status_code == 421 and local_owner_instance_id:
            # The caller's owner identity is stale (an API restart while a worker
            # process kept its launch env). Advertise who we are so the caller can
            # re-target the next attempt instead of failing forever.
            detail_payload["owner_runtime_instance_id"] = local_owner_instance_id
        raise HTTPException(status_code=status_code, detail=detail_payload) from exc

    execute_command = get_browser_command_executor()
    from kait_os_main.services.browser.login_control import verified_browser_owner_slot

    with verified_browser_owner_slot(command_request.login_slot):
        result = await execute_command(
            **command_request.command,
            **command_request.extra_params,
            _context=build_owner_command_context(command_request),
        )
    return {"ok": True, "result": result}


__all__ = ["BrowserCommandRequestModel", "execute_browser_command", "router"]


# Intentionally not a generic browser command or a Studio-visible action.
@router.post(PROTECTED_LOGIN_PATH, include_in_schema=False)
async def protected_browser_login(http_request: Request):
    from kait_os_main.services.browser.login_owner_ingress import handle_protected_browser_login

    return await handle_protected_browser_login(http_request)
