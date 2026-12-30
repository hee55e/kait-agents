"""Provider-neutral public Messenger action facade.

The model-facing contract accepts only KAIT channel handles and opaque message
handles. Provider recipients, credentials, owner identity, AI identity, and
session identity remain runtime-owned context.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService, HITLInterrupt
from kait_os_main.tools.handlers.messenger.runtime_admission import get_runtime_messenger_handler

_TOOL_NAME = "messenger"
_MUTATING_ACTIONS = {"send", "set_pin", "add_reaction"}
_ALLOWED_ACTIONS = {"list_channels", *_MUTATING_ACTIONS}
_ACTION_FIELDS = {
    "list_channels": set(),
    "send": {"channel_id", "target", "text", "idempotency_key"},
    "set_pin": {"channel_id", "target", "message_id", "pinned", "idempotency_key"},
    "add_reaction": {"channel_id", "target", "message_id", "emoji", "idempotency_key"},
}
_ACTION_REQUIRED = {
    "list_channels": set(),
    "send": {"channel_id", "text", "idempotency_key"},
    "set_pin": {"channel_id", "message_id", "pinned", "idempotency_key"},
    "add_reaction": {"channel_id", "message_id", "emoji", "idempotency_key"},
}


def _error(action: str, code: str, message: str, *, status: str = "error") -> dict[str, Any]:
    return {
        "success": False,
        "status": status,
        "action": action or "unknown",
        "error": {
            "code": code,
            "message": message,
            "retryable": False,
        },
    }


def _uuid(value: Any) -> UUID | None:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError):
        return None


def _bounded_text(value: Any, *, field: str, minimum: int, maximum: int) -> tuple[str | None, str | None]:
    if not isinstance(value, str):
        return None, f"{field} must be a string"
    if len(value) < minimum or len(value) > maximum or not value.strip():
        return None, f"{field} must contain {minimum}..{maximum} characters"
    return value, None


def _validate_request(params: dict[str, Any] | None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not isinstance(params, dict):
        return None, _error("unknown", "MESSENGER_VALIDATION_ERROR", "Messenger request must be an object")

    action = str(params.get("action") or "").strip().lower()
    if action not in _ALLOWED_ACTIONS:
        return None, _error(action, "MESSENGER_VALIDATION_ERROR", "Unsupported Messenger action")

    allowed = {"action", *_ACTION_FIELDS[action]}
    unexpected = sorted(set(params) - allowed)
    if unexpected:
        return None, _error(
            action,
            "MESSENGER_VALIDATION_ERROR",
            f"Unexpected Messenger fields: {', '.join(unexpected)}",
        )

    missing = sorted(field for field in _ACTION_REQUIRED[action] if field not in params)
    if missing:
        return None, _error(
            action,
            "MESSENGER_VALIDATION_ERROR",
            f"Missing Messenger fields: {', '.join(missing)}",
        )

    normalized: dict[str, Any] = {"action": action}
    if action == "list_channels":
        return normalized, None

    channel_id = _uuid(params.get("channel_id"))
    if channel_id is None:
        return None, _error(action, "MESSENGER_VALIDATION_ERROR", "channel_id must be a KAIT channel UUID")
    normalized["channel_id"] = str(channel_id)

    target = str(params.get("target") or "current_session").strip().lower()
    if target not in {"current_session", "last_active"}:
        return None, _error(
            action,
            "MESSENGER_VALIDATION_ERROR",
            "target must be current_session or last_active",
        )
    normalized["target"] = target

    key, key_error = _bounded_text(
        params.get("idempotency_key"),
        field="idempotency_key",
        minimum=1,
        maximum=128,
    )
    if key_error:
        return None, _error(action, "MESSENGER_VALIDATION_ERROR", key_error)
    normalized["idempotency_key"] = key

    if action == "send":
        text, text_error = _bounded_text(params.get("text"), field="text", minimum=1, maximum=2000)
        if text_error:
            return None, _error(action, "MESSENGER_VALIDATION_ERROR", text_error)
        normalized["text"] = text
    else:
        message_id, message_error = _bounded_text(
            params.get("message_id"),
            field="message_id",
            minimum=1,
            maximum=256,
        )
        if message_error:
            return None, _error(action, "MESSENGER_VALIDATION_ERROR", message_error)
        normalized["message_id"] = message_id

    if action == "set_pin":
        pinned = params.get("pinned")
        if not isinstance(pinned, bool):
            return None, _error(action, "MESSENGER_VALIDATION_ERROR", "pinned must be a boolean")
        normalized["pinned"] = pinned
    elif action == "add_reaction":
        emoji, emoji_error = _bounded_text(params.get("emoji"), field="emoji", minimum=1, maximum=128)
        if emoji_error:
            return None, _error(action, "MESSENGER_VALIDATION_ERROR", emoji_error)
        normalized["emoji"] = emoji

    return normalized, None


def _context_identity(
    context: dict[str, Any],
    *,
    action: str,
) -> tuple[Any, UUID | None, UUID | None, UUID | None, dict[str, Any] | None]:
    db = context.get("db")
    if db is None:
        return None, None, None, None, _error(
            action,
            "MESSENGER_DB_CONTEXT_REQUIRED",
            "Messenger requires the current database execution context",
        )

    user_id = _uuid(context.get("user_id"))
    if user_id is None:
        return db, None, None, None, _error(
            action,
            "MESSENGER_USER_CONTEXT_REQUIRED",
            "Messenger requires the authenticated Owner context",
        )

    current_ai = _uuid(context.get("current_ai_id"))
    alias_ai = _uuid(context.get("ai_instance_id"))
    if current_ai is not None and alias_ai is not None and current_ai != alias_ai:
        return db, user_id, None, None, _error(
            action,
            "MESSENGER_AI_CONTEXT_MISMATCH",
            "Messenger current AI context is inconsistent",
        )
    ai_id = current_ai or alias_ai
    if ai_id is None:
        return db, user_id, None, None, _error(
            action,
            "MESSENGER_AI_CONTEXT_REQUIRED",
            "Messenger requires the current AI execution context",
        )

    raw_session_id = context.get("session_id")
    session_id = _uuid(raw_session_id) if raw_session_id is not None else None
    if raw_session_id is not None and session_id is None:
        return db, user_id, ai_id, None, _error(
            action,
            "MESSENGER_SESSION_CONTEXT_INVALID",
            "Messenger session context is invalid",
        )
    return db, user_id, ai_id, session_id, None


async def messenger(
    params: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute one closed provider-neutral Messenger action."""

    # The Tool Gate seals the exact prepared execution envelope. Handler-local
    # validation may add semantic defaults (for example target=current_session),
    # so authorization must be checked against the args exactly as dispatched by
    # the Gate rather than the normalized provider request.
    gate_args = dict(params) if isinstance(params, dict) else {}
    request, validation_error = _validate_request(params)
    if validation_error is not None:
        return validation_error
    assert request is not None
    action = request["action"]

    resolved_context = context if isinstance(context, dict) else {}
    db, user_id, ai_id, session_id, context_error = _context_identity(
        resolved_context,
        action=action,
    )
    if context_error is not None:
        return context_error
    assert user_id is not None and ai_id is not None

    bridge = get_runtime_messenger_handler()
    if action == "list_channels":
        return await bridge.list_public_action_channels(
            db=db,
            user_id=user_id,
            current_ai_id=ai_id,
        )

    approval = ApprovalPolicyService()
    admitted_by_gate = approval.is_active_authorization_allowed(
        _TOOL_NAME,
        gate_args,
        resolved_context,
    ) or approval.is_active_exact_action_approved(
        _TOOL_NAME,
        gate_args,
        resolved_context,
    )
    if not admitted_by_gate:
        raise HITLInterrupt(
            tool_name=_TOOL_NAME,
            skeleton_args=dict(request),
            reason=f"Approve Messenger external mutation '{action}' for the selected KAIT channel.",
            risk_level="high",
        )

    return await bridge.execute_public_channel_action(
        db=db,
        user_id=user_id,
        current_ai_id=ai_id,
        current_session_id=session_id,
        request=request,
    )


__all__ = ["messenger"]
