"""Internal implementation package facade for provider OAuth router."""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORT_MAP: dict[str, tuple[str, str]] = {
    "OAuthStartRequest": ("contracts.models", "OAuthStartRequest"),
    "OAuthStartResponse": ("contracts.models", "OAuthStartResponse"),
    "OAuthCompleteRequest": ("contracts.models", "OAuthCompleteRequest"),
    "DevicePollRequest": ("contracts.models", "DevicePollRequest"),
    "DevicePollResponse": ("contracts.models", "DevicePollResponse"),
    "OAuthCancelRequest": ("contracts.models", "OAuthCancelRequest"),
    "OAuthStatusResponse": ("contracts.models", "OAuthStatusResponse"),
    "OAuthProfilesResponse": ("contracts.models", "OAuthProfilesResponse"),
    "ProviderOAuthProfileUpdate": ("contracts.models", "ProviderOAuthProfileUpdate"),
    "start_provider_oauth_logic": ("flows.start", "start_provider_oauth_logic"),
    "provider_oauth_callback_logic": ("flows.start", "provider_oauth_callback_logic"),
    "provider_oauth_last_error_logic": ("flows.start", "provider_oauth_last_error_logic"),
    "complete_provider_oauth_logic": ("flows.runtime", "complete_provider_oauth_logic"),
    "poll_device_oauth_logic": ("flows.runtime", "poll_device_oauth_logic"),
    "cancel_provider_oauth_logic": ("flows.runtime", "cancel_provider_oauth_logic"),
    "provider_oauth_status_logic": ("flows.runtime", "provider_oauth_status_logic"),
    "provider_oauth_profiles_logic": ("flows.runtime", "provider_oauth_profiles_logic"),
    "provider_oauth_profile_update_logic": ("flows.runtime", "provider_oauth_profile_update_logic"),
    "provider_oauth_disconnect_logic": ("flows.runtime", "provider_oauth_disconnect_logic"),
}

__all__ = [
    "OAuthStartRequest",
    "OAuthStartResponse",
    "OAuthCompleteRequest",
    "DevicePollRequest",
    "DevicePollResponse",
    "OAuthCancelRequest",
    "OAuthStatusResponse",
    "OAuthProfilesResponse",
    "ProviderOAuthProfileUpdate",
    "start_provider_oauth_logic",
    "provider_oauth_callback_logic",
    "provider_oauth_last_error_logic",
    "complete_provider_oauth_logic",
    "poll_device_oauth_logic",
    "cancel_provider_oauth_logic",
    "provider_oauth_status_logic",
    "provider_oauth_profiles_logic",
    "provider_oauth_profile_update_logic",
    "provider_oauth_disconnect_logic",
]


def __getattr__(name: str) -> Any:
    if name not in _EXPORT_MAP:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    module_rel, attr = _EXPORT_MAP[name]
    module = import_module(f"{__name__}.{module_rel}")
    value = getattr(module, attr)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(list(globals().keys()) + __all__)
