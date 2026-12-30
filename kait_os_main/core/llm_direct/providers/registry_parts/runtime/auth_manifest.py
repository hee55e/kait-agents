from __future__ import annotations

from typing import Any

from ..contracts import AUTH_METHOD_KINDS, AUTH_TYPE_KIND_MAP


def normalize_auth_method(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize a single auth method dict (non-destructive, minimal)."""
    if not isinstance(raw, dict):
        return None

    kind = str(raw.get("kind") or raw.get("type") or "").strip().lower()
    if not kind:
        return None
    if kind not in AUTH_METHOD_KINDS:
        kind = "custom"

    method_id = str(raw.get("id") or kind).strip()
    label = str(raw.get("label") or kind.replace("_", " ").title()).strip()

    normalized = dict(raw)
    normalized["kind"] = kind
    normalized["id"] = method_id
    normalized["label"] = label
    return normalized


def ensure_auth_methods(manifest: dict[str, Any]) -> None:
    """
    Ensure manifest has auth_methods (OpenClaw-compatible).
    - If manifest.auth_methods exists, normalize it.
    - Otherwise derive from auth_type / requires_connector.
    """
    if not isinstance(manifest, dict):
        return

    raw_methods = manifest.get("auth_methods")
    normalized_methods: list[dict[str, Any]] = []
    if isinstance(raw_methods, list):
        for raw in raw_methods:
            normalized = normalize_auth_method(raw)
            if normalized:
                normalized_methods.append(normalized)
        if normalized_methods:
            manifest["auth_methods"] = normalized_methods
            manifest.setdefault("auth_default", normalized_methods[0]["id"])
            return

    auth_type = str(manifest.get("auth_type") or "").strip().lower()
    requires_connector = manifest.get("requires_connector")

    if auth_type == "connector" or requires_connector:
        connector_id = str(requires_connector or "").strip() or None
        normalized_methods.append(
            {
                "id": "oauth",
                "label": "OAuth",
                "kind": "oauth",
                **({"connector_id": connector_id} if connector_id else {}),
            }
        )
        if manifest.get("allow_api_key_fallback", True):
            normalized_methods.append(
                {
                    "id": "api_key",
                    "label": "API Key",
                    "kind": "api_key",
                }
            )
    elif auth_type:
        kind = AUTH_TYPE_KIND_MAP.get(auth_type, "custom")
        normalized_methods.append(
            {
                "id": kind,
                "label": kind.replace("_", " ").title(),
                "kind": kind,
                "auth_type": auth_type,
            }
        )
    else:
        normalized_methods.append(
            {
                "id": "custom",
                "label": "Custom",
                "kind": "custom",
            }
        )

    manifest["auth_methods"] = normalized_methods
    manifest.setdefault("auth_default", normalized_methods[0]["id"])


def inject_auth_mode_option(manifest: dict[str, Any]) -> None:
    """Inject auth_mode select option based on auth_methods."""
    if not isinstance(manifest, dict):
        return
    methods = manifest.get("auth_methods") or []
    if not isinstance(methods, list):
        methods = []

    if len(methods) <= 1:
        options = manifest.get("config_options", [])
        manifest["config_options"] = [opt for opt in options if opt.get("key") != "auth_mode"]
        return

    auth_default = manifest.get("auth_default") or methods[0].get("id")
    options = [
        {
            "value": str(m.get("id")),
            "label": str(m.get("label") or m.get("id")).strip(),
        }
        for m in methods
        if m.get("id")
    ]

    config_options = manifest.get("config_options", [])
    updated = False
    for opt in config_options:
        if opt.get("key") == "auth_mode":
            opt["options"] = options
            opt["default"] = auth_default
            updated = True
            break
    if not updated:
        config_options.insert(
            0,
            {
                "key": "auth_mode",
                "type": "select",
                "label": "인증 방식",
                "description": "OAuth 또는 API 키 중 사용할 인증 방식을 선택합니다.",
                "options": options,
                "default": auth_default,
            },
        )
    manifest["config_options"] = config_options


def append_missing_core_config_options(
    manifest: dict[str, Any],
    core_config_options: list[dict[str, Any]],
) -> None:
    """Append mandatory core config options that are missing in manifest."""
    config_options = manifest.get("config_options")
    if not isinstance(config_options, list):
        config_options = []

    existing_keys = {opt.get("key") for opt in config_options if isinstance(opt, dict)}
    for core_opt in core_config_options:
        key = core_opt.get("key")
        if key and key not in existing_keys:
            config_options.append(dict(core_opt))

    manifest["config_options"] = config_options


def reorder_core_config_options_with_overrides(
    manifest: dict[str, Any],
    core_config_options: list[dict[str, Any]],
) -> None:
    """
    Rebuild config_options with core options first, while allowing manifest overrides.
    """
    original_options = manifest.get("config_options")
    if not isinstance(original_options, list):
        original_options = []

    manifest_opt_map = {
        opt["key"]: opt
        for opt in original_options
        if isinstance(opt, dict) and isinstance(opt.get("key"), str)
    }

    new_options: list[dict[str, Any]] = []
    core_keys: set[str] = set()
    for core_opt in core_config_options:
        key = core_opt.get("key")
        if not isinstance(key, str):
            continue
        core_keys.add(key)
        if key in manifest_opt_map:
            new_options.append({**core_opt, **manifest_opt_map[key]})
        else:
            new_options.append(dict(core_opt))

    for opt in original_options:
        if not isinstance(opt, dict):
            continue
        if opt.get("key") not in core_keys:
            new_options.append(opt)

    manifest["config_options"] = new_options
