from __future__ import annotations

from typing import Any

_TOOL_AUTHORIZATION_CUSTOM_SETTINGS_KEY = "tool_authorization"

_LONG_INPUT_EXTERNALIZATION_CUSTOM_SETTINGS_KEY = "long_input_externalization"


def to_positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def to_timeout_int(value: Any) -> int | None:
    """Parse timeout seconds where 0 is a first-class unlimited value."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def get_executor_config_value(executor_config: Any, key: str) -> Any:
    if executor_config is None:
        return None
    if isinstance(executor_config, dict):
        return executor_config.get(key)
    raw_dict = getattr(executor_config, "__dict__", None)
    if isinstance(raw_dict, dict) and key in raw_dict:
        return raw_dict.get(key)
    try:
        return getattr(executor_config, key)
    except Exception:
        return None


def get_executor_custom_settings(executor_config: Any) -> dict[str, Any]:
    custom_settings = get_executor_config_value(executor_config, "custom_settings")
    return custom_settings if isinstance(custom_settings, dict) else {}



def get_long_input_externalization_settings(executor_config: Any) -> dict[str, Any]:
    """Return the untrusted persisted long-input namespace, if present.

    Canonical defaults, bounds, and validation remain owned by
    ``core.execution.long_input_policy`` rather than the free-form settings row.
    """

    custom_settings = get_executor_custom_settings(executor_config)
    settings = custom_settings.get(_LONG_INPUT_EXTERNALIZATION_CUSTOM_SETTINGS_KEY)
    return settings if isinstance(settings, dict) else {}


def resolve_executor_authorization_document(executor_config: Any) -> dict[str, Any] | None:
    """Resolve the trusted Owner document from a server-loaded config.

    ``None`` means no executor config was loaded at this boundary. A loaded
    config without a saved document gets the conservative revision-0 ``ask``
    default. Malformed persisted values fail closed in the canonical validator.
    """

    if executor_config is None:
        return None

    from kait_os_main.core.permissions.authorization_policy_document import (
        build_default_authorization_document,
        normalize_authorization_document,
    )

    custom_settings = get_executor_custom_settings(executor_config)
    if _TOOL_AUTHORIZATION_CUSTOM_SETTINGS_KEY not in custom_settings:
        return build_default_authorization_document()
    return normalize_authorization_document(
        custom_settings.get(_TOOL_AUTHORIZATION_CUSTOM_SETTINGS_KEY),
        require_digest=True,
    )


async def load_executor_authorization_document(db: Any, user_id: Any) -> dict[str, Any]:
    """Load one trusted document from the authenticated user's config row."""

    from kait_os_main.crud.user import crud_user_executor_config

    config = await crud_user_executor_config.get_user_config(db, user_id)
    if config is None:
        from kait_os_main.core.permissions.authorization_policy_document import (
            build_default_authorization_document,
        )

        return build_default_authorization_document()
    document = resolve_executor_authorization_document(config)
    if document is None:
        raise RuntimeError("tool_authorization_document_unavailable")
    return document


def resolve_executor_hitl_timeout_override(executor_config: Any) -> tuple[bool, int | None]:
    custom_settings = get_executor_custom_settings(executor_config)
    hitl_settings = custom_settings.get("hitl")
    hitl_timeout_from_group = hitl_settings.get("timeout_seconds") if isinstance(hitl_settings, dict) else None

    for candidate in (
        get_executor_config_value(executor_config, "hitl_timeout_seconds"),
        custom_settings.get("hitl_timeout_seconds"),
        hitl_timeout_from_group,
    ):
        if candidate is None:
            continue
        return True, to_positive_int(candidate)
    return False, None
