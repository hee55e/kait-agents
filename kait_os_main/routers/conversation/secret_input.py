"""Authenticated Owner-only ingress for one-shot secret cards.

The value travels browser -> here and nowhere else. This route never accepts a plaintext
secret: the body is a sealed envelope opened once against a per-offer key, so a request
captured in a proxy or replayed later has nothing readable in it.

This is not the browser-auth route, because the two write to different things: that one drives a
site session, this one writes one value to a named Owner destination and keeps no card. It does
carry the same turn anchor, and for the same reason — the write is made on behalf of one turn, so
an offer minted outside a turn must not exist. The anchor is checked against the execution's owner
here, which is what makes the claim "this turn" rather than "whoever holds this token".
"""
from __future__ import annotations

import asyncio
import json
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.execution.turn_anchor import TurnAnchor
from kait_os_main.crud.execution.crud_execution_state import get_execution_state_for_user
from kait_os_main.db_models.database import get_db
from kait_os_main.services.system import secret_delivery
from kait_os_main.services.system.authn import get_current_user_short_from_token

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_SUBMIT_BODY = 16384
MAX_OFFER_BODY = 1024
_HEADERS = {"Cache-Control": "private, no-store"}


def _result(status: str, *, http_status: int = 200) -> JSONResponse:
    return JSONResponse({"status": status}, status_code=http_status, headers=_HEADERS)


async def _owner(request: Request) -> UUID | JSONResponse:
    """Studio's active-user JWT only. No API keys, query tokens or ASK capabilities."""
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
    return UUID(str(user.user_id))


async def _bounded_json(request: Request, limit: int) -> dict | None:
    """Read a small JSON body without letting FastAPI reflect it in a validation error."""
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        return None
    if request.headers.get("content-encoding", "identity").lower() != "identity":
        return None
    body = bytearray()
    try:
        async for part in request.stream():
            if len(part) + len(body) > limit:
                return None
            body.extend(part)
        payload = json.loads(body)
        return payload if type(payload) is dict else None
    except Exception:
        return None
    finally:
        body.clear()


@router.post("/secret/offers")
async def create_secret_offer(request: Request, db: AsyncSession = Depends(get_db)) -> JSONResponse:
    """Mint one sealing key for one card, anchored to one owned turn.

    The private half never leaves this process. The anchor is verified against the execution's
    owner before a key exists, so an unowned or unknown execution cannot mint one at all.
    """
    owner = await _owner(request)
    if isinstance(owner, JSONResponse):
        return owner
    payload = await _bounded_json(request, MAX_OFFER_BODY)
    if payload is None or payload.keys() != {"execution_id", "turn_id"}:
        return _result("aborted", http_status=400)
    anchor = TurnAnchor.parse(payload["execution_id"], payload["turn_id"])
    if anchor is None:
        return _result("aborted", http_status=400)
    state = await get_execution_state_for_user(db, anchor.execution_id, owner)
    if state is None:
        return _result("aborted", http_status=404)
    offer = await secret_delivery.issue_offer(owner, anchor)
    if offer is None:
        return _result("aborted", http_status=503)
    return JSONResponse(offer, headers=_HEADERS)


@router.post("/secret/offers/{key_id}/submit")
async def submit_secret(
    key_id: str, request: Request, db: AsyncSession = Depends(get_db)
) -> JSONResponse:
    """Open one sealed value and write it to its declared destination."""
    owner = await _owner(request)
    if isinstance(owner, JSONResponse):
        return owner
    payload = await _bounded_json(request, MAX_SUBMIT_BODY)
    if payload is None or payload.keys() != {"destination", "envelope", "label", "anchor"}:
        return _result("aborted")
    presented = payload["anchor"]
    if type(presented) is not dict or presented.keys() != {"execution_id", "turn_id"}:
        return _result("aborted")
    anchor = TurnAnchor.parse(presented["execution_id"], presented["turn_id"])
    if anchor is None:
        return _result("aborted")
    label = payload["label"]
    if label is not None and (type(label) is not str or len(label) > 200):
        return _result("aborted")
    try:
        status = await secret_delivery.deliver(
            key_id=key_id,
            destination=payload["destination"],
            envelope=payload["envelope"],
            user_id=owner,
            db=db,
            anchor=anchor,
            label=label,
        )
        destination = payload["destination"]
    finally:
        payload.clear()
    if status == "stored":
        # The value is committed at this point (the writer commits its own row), so steering can
        # never be mistaken for the thing that made the write succeed. A stored value is not a
        # finished turn: the card exists so the assistant can act on a value it never saw, and the
        # Owner's press means "continue with this". This is the same server-side steering the login
        # card performs after a vault save — nothing types a message into the transcript on the
        # Owner's behalf. A continuation that cannot be admitted leaves the stored verdict intact.
        from kait_os_main.services.system.secret_delivery_steering import steer_stored_secret

        try:
            async with asyncio.timeout(5):
                await steer_stored_secret(
                    owner_id=owner,
                    execution_id=anchor.execution_id,
                    key_id=key_id,
                    destination=destination,
                )
        except Exception as exc:
            logger.warning("Secret delivery steering will be reconciled (%s)", type(exc).__name__)
    return _result(status)
