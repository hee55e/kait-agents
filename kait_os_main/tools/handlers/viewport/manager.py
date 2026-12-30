"""
Viewport Session Manager
Handles the lifecycle of viewport sessions (creation, actions, closing, listing).
"""

import logging
from typing import Any

import httpx

from kait_os_main.contracts.browser import canonicalize_visible_browser_slot_type
from kait_os_main.core.viewport.manager import (
    RemoteViewportOwnerRoutingError,
    build_viewport_owner_proxy_headers,
    resolve_viewport_control_plane_routing_metadata,
    serialize_viewport_session_summary,
)

from .base import get_user_id

logger = logging.getLogger(__name__)

# ViewportSessionManager Singleton (Local)
_session_manager = None
_is_remote_context = False


def _get_bound_ai_id(context: dict[str, Any] | None) -> str | None:
    if not isinstance(context, dict):
        return None
    for key in ("bound_ai_id", "bound_ai_instance_id", "ai_instance_id", "target_ai_id"):
        value = context.get(key)
        if value is None:
            continue
        normalized = str(value).strip()
        if normalized:
            return normalized
    return None


def _resolve_owner_profile_id(context: dict[str, Any] | None) -> str | None:
    if not isinstance(context, dict):
        return None

    for key in ("owner_profile_id", "ownerProfileId", "owner_id"):
        value = context.get(key)
        if value is None:
            continue
        normalized = str(value).strip()
        if normalized:
            return normalized

    user_id = get_user_id(context)
    if user_id is None:
        return None
    normalized_user_id = str(user_id).strip()
    return normalized_user_id or None


def _extract_viewport_id_from_create_response(payload: dict[str, Any] | None) -> str | None:
    if not isinstance(payload, dict):
        return None

    config_payload = payload.get("config")
    config_viewport_id = config_payload.get("viewport_id") if isinstance(config_payload, dict) else None

    for candidate in (
        payload.get("viewport_id"),
        config_viewport_id,
        payload.get("session_id"),
    ):
        if candidate is None:
            continue
        normalized = str(candidate).strip()
        if normalized:
            return normalized
    return None


def _get_local_manager():
    """Get ViewportSessionManager singleton from core if possible."""
    global _session_manager, _is_remote_context
    if _is_remote_context:
        return None

    try:
        from kait_os_main.core.viewport.manager import get_viewport_manager

        # Attempt to get the manager. If it fails (e.g., due to missing dependencies or not being initialized),
        # it will raise an error, which we catch.
        manager = get_viewport_manager()
        return manager
    except (ImportError, RuntimeError) as e:
        logger.info(f"Running in remote context or core import/initialization failed: {e}. Swapping to API mode.")
        _is_remote_context = True
        return None


def _viewport_api_error_payload(
    *,
    status_code: int | None,
    response_text: str | None,
    response_payload: Any | None,
    method: str,
    url: str,
) -> dict[str, Any]:
    """Return a structured, recoverable viewport API failure payload.

    The browser tool depends on this boundary when it asks the API-owned
    viewport runtime to create detached/browser-use sessions.  Collapsing HTTP
    errors into a single string makes dependency/capability failures surface as
    raw API 500s in the public browser result.
    """
    payload = response_payload if isinstance(response_payload, dict) else {}
    detail = payload.get("detail") if isinstance(payload.get("detail"), dict) else None
    detail_text = payload.get("detail") if isinstance(payload.get("detail"), str) else None
    raw_message = (
        payload.get("message")
        or payload.get("error")
        or payload.get("error_message")
        or (detail.get("message") if detail else None)
        or (detail.get("error") if detail else None)
        or detail_text
        or response_text
        or "Viewport API request failed"
    )
    message = str(raw_message).strip() or "Viewport API request failed"
    normalized_message = message.lower()
    raw_code = (
        payload.get("error_code")
        or payload.get("code")
        or (detail.get("error_code") if detail else None)
        or (detail.get("code") if detail else None)
    )
    error_code = str(raw_code).strip() if raw_code else "viewport_api_error"
    if "browser_use package is not installed" in normalized_message:
        error_code = "browser_runtime_unavailable"
    elif status_code == 503:
        error_code = "viewport_runtime_unavailable"
    elif status_code is not None and status_code >= 500 and error_code == "viewport_api_error":
        error_code = "viewport_api_server_error"

    details: dict[str, Any] = {
        "method": method,
        "url": url,
    }
    if status_code is not None:
        details["status_code"] = status_code
    if response_payload is not None:
        details["response"] = response_payload
    elif response_text:
        details["response_text"] = response_text

    return {
        "success": False,
        "error": {"code": error_code, "message": message, "details": details},
        "error_code": error_code,
    }


