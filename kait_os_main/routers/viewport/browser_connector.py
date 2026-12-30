"""The owner's browser connector: approve once, then manage the pairings (Studio's user_chrome row).

Endpoints (prefix ``/viewport/browser/connector``; the signed-in account only):

- ``POST /pair`` - Studio's [연결]: open the connector's approval page (a code and one [Allow], no
  tab list) in the owner's Chrome or Edge and return at once with the code the owner compares.
  No test session is opened afterwards: the pairing is the whole consent, and the AI's later use
  asks nothing (the old [연결해 보기] asked twice).
- ``GET /pairings/{pairing_id}`` - Studio's poll. ``approved`` only after the extension proved the
  key and answered the welcome.
- ``GET /trusts`` - the account's pairings with their honest connection state (the same block as
  the ``user_chrome`` availability row).
- ``DELETE /trusts/{trust_id}`` - [연결 해제]: effective at once in KAIT; the answer says whether the
  browser confirmed it (``delivered_to_browser``) and how many sessions ended.
- ``POST /trusts/{trust_id}/default`` - [기본으로]: the browser an AI session uses when it names none.
- ``POST /trusts/{trust_id}/resume`` - [다시 연결]: when the reconnect helper is missing or broken,
  open the no-approval reconnect page (no ticket, no secret) at that pairing's extension and profile.

Owner-facing only. Nothing here carries a ticket, key, nonce, MAC or relay token: the approval
page's one-time ticket goes from the hub straight to the browser executable. Failures keep their
typed ``error_code``, ``recovery`` and ``side_effect_started`` (424 = the owner's action is needed,
503 = KAIT's own connector could not run).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict

from kait_os_main.routers.viewport.browser_runtimes import UserChromeConnectionInfo
from kait_os_main.routers.viewport.session import get_current_user_id
from kait_os_main.services.browser import user_chrome as user_chrome_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/viewport/browser/connector")

# Connector failures that are KAIT's own, not the owner's to fix.
_SERVER_SIDE_REASONS = frozenset({"hub_unavailable", "trust_store_unavailable"})


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BrowserPairRequest(_StrictModel):
    browser: Literal["chrome", "edge"] | None = None


class BrowserPairResponse(_StrictModel):
    pairing_id: str
    code: str
    browser: Literal["chrome", "edge"]
    browser_name: str
    browser_choice: str
    expires_at: datetime
    expires_in_s: int


class BrowserPairingStatusResponse(_StrictModel):
    pairing_id: str
    state: Literal["waiting", "claimed", "approved", "denied", "expired", "failed", "cancelled"]
    trust_id: str | None
    error_code: str | None
    browser: str


class BrowserTrustRevokeResponse(_StrictModel):
    revoked: bool
    delivered_to_browser: bool
    sessions_ended: int


class BrowserTrustDefaultResponse(_StrictModel):
    trust_id: str
    default: bool


class BrowserTrustResumeResponse(_StrictModel):
    trust_id: str
    opened: bool
    browser: Literal["chrome", "edge"]
    browser_name: str


def _connect_error(exc: user_chrome_service.UserChromeConnectError) -> HTTPException:
    reason = exc.recovery.get("reason") if isinstance(exc.recovery, dict) else None
    status = 503 if reason in _SERVER_SIDE_REASONS else 424
    return HTTPException(
        status_code=status,
        detail={
            "error_code": exc.error_code,
            "message": str(exc),
            "recovery": exc.recovery,
            "side_effect_started": exc.side_effect_started,
        },
    )


def _not_found(error_code: str, message: str) -> HTTPException:
    return HTTPException(status_code=404, detail={"error_code": error_code, "message": message})


@router.post("/pair", response_model=BrowserPairResponse)
async def pair_browser(
    request: BrowserPairRequest | None = None,
    user_id: UUID = Depends(get_current_user_id),
) -> BrowserPairResponse:
    """Open the approval page once; the owner compares ``code`` and presses [Allow] in the browser."""
    try:
        pairing = await user_chrome_service.start_browser_pairing(
            user_id=user_id, browser=(request.browser if request is not None else None)
        )
    except user_chrome_service.UserChromeConnectError as exc:
        raise _connect_error(exc) from exc
    return BrowserPairResponse(
        pairing_id=pairing.pairing_id,
        code=pairing.code,
        browser=pairing.browser,  # type: ignore[arg-type]
        browser_name=pairing.browser_name,
        browser_choice=pairing.browser_choice,
        expires_at=pairing.expires_at,
        expires_in_s=pairing.expires_in_s,
    )


@router.get("/pairings/{pairing_id}", response_model=BrowserPairingStatusResponse)
async def get_pairing_status(
    pairing_id: str,
    response: Response,
    user_id: UUID = Depends(get_current_user_id),
) -> BrowserPairingStatusResponse:
    status = user_chrome_service.browser_pairing_status(pairing_id, user_id=user_id)
    if status is None:
        raise _not_found("browser_pairing_not_found", "No pairing request with this id is open for this account.")
    response.headers["Cache-Control"] = "no-store"
    return BrowserPairingStatusResponse.model_validate(status)


@router.get("/trusts", response_model=UserChromeConnectionInfo)
async def list_browser_trusts(response: Response, user_id: UUID = Depends(get_current_user_id)) -> UserChromeConnectionInfo:
    """The account's paired browsers and whether each is connected right now."""
    try:
        block = await user_chrome_service.user_chrome_connection_status(user_id)
    except user_chrome_service.UserChromeConnectError as exc:
        raise _connect_error(exc) from exc
    response.headers["Cache-Control"] = "no-store"
    return UserChromeConnectionInfo.model_validate(block)


