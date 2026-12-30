from typing import Any
from uuid import UUID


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


def get_session_id(context: dict[str, Any] | None) -> str:
    """Extract stable session ID from context/tool-context, with safe fallback."""
    stable_keys = (
        "storage_namespace",
        "session_id",
        "chat_session_id",
        "conversation_id",
        "world_session_id",
        "namespace",
    )
    transient_keys = ("execution_id", "request_id", "trace_id")

    session_id = _first_non_empty(context, stable_keys)
    if session_id:
        return session_id

    try:
        from kait_os_main.tools.tool_context import get_tool_execution_context

        tool_context = get_tool_execution_context()
    except Exception:
        tool_context = None

    session_id = _first_non_empty(tool_context, stable_keys)
    if session_id:
        return session_id

    user_scoped_fallback = _first_non_empty(context, ("user_id",)) or _first_non_empty(tool_context, ("user_id",))
    if user_scoped_fallback:
        return f"user:{user_scoped_fallback}"

    transient_id = _first_non_empty(context, transient_keys) or _first_non_empty(tool_context, transient_keys)
    if transient_id:
        return transient_id

    return "default"


def get_user_id(context: dict[str, Any] | None = None) -> UUID | None:
    """Extract user_id from execution context."""
    user_id = context.get("user_id") if context else None
    if not user_id:
        try:
            from kait_os_main.tools.tool_context import get_tool_execution_context

            user_id = (get_tool_execution_context() or {}).get("user_id")
        except Exception:
            user_id = None

    if user_id:
        if isinstance(user_id, UUID):
            return user_id
        try:
            return UUID(str(user_id))
        except ValueError:
            pass
    # No context or no user_id found
    return None
