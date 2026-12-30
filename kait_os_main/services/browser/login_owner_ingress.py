"""Authenticated ingress for the pinned protected credential recipient."""
from __future__ import annotations

import asyncio
import json
import secrets
from uuid import UUID

from fastapi import Request
from fastapi.responses import JSONResponse

from kait_os_main.core.config import Config
from kait_os_main.core.viewport.manager import (
    VIEWPORT_OWNER_INSTANCE_HEADER,
    resolve_local_viewport_owner_routing_metadata,
)
from kait_os_main.services.execution.browser_login_input import login_scope_is_current

from .first_party_login import FirstPartyLoginResult, PROTECTED_LOGIN_TRANSPORT_TIMEOUT_SECONDS, recipient_for_scope
from .login_challenge import LoginRecipientKind, LoginScope, get_login_challenges
from .login_control import call_local_desktop
from .owner_login import MAX_LOGIN_BODY, _envelope, read_bounded_json


def _response(body: dict | None = None, status: int = 200) -> JSONResponse:
    return JSONResponse(body or {"status": "aborted"}, status_code=status,
                        headers={"Cache-Control": "private, no-store"})


def _strict_pairs(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("Duplicate login field")
    return value


async def _authorized(scope: LoginScope, op: str) -> bool:
    if scope.detached and (op != "prepare" or scope.card_id is not None):
        from kait_os_main.services.execution.owner_login_offer import protected_offer_input_is_current

        return await protected_offer_input_is_current(scope)
    return await login_scope_is_current(scope.slot)


async def _current(store, scope: LoginScope, stage: str, op: str) -> bool:
    async with asyncio.timeout(2):
        return (await store.read(scope.challenge_id) == (scope, stage)
                and await _authorized(scope, op))


async def _call_recipient(op, scope, envelope=None, *, current=None):
    if scope.recipient_kind is LoginRecipientKind.DESKTOP:
        return await call_local_desktop(op, scope, envelope)
    recipient = recipient_for_scope(scope)
    if recipient is None:
        return {}  # Never switch transport for an issued attempt.
    if op == "abort":
        await recipient.abort(scope)
        return {}
    if op == "prepare":
        return {"prepared": await recipient.prepare(scope, current=current) is True}
    if op == "key":
        return {"public_key_spki": await recipient.public_key(scope, current=current)}
    if op == "submit" and envelope is not None:
        verdict = await recipient.submit(scope, envelope, current=current)
        if verdict is FirstPartyLoginResult.VAULT_SAVED and scope.vault_only:
            from kait_os_main.services.execution.owner_login_offer import committed_save_card_attempt, offer_saved_wake

            if offer := await committed_save_card_attempt(scope):
                # Outside the vault transaction and after the recipient discarded plaintext.
                # Observer recovery owns any lost wake; it may not downgrade a committed save.
                try:
                    async with asyncio.timeout(2):
                        await offer_saved_wake(offer)
                except Exception:
                    pass
                return {"status": "saved"}
        if verdict is FirstPartyLoginResult.VERIFIED_TRANSITION and not scope.vault_only:
            return {"status": "verified"}
        if verdict is FirstPartyLoginResult.RETRY:
            return {"status": "retry"}
    return {}


async def _dispatch(store, scope, stage, op, envelope):
    # Monitor the same shared fence during a protected recipient request. Never
    # keep the execution row locked across I/O: stop and lease renew must progress.
    async def current():
        return await _current(store, scope, stage, op)

    task = asyncio.create_task(_call_recipient(op, scope, envelope, current=current))
    done = False
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=0.35)
            if not await current():
                return {}
        if not await current():
            return {}
        result = task.result()
        done = True
        return result
    finally:
        if not done:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            # Revoke even when ARQ died and cannot deliver its own cleanup.
            async with asyncio.timeout(2):
                try:
                    await _call_recipient("abort", scope)
                except Exception:
                    pass


