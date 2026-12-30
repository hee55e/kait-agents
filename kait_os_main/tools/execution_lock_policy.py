"""Pure tool execution lock policy helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.path_usage_observability import record_path_usage

_SERIAL_EXECUTION_MODE_ALL = "all"
_SERIAL_EXECUTION_MODE_MUTATING = "mutating"
_SERIAL_EXECUTION_SCOPE_DISTRIBUTED = "distributed"
_SERIAL_EXECUTION_SCOPE_PROCESS = "process"

_BROWSER_MUTATING_TOP_ACTIONS = {
    "act",
    "asset_capture",
    "close",
    "download",
    "navigate",
    "network",
    "open",
    "record",
    "start",
    "stop",
    "storage",
}
_BROWSER_READ_ONLY_SUBKINDS = {
    "get",
    "get_state",
    "latest_generated_assets",
    "latest_result",
    "latest_text_result",
    "list",
    "screenshot",
    "status",
    "text",
    "text_excerpt",
    "visible_media",
    "visible_text",
    "wait",
}

_MUTATING_ACTIONS = {
    "add",
    "apply",
    "bind",
    "bulk",
    "create",
    "delete",
    "disable",
    "edit",
    "enable",
    "move",
    "off",
    "on",
    "patch",
    "remove",
    "rename",
    "reindex",
    "set",
    "set_active",
    "sync",
    "toggle",
    "unbind",
    "update",
    "upsert",
    "write",
}

_LOCKABLE_ARG_KEYS = (
    "processor_id",
    "corpus_id",
    "ai_instance_id",
    "session_id",
    "execution_id",
    "scope_key",
    "workspace_id",
    "tool_id",
    "target_id",
    "plan_id",
    "id",
)


@dataclass(frozen=True)
class ToolExecutionLockSpec:
    key: str
    reason: str
    timeout_ms: int | None = None
    distributed: bool = True


def _normalize_scalar(value: Any, *, max_len: int = 120) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    sanitized = raw.replace("|", "_").replace("\n", " ").replace("\r", " ")
    if len(sanitized) > max_len:
        return sanitized[:max_len]
    return sanitized


def _resolve_user_scope(context: dict[str, Any] | None) -> str:
    if not isinstance(context, dict):
        return "anonymous"
    for candidate in ("user_id", "userId", "uid"):
        value = _normalize_scalar(context.get(candidate))
        if value:
            return value
    return "anonymous"


def _resolve_action(args: dict[str, Any] | None) -> str:
    if not isinstance(args, dict):
        return ""
    raw_action = args.get("action")
    if raw_action is None:
        return ""
    return str(raw_action).strip().lower()


def _resolve_invocation_kind(args: dict[str, Any] | None) -> str:
    if not isinstance(args, dict):
        return ""
    raw_kind = args.get("kind")
    if raw_kind is None and isinstance(args.get("request"), dict):
        raw_kind = args["request"].get("kind")
    if raw_kind is None and isinstance(args.get("params"), dict):
        raw_kind = args["params"].get("kind")
    if raw_kind is None:
        return ""
    return str(raw_kind).strip().lower()


def _is_browser_manual(manual: dict[str, Any] | None, tool_name: str | None = None) -> bool:
    names = {
        _normalize_scalar(tool_name),
        _normalize_scalar(manual.get("name")) if isinstance(manual, dict) else None,
    }
    if "browser" in names:
        return True
    metadata = manual.get("metadata") if isinstance(manual, dict) and isinstance(manual.get("metadata"), dict) else {}
    return _normalize_scalar(metadata.get("lock_scope")) in {
        "browser_session",
        "browser_user",  # legacy manifest compatibility
    }


_BROWSER_DIRECT_MUTATION_ACTIONS = frozenset(
    {
        "click",
        "double_click",
        "check",
        "uncheck",
        "type",
        "fill",
        "hover",
        "press",
        "key",
        "keydown",
        "keyup",
        "evaluate",
        "scrollintoview",
        "scroll",
        "mousewheel",
        "mousemove",
        "mousedown",
        "mouseup",
    }
)
_BROWSER_EXPLICIT_SESSION_KEYS = (
    "session_id",
    "browser_session_id",
    "surface_session_id",
    "viewport_id",
)
_BROWSER_REQUEST_KEYS = (
    "tool_call_id",
    "execution_id",
    "request_id",
    "trace_id",
)
_BROWSER_ISOLATED_RUNTIME_SELECTORS = frozenset(
    {
        "isolated",
        "ephemeral",
        "existing_session",
        "managed_persistent",
        "remote_cdp",
        "remote_proxy",
    }
)


def _first_normalized_value(mapping: dict[str, Any] | None, keys: tuple[str, ...]) -> str | None:
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        value = _normalize_scalar(mapping.get(key))
        if value is not None:
            return value
    return None


def _normalize_browser_lock_session_id(value: str) -> str:
    normalized = value
    while normalized.startswith("surface:"):
        normalized = normalized[len("surface:") :]
    if normalized.startswith("browser:"):
        normalized = normalized[len("browser:") :]
    return normalized


def _is_visible_browser_runtime_id(value: str) -> bool:
    return value.startswith(("chromium_browser:", "electron_browser:", "electron-browser:"))


def _browser_open_uses_isolated_lane(args: dict[str, Any] | None) -> bool:
    if not isinstance(args, dict):
        return False
    selector = _normalize_scalar(args.get("runtime") or args.get("runtime_mode"))
    if selector is not None:
        return selector.lower() in _BROWSER_ISOLATED_RUNTIME_SELECTORS
    return any(
        args.get(key) not in (None, False, "", {}, [])
        for key in ("profile", "cdp_url", "use_cloud", "stealth", "recording")
    )


def _resolve_browser_lock_target(
    args: dict[str, Any] | None,
    context: dict[str, Any] | None,
) -> tuple[str, str]:
    """Resolve the browser control lane without collapsing independent sessions.

    Explicit browser sessions serialize by exact session id. An implicit isolated
    open serializes by stable KAIT work-session namespace so two concurrent opens
    for one conversation single-flight while other conversations remain parallel.
    Implicit visible/default opens share the one visible browser lane per user.
    """

    explicit_session_id = _first_normalized_value(args, _BROWSER_EXPLICIT_SESSION_KEYS)
    if explicit_session_id is not None:
        runtime_session_id = _normalize_browser_lock_session_id(explicit_session_id)
        if _is_visible_browser_runtime_id(runtime_session_id):
            return "browser_visible", "shared"
        return "browser_session", runtime_session_id

    action = _resolve_action(args)
    if action in {"open", "start"}:
        if _browser_open_uses_isolated_lane(args):
            from kait_os_main.tools.handlers.browser.context import resolve_browser_workspace_id

            workspace_id = _normalize_scalar(resolve_browser_workspace_id(context))
            if workspace_id is not None:
                return "browser_workspace", workspace_id
            return "browser_request", _first_normalized_value(
                context,
                _BROWSER_REQUEST_KEYS,
            ) or "unscoped"
        return "browser_visible", "shared"
    if action == "navigate":
        # The browser handler normalizes session-less navigate(url) to a visible
        # open. Lock the same physical lane before that normalization occurs.
        return "browser_visible", "shared"

    return "browser_request", _first_normalized_value(
        context,
        _BROWSER_REQUEST_KEYS,
    ) or "unscoped"


def _browser_lock_key(
    *,
    args: dict[str, Any] | None,
    context: dict[str, Any] | None,
    user_scope: str,
) -> str:
    target_kind, target_id = _resolve_browser_lock_target(args, context)
    return f"user={user_scope}|scope=browser|{target_kind}={target_id}"


def is_mutating_tool_invocation(
    *,
    manual: dict[str, Any] | None,
    args: dict[str, Any] | None,
    tool_name: str | None = None,
) -> bool:
    action = _resolve_action(args)
    metadata = manual.get("metadata") if isinstance(manual, dict) and isinstance(manual.get("metadata"), dict) else {}
    declared_mutations = metadata.get("mutating_actions")
    if isinstance(declared_mutations, (list, tuple, set, frozenset)) and action:
        normalized_mutations = {
            normalized.lower()
            for value in declared_mutations
            if (normalized := _normalize_scalar(value, max_len=80))
        }
        return action in normalized_mutations
    if _is_mutating_action(action):
        return True
    if not _is_browser_manual(manual, tool_name=tool_name):
        return False
    if action in _BROWSER_DIRECT_MUTATION_ACTIONS:
        return True
    if action not in _BROWSER_MUTATING_TOP_ACTIONS:
        return False
    kind = _resolve_invocation_kind(args)
    if kind and kind in _BROWSER_READ_ONLY_SUBKINDS and action in {"act", "network", "storage", "record"}:
        return False
    return True


def _is_mutating_action(action: str) -> bool:
    return bool(action) and action in _MUTATING_ACTIONS


def is_mutating_tool_action(action: str) -> bool:
    if action is None:
        return False
    return _is_mutating_action(str(action).strip().lower())


def _resolve_timeout_ms(metadata: dict[str, Any]) -> int:
    raw = metadata.get("lock_timeout_ms", 30000)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 30000
    if value <= 0:
        return 0
    return min(value, 300000)


def _resolve_serial_execution_mode(metadata: dict[str, Any]) -> str:
    raw_mode = str(metadata.get("serial_execution_mode") or metadata.get("serial_mode") or "").strip().lower()
    if raw_mode in {"mutating", "mutating_only", "action_mutating"}:
        return _SERIAL_EXECUTION_MODE_MUTATING
    return _SERIAL_EXECUTION_MODE_ALL


def _is_action_lock_enabled(metadata: dict[str, Any]) -> bool:
    raw = metadata.get("action_lock_enabled")
    if raw is None:
        raw = metadata.get("disable_action_lock")
        if raw is None:
            return True
        return not bool(raw)
    return bool(raw)


def _resolve_serial_execution_scope(metadata: dict[str, Any]) -> str:
    raw_scope = str(
        metadata.get("serial_execution_scope")
        or metadata.get("serial_scope")
        or metadata.get("lock_scope_mode")
        or ""
    ).strip().lower()
    if raw_scope in {"process", "local", "inprocess"}:
        return _SERIAL_EXECUTION_SCOPE_PROCESS
    return _SERIAL_EXECUTION_SCOPE_DISTRIBUTED


def _resolve_lockable_arg_keys(metadata: dict[str, Any]) -> tuple[str, ...]:
    raw_keys = metadata.get("lock_arg_keys")
    if not isinstance(raw_keys, (list, tuple)):
        return _LOCKABLE_ARG_KEYS
    keys = tuple(
        normalized
        for value in raw_keys
        if (normalized := _normalize_scalar(value, max_len=80))
    )
    return keys or _LOCKABLE_ARG_KEYS


def _include_action_in_lock_key(metadata: dict[str, Any]) -> bool:
    return metadata.get("lock_include_action") is not False


def build_fallback_execution_lock_spec(
    *,
    manual: dict[str, Any],
    args: dict[str, Any] | None,
    context: dict[str, Any] | None,
    tool_name: str,
) -> ToolExecutionLockSpec | None:
    metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}

    action_lock_enabled = metadata.get("action_lock_enabled")
    if action_lock_enabled is None and "disable_action_lock" in metadata:
        action_lock_enabled = not bool(metadata.get("disable_action_lock"))
    if action_lock_enabled is None:
        action_lock_enabled = True

    force_db_lock = bool(metadata.get("force_db_lock"))
    serial_requested = bool(metadata.get("serial_execution") or metadata.get("mutates_state"))
    action = _resolve_action(args)
    action_is_mutating = (
        is_mutating_tool_invocation(manual=manual, args=args, tool_name=tool_name)
        if bool(action_lock_enabled)
        else False
    )

    serial_mode = _resolve_serial_execution_mode(metadata)
    lock_by_metadata = False
    if force_db_lock:
        lock_by_metadata = True
    elif serial_requested:
        if serial_mode == _SERIAL_EXECUTION_MODE_MUTATING:
            lock_by_metadata = bool(not action or action_is_mutating)
        else:
            lock_by_metadata = True

    if not lock_by_metadata and not action_is_mutating:
        return None

    distributed = False
    if lock_by_metadata and _resolve_serial_execution_scope(metadata) != _SERIAL_EXECUTION_SCOPE_PROCESS:
        distributed = metadata.get("distributed_lock") is not False

    timeout_ms = _resolve_timeout_ms(metadata)
    user_scope = _resolve_user_scope(context)
    tool_scope = _normalize_scalar(tool_name) or _normalize_scalar(manual.get("name")) or "unknown_tool"

    if _is_browser_manual(manual, tool_name=tool_name):
        return ToolExecutionLockSpec(
            key=_browser_lock_key(args=args, context=context, user_scope=user_scope),
            reason="fallback_serial_guard",
            timeout_ms=timeout_ms,
            distributed=distributed,
        )

    parts = [f"user={user_scope}", f"tool={tool_scope}"]
    if isinstance(args, dict):
        for key in _resolve_lockable_arg_keys(metadata):
            value = _normalize_scalar(args.get(key))
            if value:
                parts.append(f"{key}={value}")
    if action and _include_action_in_lock_key(metadata):
        parts.append(f"action={action}")

    record_path_usage(
        "execution_lock_policy",
        "tool_execution_lock",
        detail="fallback_serial_guard",
    )
    return ToolExecutionLockSpec(
        key="|".join(parts),
        reason="fallback_serial_guard",
        timeout_ms=timeout_ms,
        distributed=distributed,
    )


def resolve_tool_execution_lock_spec(
    *,
    manual: dict[str, Any],
    args: dict[str, Any] | None,
    context: dict[str, Any] | None,
    tool_name: str | None = None,
) -> ToolExecutionLockSpec | None:
    metadata = manual.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}

    action = _resolve_action(args)
    serial_by_action = is_mutating_tool_invocation(manual=manual, args=args, tool_name=tool_name) and _is_action_lock_enabled(metadata)
    serial_mode = _resolve_serial_execution_mode(metadata)
    serial_scope = _resolve_serial_execution_scope(metadata)

    serial_by_metadata = False
    if bool(metadata.get("force_db_lock")):
        serial_by_metadata = True
    elif bool(metadata.get("serial_execution") or metadata.get("mutates_state")):
        if serial_mode == _SERIAL_EXECUTION_MODE_MUTATING:
            serial_by_metadata = bool(not action or serial_by_action)
        else:
            serial_by_metadata = True

    if not serial_by_metadata and not serial_by_action:
        return None

    if serial_by_metadata:
        if serial_mode == _SERIAL_EXECUTION_MODE_MUTATING:
            reason = "metadata.serial_execution(mutating)"
        else:
            reason = "metadata.serial_execution"
    else:
        reason = "mutating_action"

    effective_tool_name = _normalize_scalar(tool_name) or _normalize_scalar(manual.get("name")) or "unknown_tool"
    user_scope = _resolve_user_scope(context)
    timeout_ms = _resolve_timeout_ms(metadata)
    distributed_enabled = False
    if serial_by_metadata and serial_scope == _SERIAL_EXECUTION_SCOPE_DISTRIBUTED:
        distributed_enabled = metadata.get("distributed_lock") is not False

    if _is_browser_manual(manual, tool_name=tool_name):
        return ToolExecutionLockSpec(
            key=_browser_lock_key(args=args, context=context, user_scope=user_scope),
            reason=reason,
            timeout_ms=timeout_ms,
            distributed=distributed_enabled,
        )

    parts = [f"user={user_scope}"]
    custom_scope = _normalize_scalar(metadata.get("lock_scope"))
    if custom_scope:
        parts.append("scope=global" if custom_scope.lower() == "global" else f"scope={custom_scope}")
    else:
        parts.append(f"tool={effective_tool_name}")
        if isinstance(args, dict):
            for key in _resolve_lockable_arg_keys(metadata):
                value = _normalize_scalar(args.get(key))
                if value:
                    parts.append(f"{key}={value}")
        if action and _include_action_in_lock_key(metadata):
            parts.append(f"action={action}")

    return ToolExecutionLockSpec(
        key="|".join(parts),
        reason=reason,
        timeout_ms=timeout_ms,
        distributed=distributed_enabled,
    )


__all__ = [
    "ToolExecutionLockSpec",
    "_normalize_scalar",
    "build_fallback_execution_lock_spec",
    "is_mutating_tool_action",
    "is_mutating_tool_invocation",
    "resolve_tool_execution_lock_spec",
]
