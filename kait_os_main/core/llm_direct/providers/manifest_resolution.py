"""Auth-aware provider manifest resolution owned by the Direct LLM layer.

The origin manifest owns public profile identity and auth-specific entry maps.
A visible auth transport override may own the capability entries; a hidden
transport remains a transport detail and does not erase the origin profile's
model/config catalog. Callers supply manifest loading so this module stays
independent from router and service owners.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable

from kait_os_main.utils.json_utils import clone_json_value

ManifestLoader = Callable[[str], dict[str, Any] | None]
DEFAULT_AUTH_ENTRY_KEYS = (
    "supported_models",
    "retired_models",
    "config_options",
    "native_tools",
)


def normalize_auth_mode(value: Any) -> str | None:
    normalized = str(value or "").strip().lower()
    return normalized or None


def entry_applies_to_auth_mode(entry: Any, auth_mode: str | None) -> bool:
    selected_auth = normalize_auth_mode(auth_mode)
    if selected_auth is None or not isinstance(entry, dict):
        return True

    raw_modes = entry.get("applies_to_auth_modes")
    if not isinstance(raw_modes, list) or not raw_modes:
        return True

    allowed = {
        normalized
        for raw_mode in raw_modes
        if (normalized := normalize_auth_mode(raw_mode)) is not None
    }
    return selected_auth in allowed


@dataclass(frozen=True, slots=True)
class AuthResolvedProviderManifest:
    auth_mode: str | None
    origin_provider: str
    transport_provider: str
    manifest: dict[str, Any]
    transport_manifest: dict[str, Any]
    visible_transport_override: bool


def resolve_provider_manifest_for_auth_mode(
    manifest: dict[str, Any] | None,
    *,
    auth_mode: str | None = None,
    load_manifest: ManifestLoader | None = None,
    entry_keys: Iterable[str] = DEFAULT_AUTH_ENTRY_KEYS,
) -> AuthResolvedProviderManifest:
    """Resolve provider capability entries for one exact auth mode.

    ``supported_models_by_auth_mode`` and sibling maps on the origin manifest
    take precedence. Otherwise a visible transport override may supply entries;
    hidden transport manifests remain endpoint/runtime details and the origin
    entries are filtered by ``applies_to_auth_modes``.
    """

    origin_manifest = clone_json_value(manifest) if isinstance(manifest, dict) else {}
    origin_provider = str(origin_manifest.get("provider") or "").strip().lower()
    selected_auth = normalize_auth_mode(auth_mode) or normalize_auth_mode(origin_manifest.get("auth_default"))

    override_provider = ""
    raw_overrides = origin_manifest.get("auth_mode_provider_overrides")
    if selected_auth and isinstance(raw_overrides, dict):
        override_provider = str(raw_overrides.get(selected_auth) or "").strip().lower()

    loaded_override = load_manifest(override_provider) if override_provider and load_manifest else None
    transport_manifest = clone_json_value(loaded_override) if isinstance(loaded_override, dict) else {}
    transport_provider = str(transport_manifest.get("provider") or override_provider or origin_provider).strip().lower()
    visible_override = bool(transport_manifest) and not bool(transport_manifest.get("hidden"))
    capability_source = transport_manifest if visible_override else origin_manifest
    resolved_manifest = clone_json_value(capability_source)

    for entry_key in entry_keys:
        resolved_entries: list[Any] | None = None
        if selected_auth:
            raw_by_mode = origin_manifest.get(f"{entry_key}_by_auth_mode")
            if isinstance(raw_by_mode, dict):
                mode_entries = raw_by_mode.get(selected_auth)
                if isinstance(mode_entries, list):
                    resolved_entries = clone_json_value(mode_entries)

        if resolved_entries is None:
            raw_entries = capability_source.get(entry_key)
            if isinstance(raw_entries, list):
                resolved_entries = [
                    clone_json_value(entry)
                    for entry in raw_entries
                    if entry_applies_to_auth_mode(entry, selected_auth)
                ]

        if resolved_entries is not None:
            resolved_manifest[entry_key] = resolved_entries

    resolved_manifest["auth_mode"] = selected_auth
    return AuthResolvedProviderManifest(
        auth_mode=selected_auth,
        origin_provider=origin_provider,
        transport_provider=transport_provider,
        manifest=resolved_manifest,
        transport_manifest=transport_manifest,
        visible_transport_override=visible_override,
    )


__all__ = [
    "AuthResolvedProviderManifest",
    "DEFAULT_AUTH_ENTRY_KEYS",
    "entry_applies_to_auth_mode",
    "normalize_auth_mode",
    "resolve_provider_manifest_for_auth_mode",
]