async def handle_protected_browser_login(request: Request) -> JSONResponse:
    shared_key = str(Config.SECRET_KEY or "")
    supplied = request.headers.get("X-KAIT-Internal-Key", "")
    if (not shared_key or not supplied or not secrets.compare_digest(supplied.encode(), shared_key.encode())
            or request.headers.get("X-KAIT-Viewport-Proxy-Hop") != "1"):
        return _response(status=403)
    try:
        audience = resolve_local_viewport_owner_routing_metadata().runtime_instance_id
        if request.headers.get(VIEWPORT_OWNER_INSTANCE_HEADER) != audience:
            return _response(status=421)
        raw = await read_bounded_json(request, MAX_LOGIN_BODY + 4096)
        if raw is None:
            return _response()
        try:
            body = json.loads(raw, object_pairs_hook=_strict_pairs)
            op = body["op"]
            # ``credential_id`` is an optional address, not a required field: a single
            # saved account is filled without naming it. Requiring it here rejected every
            # unnamed fill as a malformed body, which surfaced only as "aborted".
            allowed = {"op", "binding"}
            if op == "submit":
                allowed |= {"envelope"}
            elif op == "observe_saved":
                allowed |= {"target"}
            elif op == "fill_saved":
                allowed |= {"credential_id"}
            if not {"op", "binding"} <= set(body) or not set(body) <= allowed or op not in ("prepare", "key", "submit", "abort", "fill_saved", "observe_saved"):
                return _response()
            scope = LoginScope.decode(body["binding"])
            if scope.transport_audience != audience:
                return _response(status=421)
            envelope = _envelope(bytearray(json.dumps(body["envelope"]), "utf8")) if op == "submit" else None
            if op == "submit" and envelope is None:
                return _response()
        finally:
            raw.clear()

        async with asyncio.timeout(PROTECTED_LOGIN_TRANSPORT_TIMEOUT_SECONDS):
            if op in ("fill_saved", "observe_saved"):
                if scope.detached or scope.recipient_kind is not LoginRecipientKind.DESKTOP:
                    return _response()
                from .login_credential_fill import fill_saved_login, observe_saved_login

                if op == "observe_saved":
                    target = body["target"]
                    # A runtime that publishes no target generation is identified by its
                    # target alone; the generation is optional, not required.
                    if (type(target) is not dict
                            or not {"session_id", "target_id"} <= set(target)
                            or not set(target) <= {"session_id", "target_id", "target_generation"}
                            or any(type(target[k]) is not str or not 0 < len(target[k]) <= 256 for k in ("session_id", "target_id"))
                            or ("target_generation" in target and (
                                type(target["target_generation"]) is not int
                                or not 0 < target["target_generation"] <= 2**53 - 1))):
                        return _response()
                    return _response({"status": await observe_saved_login(origin=scope.origin, slot=scope.slot, target=target)})
                target = {}
                credential_id = None
                if "credential_id" in body:
                    raw_id = body["credential_id"]
                    if type(raw_id) is not str or not 0 < len(raw_id) <= 36:
                        return _response()
                    try:
                        credential_id = UUID(raw_id)
                    except ValueError:
                        return _response()
                status = await fill_saved_login(origin=scope.origin, slot=scope.slot,
                                                submission=target, credential_id=credential_id)
                return _response({"status": status, **({"target": target} if target else {})})
            store = get_login_challenges()
            record = await store.read(scope.challenge_id)
            if op == "abort":
                if record is None or record == (scope, "aborted"):
                    await _call_recipient("abort", scope)
                return _response()
            before, stage = {"prepare": ("preparing", "arming"), "submit": ("claimed", "dispatching"),
                             "key": ("pending", "pending")}[op]
            if record != (scope, before) or not await _authorized(scope, op):
                return _response()
            if before != stage and not await store.transition(scope, stage, before):
                return _response()
            if not await _current(store, scope, stage, op):
                return _response()
            if op == "submit" and scope.vault_only:
                # The atomic saver serializes with cancellation and rechecks this
                # attempt before the write. After commit, pending is no longer true.
                async def current():
                    return await _current(store, scope, stage, op)

                result = await _call_recipient(op, scope, envelope, current=current)
            else:
                result = await _dispatch(store, scope, stage, op, envelope)
            if op == "prepare" and result == {"prepared": True}:
                return _response({"prepared": True})
            if op == "key":
                key = result.get("public_key_spki")
                if type(key) is str and 0 < len(key) <= 512:
                    return _response({"public_key_spki": key})
            if op == "submit" and result.get("status") in ("retry", "verified", "saved"):
                return _response({"status": result["status"]})
    except Exception:
        # Neither parse/network errors nor rejected payloads may reach logs or validation UX.
        pass
    return _response()
