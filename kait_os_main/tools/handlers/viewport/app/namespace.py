from __future__ import annotations

from typing import Any

from ..base import get_session_id


def _first_non_empty(mapping: dict[str, Any] | None, keys: tuple[str, ...]) -> str | None:
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        value = mapping.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return None


def format_user_app_namespace(user_id: Any) -> str:
    text = str(user_id).strip()
    if not text:
        raise ValueError("user_id must not be empty")
    return f"user:{text}"


def get_app_storage_namespace(context: dict[str, Any] | None = None) -> str:
    """Resolve the durable UI App owner namespace.

    UI Apps are account-owned artifacts. Session/request identifiers are only a
    legacy fallback for contexts that genuinely have no authenticated user.
    """

    owner_keys = ("user_id", "account_id", "owner_user_id")
    owner_id = _first_non_empty(context, owner_keys)

    tool_context: dict[str, Any] | None = None
    if owner_id is None:
        try:
            from kait_os_main.tools.tool_context import get_tool_execution_context

            candidate = get_tool_execution_context()
            tool_context = candidate if isinstance(candidate, dict) else None
        except Exception:
            tool_context = None
        owner_id = _first_non_empty(tool_context, owner_keys)

    if owner_id is not None:
        return format_user_app_namespace(owner_id)

    return get_session_id(context or tool_context)
