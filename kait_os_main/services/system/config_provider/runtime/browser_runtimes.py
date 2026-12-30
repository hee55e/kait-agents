"""What ``BROWSER_CONFIG.allowed_runtimes`` means for one browser tool call.

``native_connectors.py`` loads BROWSER_CONFIG and owns the per-action
allow/ask/deny policy. This module owns only the runtime list:

* empty list -> no runtime may be used. Every browser action is denied except
  closing a session the caller already holds (``BROWSER_RUNTIME_FREE_FAMILIES``),
  so an owner who switches every runtime off really switches the browser off.
* explicit ``runtime`` selector -> it must be in the list.
* a call that starts a new session without a selector -> it is judged against
  the runtime it resolves to (``DEFAULT_BROWSER_RUNTIME``).

A narrowed, non-empty list gates new sessions only. A session that is already
open on a runtime the owner later removed is not re-checked here, because a
session id does not tell this gate which runtime the session runs on.
"""

from __future__ import annotations

from collections.abc import Mapping

from kait_os_main.contracts.browser.public_action_policy import (
    normalize_browser_action_name,
    resolve_browser_action_policy_families,
)

from ..contracts import DEFAULT_BROWSER_RUNTIME

# Closing a session needs no runtime and only ends what the caller already
# holds. Refusing it would strand a session that was open before the owner
# blocked every runtime.
BROWSER_RUNTIME_FREE_FAMILIES = frozenset({"stop"})

# Existing-session aliases, read exactly where the browser shell reads them:
# the flat call and its ``request`` envelope, never ``params``
# (tools/handlers/browser/manager.py _resolve_browser_target_aliases_from_request).
_SESSION_TARGET_FIELDS = ("session_id", "browser_session_id", "surface_session_id", "viewport_id")
_NESTED_TARGET_KEYS = ("browser_session_id", "session_id", "surface_session_id", "viewport_id", "id", "value")


def _target_identifier(value: object) -> str | None:
    """Same coercion as the shell's ``_coerce_browser_text_identifier``."""
    if value is None:
        return None
    if isinstance(value, Mapping):
        for key in _NESTED_TARGET_KEYS:
            nested = _target_identifier(value.get(key))
            if nested is not None:
                return nested
        return None
    text = str(value).strip()
    return text or None


def browser_call_names_existing_session(tool_args: Mapping[str, object]) -> bool:
    request = tool_args.get("request")
    containers = (tool_args, request) if isinstance(request, Mapping) else (tool_args,)
    return any(
        _target_identifier(container.get(field_name)) is not None
        for container in containers
        for field_name in _SESSION_TARGET_FIELDS
    )


def browser_call_starts_new_session(action_name: str, tool_args: Mapping[str, object]) -> bool:
    """True when the shell starts a new session for this call.

    ``open`` that names an existing session attaches to it, whatever runtime it
    runs on. ``navigate`` with a URL and no session is promoted to ``open`` by the
    shell (manager._coerce_browser_action_from_model_shape), so it counts.
    """
    if browser_call_names_existing_session(tool_args):
        return False
    if action_name == "open":
        return True
    return action_name == "navigate" and bool(tool_args.get("url"))


def browser_allowed_runtimes_denial(
    allowed_runtimes: object,
    action_name: str | None,
    tool_args: Mapping[str, object],
) -> dict[str, object] | None:
    """Return the deny detail for this call, or None when the runtime list allows it."""
    allowed = {str(item) for item in allowed_runtimes} if isinstance(allowed_runtimes, (list, tuple, set, frozenset)) else set()
    subject = normalize_browser_action_name(action_name)
    runtime = str(tool_args.get("runtime") or "").strip().lower()
    if not allowed:
        families = resolve_browser_action_policy_families(subject)
        if families and all(family in BROWSER_RUNTIME_FREE_FAMILIES for family in families):
            return None
        return {"allowed_runtimes": [], "action": subject or None, "runtime": runtime or None}
    if runtime:
        return None if runtime in allowed else {"runtime": runtime}
    if DEFAULT_BROWSER_RUNTIME not in allowed and browser_call_starts_new_session(subject, tool_args):
        return {"runtime": DEFAULT_BROWSER_RUNTIME}
    return None


__all__ = [
    "BROWSER_RUNTIME_FREE_FAMILIES",
    "browser_allowed_runtimes_denial",
    "browser_call_names_existing_session",
    "browser_call_starts_new_session",
]
