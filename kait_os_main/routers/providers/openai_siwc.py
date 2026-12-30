"""Non-secret frontend surface for the Windows-local SIWC provider."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict

from kait_os_main.core.config import Config
from kait_os_main.services.oauth.flows.openai_siwc import SIWCError, availability, get_siwc_service
from kait_os_main.services.system.authn.runtime.security import get_current_active_user

router = APIRouter(prefix="/providers/openai_siwc")
NO_STORE = {"Cache-Control": "no-store"}


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: UUID | None = None
    enable_plan_usage: bool = False
    retry_attempt_id: UUID | None = None


def _failure(exc: SIWCError):
    status = {
        "account_not_found": 404, "attempt_not_found": 404,
        "authorization_busy": 409, "plan_usage_disabled": 409,
        "reauth_required": 409, "signed_out": 409,
        "saved_account_required": 422, "attempt_not_retryable": 409,
        "oss_edition_not_enabled": 503, "windows_loopback_client_required": 403,
        "credential_store_unavailable": 503,
    }.get(exc.code, 502)
    return HTTPException(status_code=status, detail=exc.public(), headers=NO_STORE)


def _owner(request: Request, response: Response, user=Depends(get_current_active_user)) -> UUID:
    response.headers.update(NO_STORE)
    authorities = {f"127.0.0.1:{Config.PORT}", f"localhost:{Config.PORT}"}
    authority = request.headers.get("host")
    origin = request.headers.get("origin")
    if (request.client is None or request.client.host not in {"127.0.0.1", "::1"}
            or authority not in authorities or (origin is not None and origin != f"http://{authority}")):
        raise HTTPException(403, {"code": "local_same_origin_required"}, headers=NO_STORE)
    return UUID(str(user.user_id))


@router.get("/status")
async def status(owner: UUID = Depends(_owner)):
    blocked = availability()
    if blocked:
        return {"available": False, "reason": blocked, "accounts": []}
    try:
        return {"available": True, "reason": None, "accounts": get_siwc_service().accounts(owner)}
    except SIWCError as exc:
        return {"available": False, "reason": exc.code, "accounts": []}


@router.post("/oauth/start")
async def start(payload: StartRequest, owner: UUID = Depends(_owner)):
    try:
        return await get_siwc_service().start(owner, payload.account_id, enable_plan_usage=payload.enable_plan_usage,
                                              retry_attempt_id=payload.retry_attempt_id)
    except SIWCError as exc:
        raise _failure(exc) from None


@router.get("/oauth/attempts/{attempt_id}")
async def attempt_status(attempt_id: UUID, owner: UUID = Depends(_owner)):
    try:
        return get_siwc_service().status(owner, attempt_id)
    except SIWCError as exc:
        raise _failure(exc) from None


@router.post("/oauth/attempts/{attempt_id}/cancel")
async def cancel(attempt_id: UUID, owner: UUID = Depends(_owner)):
    try:
        return get_siwc_service().cancel(owner, attempt_id)
    except SIWCError as exc:
        raise _failure(exc) from None


@router.get("/accounts/{account_id}/models")
async def models(account_id: UUID, owner: UUID = Depends(_owner)):
    try:
        return {"account_id": str(account_id), "models": await get_siwc_service().models(owner, account_id)}
    except SIWCError as exc:
        raise _failure(exc) from None


@router.post("/accounts/{account_id}/sign-out")
async def sign_out(account_id: UUID, owner: UUID = Depends(_owner)):
    try:
        return await get_siwc_service().sign_out(owner, account_id)
    except SIWCError as exc:
        raise _failure(exc) from None