async def _api_request(
    method: str, path: str, json: dict | None = None, params: dict | None = None, user_id: str | None = None
) -> dict[str, Any]:
    try:
        owner_route = resolve_viewport_control_plane_routing_metadata()
    except RemoteViewportOwnerRoutingError as exc:
        return _viewport_api_error_payload(
            status_code=None,
            response_text=None,
            response_payload={
                "message": str(exc),
                "error_code": exc.error_code,
            },
            method=method,
            url=path,
        )

    base_url = owner_route.api_base_url
    url = f"{base_url}{path}"

    headers = build_viewport_owner_proxy_headers(owner_route)

    # If we have a user_id, it is vital for the session manager to know who owns the session.
    # We pass it as a query param or header.
    if user_id:
        params = params or {}
        if "user_id" not in params:
            params["user_id"] = str(user_id)

    # Note: Viewport API endpoints expect Authenticated User or Internal Secret.

    timeout = httpx.Timeout(30.0, read=60.0)
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        try:
            resp = await client.request(method, url, json=json, params=params, headers=headers)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPStatusError as e:
            response_text = e.response.text
            try:
                response_payload: Any | None = e.response.json()
            except ValueError:
                response_payload = None
            logger.error(
                "Viewport API HTTP failure method=%s url=%s status=%s content_type=%s response_bytes=%s",
                method,
                url,
                e.response.status_code,
                e.response.headers.get("content-type"),
                len(e.response.content),
            )
            return _viewport_api_error_payload(
                status_code=e.response.status_code,
                response_text=response_text,
                response_payload=response_payload,
                method=method,
                url=url,
            )
        except Exception as e:
            logger.error(
                "Viewport API connection failure method=%s url=%s error_type=%s",
                method,
                url,
                type(e).__name__,
            )
            return _viewport_api_error_payload(
                status_code=None,
                response_text=str(e),
                response_payload={"message": str(e), "error_code": "viewport_api_connection_error"},
                method=method,
                url=url,
            )


