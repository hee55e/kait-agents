"""Bounded public result envelopes for Windows Computer Use."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from kait_os_main.contracts.computer_use.errors import (
    ComputerUseErrorCode,
    ComputerUseErrorContract,
)

from .runtime_adapters import NormalizedRuntimeResult
from .session_state import ComputerUseSession, WindowBinding

_PUBLIC_STATUSES = frozenset(
    {
        "active",
        "inactive",
        "listed",
        "launched",
        "launch_timeout",
        "observed",
        "dispatched",
        "verified",
        "cancelled",
        "ended",
        "blocked",
        "outcome_unknown",
        "error",
        # request_access granted the proposed apps (access_mode=grant).
        "granted",
    }
)


def result_envelope(
    *,
    action: str,
    status: str,
    ok: bool,
    summary: str,
    session: ComputerUseSession | None = None,
    **fields: Any,
) -> dict[str, Any]:
    if status not in _PUBLIC_STATUSES:
        raise ValueError(f"Unsupported Computer Use result status: {status!r}")
    payload: dict[str, Any] = {
        "ok": bool(ok),
        "status": status,
        "action": str(action)[:64],
        "summary": str(summary)[:2_000],
        "execution_surface": "kait_utcp",
        "audit_id": f"cuaudit_{uuid4().hex}",
    }
    observation = fields.get("observation")
    if action != "zoom" and isinstance(observation, dict) and observation.get("screenshot"):
        payload["summary"] = str(summary)[:1600] + (
            " Freshness covers only this target window; owned dialogs may be absent."
            " For a dialog, list_windows then observe its exact returned window_ref."
        )
    if session is not None:
        payload["session"] = public_session(session)
    for key, value in fields.items():
        if value is not None:
            payload[key] = value
    return payload


def error_envelope(
    *,
    action: str,
    error: ComputerUseErrorContract,
    session: ComputerUseSession | None = None,
    status: str = "error",
    summary: str | None = None,
    **fields: Any,
) -> dict[str, Any]:
    return result_envelope(
        action=action,
        status=status,
        ok=False,
        summary=summary or error.message,
        session=session,
        error=_public_error(error),
        **fields,
    )


class BackendFailure(RuntimeError):
    """A backend call failed with a classification the transport discarded.

    The MCP manager collapses a driver rejection, a dead driver process and an
    RPC timeout into one opaque string; the adapter restores a stable cause.
    Raising a bare ``RuntimeError`` here threw that away, so the outermost
    handler reported every backend failure as ``runtime_failure`` and a dead
    driver was indistinguishable from an app-level refusal. Carry the
    classification to the boundary that builds the error envelope.
    """

    def __init__(
        self,
        label: str,
        *,
        cause: str = "runtime_failure",
        dispatch_state: str = "unknown",
        driver_detail: str | None = None,
        outcome_unknown: bool = False,
    ) -> None:
        super().__init__(f"Cua Driver {label} failed")
        self.label = label
        self.cause = str(cause)[:120]
        self.dispatch_state = dispatch_state
        self.driver_detail = driver_detail
        self.outcome_unknown = bool(outcome_unknown)


def backend_error(
    *,
    action: str,
    session: ComputerUseSession | None,
    outcome_unknown: bool,
    cause: str = "runtime_failure",
    cleanup_complete: bool | None = None,
    dispatch_state: str | None = None,
    driver_detail: str | None = None,
) -> dict[str, Any]:
    code = ComputerUseErrorCode.OUTCOME_UNKNOWN if outcome_unknown else ComputerUseErrorCode.BACKEND_ERROR
    message = (
        "The application launch request did not complete; the program may already have opened. Do not launch it again automatically."
        if outcome_unknown and action == "launch"
        else
        "The input may have been dispatched, but its effect could not be verified."
        if outcome_unknown
        else "The Windows Computer Use backend could not complete the request."
    )
    session_unavailable = bool(
        session is not None and (session.cancelled or not session.active)
    )
    if cleanup_complete is None and session is not None:
        cleanup_complete = session.cleanup_complete
    if outcome_unknown:
        hint = (
            "The session is cancelled, but native cleanup was not confirmed. Retry cancel or end before starting a new session."
            if session_unavailable and cleanup_complete is False
            else "The session was closed fail-closed. Start a new session before any further Computer Use action."
            if session_unavailable
            else "Observe again before deciding whether another action is safe."
        )
    elif cause == "driver_process_lost":
        hint = (
            "The Computer Use driver process exited, so this session can no longer serve requests. "
            "End the session and start a new one; reconcile with list_apps before repeating any launch."
        )
    elif cause == "driver_rpc_timeout":
        hint = (
            "The driver did not answer within its deadline. Check session status before acting again, "
            "and do not replay input automatically."
        )
    elif cause == "window_minimized":
        hint = (
            "The exact target is minimized, so it has no capture geometry. Use activate_window "
            "with this window_ref to restore it, then use its fresh observation. "
            "Starting a new session does not restore the window."
        )
    elif cause == "driver_not_dispatched" or dispatch_state == "not_dispatched":
        hint = "The driver refused the request before dispatching it, so nothing was sent."
    else:
        hint = "Check session status or start a new session."
    details: dict[str, Any] = {"cause": str(cause)[:120]}
    if dispatch_state is not None:
        details["dispatch_state"] = dispatch_state
    if driver_detail:
        details["driver_detail"] = str(driver_detail)[:240]
    error = ComputerUseErrorContract(
        code=code,
        message=message,
        hint=hint,
        retryable=False,
        details=details,
    )
    verification = (
        {"cleanup_complete": cleanup_complete}
        if cleanup_complete is not None
        else None
    )
    return error_envelope(
        action=action,
        error=error,
        session=session,
        status="outcome_unknown" if outcome_unknown else "error",
        verification=verification,
        dispatch_state=dispatch_state,
    )


def public_session(session: ComputerUseSession) -> dict[str, Any]:
    payload = {
        "session_id": session.public_session_id,
        "active": bool(session.active and not session.cancelled),
        "cancelled": bool(session.cancelled),
        "indicator_active": bool(getattr(session.indicator, "is_active", False)),
    }
    if session.cleanup_complete is not None:
        payload["cleanup_complete"] = session.cleanup_complete
    return payload


def public_target(window: WindowBinding) -> dict[str, Any]:
    target = {
        "window_ref": window.window_ref,
        "app_name": window.app_name[:300],
        "title": window.title[:500],
        "bounds": dict(window.bounds),
        "minimized": window.minimized,
        "is_on_screen": window.is_on_screen,
    }
    if window.app_ref is not None:
        target["app_ref"] = window.app_ref
    return target


def driver_summary(result: NormalizedRuntimeResult) -> dict[str, Any]:
    """Expose only reviewed backend facts, never raw MCP text or payloads."""

    structured = result.structured_content
    code = structured.get("code")
    payload = {
        "tool": result.tool_name,
        "accepted": not result.is_error,
    }
    if isinstance(code, str):
        payload["code"] = code[:120]
    return payload


def background_unavailable(result: NormalizedRuntimeResult) -> bool:
    return result.structured_content.get("code") == "background_unavailable" or (
        result.is_error
        and isinstance(result.error_message, str)
        and "background_unavailable" in result.error_message.casefold()
    )


def backend_verified(result: NormalizedRuntimeResult) -> bool:
    return result.structured_content.get("verified") is True


def _public_error(error: ComputerUseErrorContract) -> dict[str, Any]:
    payload = {
        "code": error.code.value,
        "message": error.message,
        "retryable": error.retryable,
    }
    if error.hint:
        payload["hint"] = error.hint
    allowed_details: dict[str, Any] = {}
    for key in (
        "cause",
        "field",
        "matched_rule",
        "missing_fields",
        "unsupported_fields",
        "lifecycle_state",
        # An app-tier refusal names the deciding category and both tiers.
        "category",
        "tier",
        "required_tier",
        # A controller-privilege refusal names which controller (backend/driver).
        "controller",
        # A request_access refusal names the entry it is about.
        "app_ref",
    ):
        value = error.details.get(key)
        if isinstance(value, str):
            allowed_details[key] = value[:256]
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            allowed_details[key] = [item[:128] for item in value[:32]]
    diagnostic = error.details.get('diagnostics')
    if error.details.get('cause') == 'screen_no_visible_granted_surface' and isinstance(diagnostic,dict):
        identity = diagnostic.get('diagnostic_id')
        counts = ('authorized_surface_count','excluded_owned_overlay_count')
        if (isinstance(identity,str) and len(identity)==16 and all(c in '0123456789abcdef' for c in identity)
                and all(type(diagnostic.get(k)) is int and 0<=diagnostic[k]<=2048 for k in counts)):
            allowed_details['diagnostics'] = {'diagnostic_id':identity, **{k:diagnostic[k] for k in counts}}
    # A time-bound refusal (owner stop fence) tells the caller when to retry.
    retry_after = error.details.get("retry_after_seconds")
    if isinstance(retry_after, int) and not isinstance(retry_after, bool) and 0 < retry_after <= 3600:
        allowed_details["retry_after_seconds"] = retry_after
    # A refusal that also ended the caller's session (connector disabled) says so.
    if error.details.get("session_ended") is True:
        allowed_details["session_ended"] = True
    # computer_busy: who holds the host, as much as the caller may know (the
    # same user: which AI and since when; another user: only that it is used).
    holder = error.details.get("holder")
    if isinstance(holder, dict) and isinstance(holder.get("same_user"), bool):
        public_holder: dict[str, object] = {"same_user": holder["same_user"]}
        if holder["same_user"]:
            for key, limit in (("ai_instance_id", 128), ("ai_name", 200), ("started_at", 64)):
                if isinstance(holder.get(key), str) and holder[key]:
                    public_holder[key] = holder[key][:limit]
        allowed_details["holder"] = public_holder
    if allowed_details:
        payload["details"] = allowed_details
    return payload


__all__ = [
    "backend_error",
    "backend_verified",
    "background_unavailable",
    "driver_summary",
    "error_envelope",
    "public_session",
    "public_target",
    "result_envelope",
]
