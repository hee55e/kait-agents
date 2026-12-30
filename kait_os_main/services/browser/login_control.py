"""Dedicated protected Desktop operation over the exact browser-owner route.

Only the viewport owner can read the Desktop sidecar credential. No Chromium
command, renderer bridge, arbitrary URL, retry, or owner rediscovery is used.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4
from urllib.parse import urlsplit

import httpx

from kait_os_main.core.viewport.manager import (
    build_viewport_owner_proxy_headers,
    resolve_viewport_control_plane_routing_metadata,
)

from kait_os_main.services.execution.process_identity import get_bound_execution_process_identity
from kait_os_main.services.execution.session_runnable_slot import (
    SessionRunnableSlotReceipt, get_bound_session_runnable_slot_receipt,
)

from .login_challenge import LoginRecipientKind, LoginScope
from .first_party_login import PROTECTED_LOGIN_TRANSPORT_TIMEOUT_SECONDS

_VERIFIED_OWNER_SLOT: ContextVar[SessionRunnableSlotReceipt | None] = ContextVar(
    "verified_browser_owner_login_slot", default=None,
)


@contextmanager
def verified_browser_owner_slot(slot: SessionRunnableSlotReceipt | None):
    # Only the authenticated browser command ingress sets this, after replay claim.
    token = _VERIFIED_OWNER_SLOT.set(slot)
    try:
        yield
    finally:
        _VERIFIED_OWNER_SLOT.reset(token)


def _principal_matches(slot: SessionRunnableSlotReceipt, scope) -> bool:
    owner, ai = str(slot.user_id), str(slot.ai_instance_id)
    return (scope.user_id == owner and scope.bound_ai_id == ai and scope.owner_profile_id in {owner, ai}
            and scope.browser_workspace_id == str(slot.session_id))


def local_browser_login_slot(scope) -> SessionRunnableSlotReceipt | None:
    slot = get_bound_session_runnable_slot_receipt()
    identity = get_bound_execution_process_identity()
    if (slot is not None and identity is not None and slot.lease_owner == identity.lease_owner
            and slot.process_generation == identity.process_generation and _principal_matches(slot, scope)):
        return slot
    return None


def protected_visible_slot(scope) -> SessionRunnableSlotReceipt | None:
    from .login_desktop_pipe import get_desktop_login_pipe

    if get_desktop_login_pipe() is None:
        return None
    slot = _VERIFIED_OWNER_SLOT.get() or local_browser_login_slot(scope)
    return slot if slot is not None and _principal_matches(slot, scope) else None


def protected_visible_browser_ids(slot: SessionRunnableSlotReceipt) -> set[str]:
    from kait_os_main.core.viewport.manager import get_viewport_manager
    from kait_os_main.services.browser.authority import BrowserAuthorityService

    return {
        BrowserAuthorityService.browser_session_id_for_runtime_session(session.session_id)
        for session in tuple(get_viewport_manager().sessions.values())
        if getattr(session, "_protected_login_creation_slot", None) == slot
    }


async def create_protected_visible_browser(slot: SessionRunnableSlotReceipt, scope) -> dict:
    from kait_os_main.core.viewport.manager import get_viewport_manager
    from kait_os_main.services.execution.browser_login_input import login_scope_is_current
    from .login_desktop_pipe import get_desktop_login_pipe

    denied = {"success": False, "error": {"error_code": "browser_login_slot_unavailable",
                                           "message": "Protected browser execution is no longer current"}}
    if protected_visible_slot(scope) != slot or not await login_scope_is_current(slot):
        return denied
    manager = get_viewport_manager()
    pipe = get_desktop_login_pipe()
    viewport_id = str(uuid4())
    result = await manager.create_session_with_receipt(
        slot_type="chromium_browser", session_id=viewport_id, user_id=slot.user_id,
        config={"viewport_id": viewport_id, "owner_profile_id": scope.owner_profile_id,
                "bound_ai_id": str(slot.ai_instance_id), "browser_workspace_id": str(slot.session_id)},
    )
    session = result.session
    if not result.created or session.viewport_id != viewport_id:
        return denied
    if (not await login_scope_is_current(slot) or get_desktop_login_pipe() is not pipe
            or manager.sessions.get(session.session_id) is not session):
        if manager.sessions.get(session.session_id) is session:
            await manager.close_session(
                session.session_id, user_id=slot.user_id, owner_profile_id=scope.owner_profile_id,
                bound_ai_id=slot.ai_instance_id, resolve_remote=False,
            )
        return denied
    # Runtime object only. Never placed in config, a public projection or Redis.
    session._protected_login_creation_slot = slot
    return {"success": True, "viewport_id": viewport_id, "creation_disposition": "created"}

PROTECTED_LOGIN_PATH = "/protected-browser-login"


class BrowserLoginControlPlane:
    def identity(self) -> str:
        return resolve_viewport_control_plane_routing_metadata().runtime_instance_id

    async def call(self, op: str, scope: LoginScope, envelope: dict | None = None) -> dict:
        route = resolve_viewport_control_plane_routing_metadata()
        if route.runtime_instance_id != scope.transport_audience:
            return {}
        body = {"op": op, "binding": scope.encode()}
        if envelope is not None:
            body["envelope"] = envelope
        return await self._call(route, body)

    async def fill_saved(self, *, slot: SessionRunnableSlotReceipt, origin: str,
                         credential_id: str | None = None) -> tuple[str, dict | None]:
        # The graph worker has the execution receipt, not the local browser or
        # decryption authority. Use the same private control-plane hop as the card.
        route = resolve_viewport_control_plane_routing_metadata()
        scope = LoginScope(uuid4(), uuid4(), origin, route.runtime_instance_id, slot)
        body = {"op": "fill_saved", "binding": scope.encode()}
        if credential_id is not None:
            body["credential_id"] = credential_id
        response = await self._call(route, body)
        target = response.get("target")
        return response.get("status", "aborted"), target if type(target) is dict else None

    async def observe_saved(self, *, slot: SessionRunnableSlotReceipt, origin: str, target: dict) -> str:
        route = resolve_viewport_control_plane_routing_metadata()
        scope = LoginScope(uuid4(), uuid4(), origin, route.runtime_instance_id, slot)
        response = await self._call(route, {"op": "observe_saved", "binding": scope.encode(), "target": target})
        return response.get("status", "aborted")

    @staticmethod
    async def _call(route, body: dict) -> dict:
        url = urlsplit(route.api_base_url)
        if url.scheme != "https" and url.hostname not in {"127.0.0.1", "::1"}:
            return {}
        async with asyncio.timeout(PROTECTED_LOGIN_TRANSPORT_TIMEOUT_SECONDS), httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
            async with client.stream(
                "POST", route.api_base_url + PROTECTED_LOGIN_PATH,
                headers=build_viewport_owner_proxy_headers(route), json=body,
            ) as response:
                if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                    return {}
                data = bytearray()
                async for part in response.aiter_raw():
                    if len(data) + len(part) > 1024:
                        return {}
                    data.extend(part)
                value = json.loads(data)
                return value if type(value) is dict else {}


def _desktop_admission(scope: LoginScope) -> dict | None:
    # Only a local, live managed Chromium session explicitly scoped to this
    # conversation is eligible. A unique same-user/AI tab is not authority.
    from kait_os_main.core.viewport.manager import get_viewport_manager
    from kait_os_main.core.viewport.slots.chromium_browser.session import ChromiumBrowserViewportSession
    from kait_os_main.services.browser.authority import BrowserAuthorityService

    candidates = []
    owner, ai = str(scope.slot.user_id), str(scope.slot.ai_instance_id)
    conversation = str(scope.slot.session_id)
    for session in tuple(get_viewport_manager().sessions.values()):
        if (not isinstance(session, ChromiumBrowserViewportSession) or str(session.user_id) != owner
                or str(session.bound_ai_id) != ai or str(session.owner_profile_id) not in {owner, ai}
                or session.browser_workspace_id != conversation
                or getattr(session, "_protected_login_creation_slot", None) != scope.slot):
            continue
        snapshot = session.get_state_snapshot()
        state = snapshot.get("state", {})
        if snapshot.get("status") != "running" or not state.get("connected") or state.get("is_loading"):
            continue
        url = urlsplit(state.get("current_url") or "")
        if url.scheme != "https" or url.username is not None or url.password is not None:
            continue
        if f"{url.scheme}://{url.netloc}" != scope.origin:
            continue
        target, generation = state.get("current_target_id"), state.get("target_generation")
        if (type(target) is not str or not target or type(generation) is not int or generation < 1
                or not isinstance(session.viewport_id, str) or not session.viewport_id):
            continue
        candidates.append({
            "browserSessionId": BrowserAuthorityService.browser_session_id_for_runtime_session(session.session_id),
            "viewportId": session.viewport_id, "targetId": target, "targetGeneration": generation,
        })
    if len(candidates) != 1:
        return None
    admission = scope.desktop_scope() | candidates[0]
    admission.pop("challengeId")  # Desktop enrolment names the request; prepare binds its one challenge.
    return admission


async def call_local_desktop(op: str, scope: LoginScope, envelope: dict | None = None) -> dict:
    from .login_desktop_pipe import get_desktop_login_pipe

    pipe = get_desktop_login_pipe()
    if scope.recipient_kind is not LoginRecipientKind.DESKTOP or pipe is None:
        return {}
    request = str(scope.request_id)
    try:
        async with asyncio.timeout(6):
            if op == "abort":
                pipe.revoke(request)  # Close the pin even if the private HTTP request is already in flight.
                return {"status": "aborted"}
            if op == "prepare":
                admission = _desktop_admission(scope)
                desktop = await pipe.enroll(admission) if admission is not None else None
            else:
                desktop = pipe.channel(request)
            if desktop is None:
                return {}
            return await desktop.call(op, scope.desktop_scope(), envelope)
    except Exception:
        return {}
    finally:
        if op == "submit":
            pipe.revoke(request)