async def create_viewport(
    slot_type: str,
    config: dict[str, Any] | None = None,
    *,
    _context: dict[str, Any] | None = None,
    session_id: str | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Create a new viewport session (Local or Remote)."""
    slot_type = canonicalize_visible_browser_slot_type(slot_type) or slot_type
    user_id = get_user_id(_context)
    bound_ai_id = _get_bound_ai_id(_context or {})
    owner_profile_id = _resolve_owner_profile_id(_context or {})
    browser_workspace_raw = (_context or {}).get("browser_workspace_id")
    browser_workspace_id = str(browser_workspace_raw).strip() if browser_workspace_raw is not None else None
    browser_workspace_id = browser_workspace_id or None
    config_payload = dict(config or {})
    if owner_profile_id:
        config_payload.setdefault("owner_profile_id", owner_profile_id)
    if bound_ai_id:
        config_payload.setdefault("bound_ai_id", bound_ai_id)
    if browser_workspace_id:
        config_payload.setdefault("browser_workspace_id", browser_workspace_id)

    # Browser runtimes with OS process ownership must live on the exact viewport
    # control-plane owner. A worker-local Chromium session becomes either a
    # disconnected visible shadow or an undiscoverable Browser-Use process tree
    # after that worker exits, so discover/close cannot manage it.
    force_remote_owner = slot_type in {"chromium_browser", "browser_use"}

    # 1. Try Local First (if in same process and the slot is not remotely owned)
    if not force_remote_owner:
        manager = _get_local_manager()
        if manager:
            try:
                create_with_receipt = getattr(manager, "create_session_with_receipt", None)
                if callable(create_with_receipt):
                    creation = await create_with_receipt(
                        slot_type=slot_type,
                        config=config_payload,
                        user_id=user_id,
                        session_id=session_id,
                    )
                    session = creation.session
                    created = bool(creation.created)
                    creation_disposition = str(creation.creation_disposition)
                    creation_identity_version = int(creation.creation_identity_version)
                else:
                    session = await manager.create_session(
                        slot_type=slot_type,
                        config=config_payload,
                        user_id=user_id,
                        session_id=session_id,
                    )
                    created = True
                    creation_disposition = "created"
                    creation_identity_version = 1
                result = {
                    "success": True,
                    "session_id": session.session_id,
                    "slot_type": session.slot_type,
                    "status": session.status.value,
                    "stream_url": f"/api/viewport/sessions/{session.session_id}/stream",
                    "config": session.config,
                    "owner_profile_id": getattr(session, "owner_profile_id", None),
                    "bound_ai_id": getattr(session, "bound_ai_id", None),
                    "browser_workspace_id": getattr(session, "browser_workspace_id", None),
                    "created": created,
                    "creation_disposition": creation_disposition,
                    "creation_identity_version": creation_identity_version,
                    "viewport_id": _extract_viewport_id_from_create_response(
                        {
                            "viewport_id": getattr(session, "viewport_id", None),
                            "config": session.config,
                            "session_id": session.session_id,
                        }
                    ),
                }
                return result
            except Exception as e:
                logger.debug(f"Local create failed or skipped: {e}. Trying Remote.")
                pass

    # 2. Remote API Fallback
    payload = {"slot_type": slot_type, "config": config_payload}
    if session_id:
        payload["session_id"] = session_id

    api_url = "/sessions"
    api_params = {"user_id": str(user_id)} if user_id else None
    result = await _api_request("POST", api_url, json=payload, params=api_params)
    viewport_id = _extract_viewport_id_from_create_response(result)
    if isinstance(result, dict) and viewport_id and not result.get("viewport_id"):
        result["viewport_id"] = viewport_id
    return result


async def viewport_action(
    session_id: str,
    action: str,
    params: dict[str, Any] | None = None,
    *,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Execute an action on a viewport session."""
    user_id = get_user_id(_context)
    owner_profile_id = _resolve_owner_profile_id(_context)

    # 1. Try Local (for non-electron types)
    # If electron, force API because controller is on server.

    # We need to know the slot type to decide... we don't know it here easily without looking up.
    # But we can try Local, if fails or is electron, go Remote.

    manager = _get_local_manager()
    if manager:
        try:
            session = await manager.get_session(session_id, user_id=user_id, owner_profile_id=owner_profile_id)
            if session:
                # If it's a proxy, let it handle remotely rather than through this local manager's handle_action
                from kait_os_main.core.viewport.manager import RemoteViewportSession

                if isinstance(session, RemoteViewportSession):
                    logger.debug(f"Session {session_id} is a Remote Proxy. Forcing Global API path.")
                else:
                    # It's a real local Chromium browser session,
                    # so we can handle it directly because we are in the process that owns it.
                    result = await manager.handle_action(
                        session_id,
                        action,
                        params,
                        user_id,
                        owner_profile_id=owner_profile_id,
                    )
                    if result:
                        return result
        except Exception as e:
            logger.error(f"[Local Action Error] {e}", exc_info=True)
            pass

    # 2. Remote API
    api_url = f"/sessions/{session_id}/action"
    payload = {"action": action, "params": params or {}}
    api_params = {"user_id": str(user_id)} if user_id else {}
    if owner_profile_id:
        api_params["owner_profile_id"] = owner_profile_id
    if not api_params:
        api_params = None
    return await _api_request("POST", api_url, json=payload, params=api_params)


async def close_viewport(session_id: str, *, _context: dict[str, Any] | None = None, **kwargs) -> dict[str, Any]:
    """Close a viewport session."""
    user_id = get_user_id(_context)

    # 1. Local
    manager = _get_local_manager()
    if manager:
        try:
            # If it exists locally, close it.
            success = await manager.close_session(session_id, user_id=user_id)
            if success:
                logger.debug(f"Local session {session_id} closed.")
                return {"success": True, "message": "Closed locally"}
            else:
                logger.debug(f"Local session {session_id} not found locally. Trying Remote.")
        except Exception as e:
            logger.debug(f"Local close failed for {session_id}: {e}. Trying Remote.")
            pass

    # 2. Remote
    api_url = f"/sessions/{session_id}"
    api_params = {"user_id": str(user_id)} if user_id else None
    return await _api_request("DELETE", api_url, params=api_params)


async def list_viewports(
    slot_type: str | None = None, *, _context: dict[str, Any] | None = None, **kwargs
) -> dict[str, Any]:
    """List active viewport sessions."""
    user_id = get_user_id(_context)
    owner_profile_id = _resolve_owner_profile_id(_context)

    # 1. Try Local First
    manager = _get_local_manager()
    if manager:
        try:
            sessions = await manager.list_sessions(
                user_id=user_id,
                slot_type=slot_type,
                owner_profile_id=owner_profile_id,
            )
            return {
                "success": True,
                "sessions": [serialize_viewport_session_summary(s) for s in sessions],
                "count": len(sessions),
            }
        except Exception as e:
            logger.debug(f"Local list failed: {e}. Falling back to API.")

    # 2. API List is the source of truth for the System
    api_url = "/sessions"
    params = {}
    if slot_type:
        params["slot_type"] = slot_type
    if user_id:
        params["user_id"] = str(user_id)
    if owner_profile_id:
        params["owner_profile_id"] = owner_profile_id

    return await _api_request("GET", api_url, params=params)
