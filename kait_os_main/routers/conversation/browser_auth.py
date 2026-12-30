"""Authenticated Owner-only browser auth ingress; never ASK or tool input."""
from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from kait_os_main.services.browser import owner_login
from kait_os_main.services.browser.owner_auth import LoginInputVerdict
from kait_os_main.services.system.authn import get_current_user_short_from_token

router = APIRouter()


def _result(status: LoginInputVerdict, *, http_status: int = 200) -> JSONResponse:
    return JSONResponse({"status": status}, status_code=http_status, headers={"Cache-Control": "private, no-store"})


async def _owner_scope(challenge_id: str, request: Request) -> tuple[UUID, str] | JSONResponse:
    # Studio's active-user JWT only. No API keys, query tokens or ASK capabilities.
    parts = request.headers.get("authorization", "").split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return _result("aborted", http_status=401)
    try:
        user = await get_current_user_short_from_token(parts[1])
    except HTTPException:
        return _result("aborted", http_status=401)
    except Exception:
        return _result("aborted", http_status=503)
    if not user.is_active:
        return _result("aborted", http_status=401)
    try:
        challenge = UUID(challenge_id)
    except ValueError:
        return _result("aborted")
    return challenge, str(user.user_id)


@router.post("/browser-auth/{challenge_id}/submit", include_in_schema=False)
async def reject_legacy_browser_auth_submission() -> JSONResponse:
    # Cached renderers must not reactivate the plaintext ingress. Do not read or
    # validate a request body, even for a previously issued challenge.
    return _result("aborted", http_status=410)


@router.get("/browser-auth/{challenge_id}/key")
async def get_browser_login_key(challenge_id: str, request: Request) -> JSONResponse:
    scope = await _owner_scope(challenge_id, request)
    if isinstance(scope, JSONResponse):
        return scope
    key = await owner_login.get_browser_owner_login().public_key(*scope)
    if key is None:
        return _result("aborted", http_status=404)
    return JSONResponse({"public_key_spki": key}, headers={"Cache-Control": "private, no-store"})


@router.post("/browser-auth/{challenge_id}/submit-login")
async def submit_browser_login(challenge_id: str, request: Request) -> JSONResponse:
    scope = await _owner_scope(challenge_id, request)
    if isinstance(scope, JSONResponse):
        return scope
    inbox = owner_login.get_browser_owner_login()
    envelope = await owner_login.read_bounded_json(request, owner_login.MAX_LOGIN_BODY)
    try:
        return _result(await inbox.submit(*scope, envelope))
    finally:
        if envelope is not None:
            envelope.clear()


@router.post("/browser-auth/offers/{session_id}/{execution_id}/{request_id}/{card_id}/attempt")
async def prepare_browser_login_attempt(session_id: UUID, execution_id: UUID, request_id: UUID,
                                        card_id: UUID, request: Request, origin: str) -> JSONResponse:
    scope = await _owner_scope(str(card_id), request)
    if isinstance(scope, JSONResponse):
        return scope
    attempt = await owner_login.get_browser_owner_login().prepare_save_attempt(
        user_id=UUID(scope[1]), session_id=session_id, execution_id=execution_id,
        request_id=request_id, card_id=card_id, origin=origin,
    )
    if attempt is None:
        return _result("aborted", http_status=404)
    return JSONResponse(attempt, headers={"Cache-Control": "private, no-store"})


@router.get("/browser-auth/offers/{session_id}")
async def list_browser_login_offers(session_id: UUID, request: Request, execution_id: UUID | None = None,
                                    request_id: UUID | None = None, turn_id: str | None = None,
                                    origin: str | None = None) -> JSONResponse:
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.services.execution.owner_login_offer import owner_cards

    scope = await _owner_scope(str(session_id), request)
    if isinstance(scope, JSONResponse):
        return scope
    async with AsyncSessionLocal() as db:
        cards = await owner_cards(db, user_id=UUID(scope[1]), session_id=session_id, execution_id=execution_id,
                                  request_id=request_id, turn_id=turn_id, origin=origin)
    return JSONResponse({"offers": cards}, headers={"Cache-Control": "private, no-store"})


@router.delete("/browser-auth/offers/{execution_id}/{request_id}")
async def cancel_browser_login_offer(execution_id: UUID, request_id: UUID, request: Request) -> JSONResponse:
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.services.execution.owner_login_offer import cancel_offer

    scope = await _owner_scope(str(request_id), request)
    if isinstance(scope, JSONResponse):
        return scope
    async with AsyncSessionLocal() as db:
        card = await cancel_offer(db, user_id=UUID(scope[1]), execution_id=execution_id, request_id=request_id)
    if card is None:
        return _result("aborted", http_status=404)
    return JSONResponse(card, headers={"Cache-Control": "private, no-store"})