@router.delete("/trusts/{trust_id}", response_model=BrowserTrustRevokeResponse)
async def revoke_browser_trust(trust_id: str, user_id: UUID = Depends(get_current_user_id)) -> BrowserTrustRevokeResponse:
    try:
        result = await user_chrome_service.revoke_browser_trust(trust_id, user_id=user_id)
    except user_chrome_service.UserChromeConnectError as exc:
        raise _connect_error(exc) from exc
    except user_chrome_service.TrustStoreUnavailableError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error_code": "browser_user_chrome_unavailable", "message": "KAIT could not update its browser pairings", "recovery": {"reason": "trust_store_unavailable", "safe_retry": True}, "side_effect_started": False},
        ) from exc
    if not result.revoked:
        raise _not_found("browser_trust_not_found", "This account has no such browser pairing.")
    return BrowserTrustRevokeResponse(
        revoked=result.revoked, delivered_to_browser=result.delivered_to_browser, sessions_ended=result.sessions_ended
    )


@router.post("/trusts/{trust_id}/default", response_model=BrowserTrustDefaultResponse)
async def make_default_browser_trust(trust_id: str, user_id: UUID = Depends(get_current_user_id)) -> BrowserTrustDefaultResponse:
    try:
        changed = await user_chrome_service.set_default_browser_trust(trust_id, user_id=user_id)
    except user_chrome_service.UserChromeConnectError as exc:
        raise _connect_error(exc) from exc
    except user_chrome_service.TrustStoreUnavailableError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error_code": "browser_user_chrome_unavailable", "message": "KAIT could not update its browser pairings", "recovery": {"reason": "trust_store_unavailable", "safe_retry": True}, "side_effect_started": False},
        ) from exc
    if not changed:
        raise _not_found("browser_trust_not_found", "This account has no active browser pairing with this id.")
    return BrowserTrustDefaultResponse(trust_id=trust_id, default=True)


@router.post("/trusts/{trust_id}/resume", response_model=BrowserTrustResumeResponse)
async def resume_browser_trust(trust_id: str, user_id: UUID = Depends(get_current_user_id)) -> BrowserTrustResumeResponse:
    """[다시 연결]: the no-approval reconnect page, opened in that pairing's own browser profile."""
    try:
        resumed = await user_chrome_service.resume_browser_connection(trust_id, user_id=user_id)
    except user_chrome_service.UserChromeConnectError as exc:
        raise _connect_error(exc) from exc
    if resumed is None:
        raise _not_found("browser_trust_not_found", "This account has no active browser pairing with this id.")
    # "opened" is the page launch; whether the browser reconnected is GET /trusts (connected).
    return BrowserTrustResumeResponse(
        trust_id=resumed.trust_id,
        opened=True,
        browser=resumed.browser,  # type: ignore[arg-type]
        browser_name=resumed.browser_name,
    )
