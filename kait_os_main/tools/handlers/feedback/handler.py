"""Native adapter; the UTCP manual owns admission, FeedbackService owns the domain."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import UUID

from jsonschema import Draft202012Validator, FormatChecker


@lru_cache(maxsize=1)
def _contract() -> tuple[dict, Draft202012Validator]:
    path = Path(__file__).resolve().parents[3] / "utcp/categories/ai_os_runtime/feedback/feedback.json"
    manual = json.loads(path.read_text(encoding="utf-8"))
    return manual["metadata"]["action_contract"]["actions"], Draft202012Validator(
        manual["inputs"], format_checker=FormatChecker()
    )


def _error(action: str, code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "status": "error", "action": action, "error": {"code": code, "message": message}}


def _uuid(value: Any) -> UUID | None:
    try:
        return UUID(str(value)) if value is not None else None
    except (ValueError, TypeError, AttributeError):
        return None


def _actor(context: dict[str, Any]) -> dict[str, str]:
    processor = context.get("processor")
    processor_id = (
        processor.get("processor_id") if isinstance(processor, dict) else getattr(processor, "processor_id", None)
    )
    values = {
        "ai_instance_id": context.get("ai_instance_id") or context.get("current_ai_id"),
        "processor_id": context.get("processor_id") or processor_id,
        "session_id": context.get("session_id"),
        "execution_id": context.get("execution_id"),
    }
    return {key: str(parsed) for key, value in values.items() if (parsed := _uuid(value)) is not None}


async def feedback(params: dict[str, Any] | None = None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Execute one account-scoped action through the existing native Tool Gate."""
    raw = dict(params or {})
    action = str(raw.get("action") or "")
    actions, validator = _contract()
    errors = sorted(validator.iter_errors(raw), key=lambda error: str(list(error.path)))
    if errors:
        issue = errors[0]
        return _error(
            action, "FEEDBACK_VALIDATION_ERROR", f"{'.'.join(map(str, issue.path)) or 'request'}: {issue.message}"
        )
    contract = actions[action]
    unknown = set(raw) - {"action", *contract["fields"]}
    missing = set(contract.get("required", [])) - set(raw)
    if unknown or missing:
        return _error(
            action,
            "FEEDBACK_VALIDATION_ERROR",
            f"Unsupported fields: {', '.join(sorted(unknown))}; missing fields: {', '.join(sorted(missing))}",
        )
    ctx = context or {}
    db = ctx.get("db")
    user_id = _uuid(ctx.get("user_id"))
    if db is None or user_id is None:
        return _error(
            action,
            "FEEDBACK_CONTEXT_REQUIRED",
            "Feedback requires the authenticated user and database execution context",
        )

    from kait_os_main.services.feedback.service import FeedbackError, FeedbackService

    mutation = action in {"submit", "update", "comment"}
    try:
        result = await FeedbackService().execute(
            db,
            user_id=user_id,
            action=action,
            payload={key: value for key, value in raw.items() if key != "action"},
            actor=_actor(ctx),
        )
        if mutation:
            await db.commit()
        return result
    except FeedbackError as exc:
        if mutation:
            await db.rollback()
        return _error(action, exc.code, str(exc))
    except BaseException:
        # Includes cancellation: never leave a partial mutation for a later commit.
        if mutation:
            await db.rollback()
        raise


__all__ = ["feedback"]
