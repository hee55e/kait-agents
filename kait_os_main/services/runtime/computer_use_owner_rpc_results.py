"""Normalized owner-RPC terminal result construction."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING
from uuid import uuid4

if TYPE_CHECKING:
    from .computer_use_owner_runtime import SessionOwnershipRecord


def reconcile_verified_tombstone_rpc_result(
    request: Mapping[str, object],
    record: SessionOwnershipRecord,
) -> dict[str, object] | None:
    if not (
        record.owner_id == str(request.get("owner_id") or "")
        and record.owner_boot_id == str(request.get("owner_boot_id") or "")
        and record.generation == int(request.get("generation", -1))
        and record.state == "ended"
        and record.cleanup_complete is True
    ):
        return None
    payload = request.get("payload")
    action = (
        str(payload.get("action") or "unknown")
        if isinstance(payload, Mapping)
        else "unknown"
    )
    if action == "status":
        status = "inactive"
        summary = "Windows Computer Use is inactive; native cleanup was previously verified."
    elif action == "end":
        status = "ended"
        summary = "Windows Computer Use is already ended and native cleanup is verified."
    elif action == "cancel":
        status = "inactive"
        summary = "Windows Computer Use is already inactive and native cleanup is verified."
    else:
        return None
    return {
        "ok": True,
        "status": status,
        "action": action,
        "summary": summary,
        "execution_surface": "kait_utcp",
        "audit_id": f"cuaudit_{uuid4().hex}",
        "verification": {"cleanup_complete": True},
    }

def rpc_outcome_unknown_result(
    request: Mapping[str, object],
    *,
    cause: str,
) -> dict[str, object]:
    payload = request.get("payload")
    action = (
        str(payload.get("action") or "unknown")
        if isinstance(payload, Mapping)
        else "unknown"
    )
    message = (
        "The application launch request has no verified result; the application may already be running. Do not launch again automatically."
        if action == "launch" else
        "The Computer Use request has no verified result. Reconcile the current session before another action."
    )
    details = {"cause": str(cause)[:120]}
    request_id = request.get("request_id")
    if isinstance(request_id, str) and request_id:
        details["request_id"] = request_id[:128]
    return {
        "ok": False,
        "status": "outcome_unknown",
        "action": action[:64],
        "summary": message,
        "execution_surface": "kait_utcp",
        "audit_id": f"cuaudit_{uuid4().hex}",
        "error": {
            "code": "outcome_unknown",
            "message": message,
            "retryable": False,
            "hint": "Use status, list_apps or list_windows to reconcile the existing request; do not replay it automatically.",
            "details": details,
        },
    }


__all__ = ["reconcile_verified_tombstone_rpc_result", "rpc_outcome_unknown_result"]
