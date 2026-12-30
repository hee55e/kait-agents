"""Provider credential projection SSOT.

This module intentionally does not store credentials.  It projects existing
provider manifests + UserEnvService + ProviderOAuthService state into a
Studio-friendly provider/account/API-key view.
"""

from __future__ import annotations

from collections import defaultdict
import os
from typing import Any
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.cognitive_architecture import ProcessorUnit
from kait_os_main.db_models.provider_oauth_account_affinity import ProviderOAuthAccountAffinity
from kait_os_main.services.oauth.provider_oauth_service import ProviderOAuthService
from kait_os_main.services.oauth.runtime import OAuthAccountRuntimeManager
from kait_os_main.services.oauth.runtime.rollout import get_oauth_multi_account_rollout
from kait_os_main.services.system.provider_manifest_catalog import (
    list_providers_by_type,
    load_provider_manifest,
)
from kait_os_main.services.system.user_env_service import UserEnvService

API_KEY_ACTION = "api_key_upsert"
API_KEY_DELETE_ACTION = "api_key_delete"
OAUTH_START_ACTION = "oauth_start"
OAUTH_DISCONNECT_ACTION = "oauth_disconnect"
DEVICE_CODE_START_ACTION = "device_code_start"
OAUTH_PROFILE_UPDATE_ACTION = "oauth_profile_update"
OAUTH_PROFILE_DISCONNECT_ACTION = "oauth_profile_disconnect"
OAUTH_PROFILE_REAUTH_ACTION = "oauth_profile_reauth"


def _as_str(value: Any, fallback: str = "") -> str:
    if value is None:
        return fallback
    normalized = str(value).strip()
    return normalized or fallback


def _normalize_auth_method(method: Any) -> dict[str, Any] | None:
    if not isinstance(method, dict):
        return None
    method_id = _as_str(method.get("id"))
    if not method_id:
        return None
    kind = _as_str(method.get("kind"), method_id).lower()
    normalized: dict[str, Any] = {
        "id": method_id,
        "kind": kind,
        "label": method.get("label") or method_id.replace("_", " ").title(),
    }
    env_key = _as_str(method.get("env_key"))
    if env_key:
        normalized["env_key"] = env_key
    return normalized


def _normalize_auth_methods(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    raw_methods = manifest.get("auth_methods")
    if not isinstance(raw_methods, list):
        return []
    methods: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw_method in raw_methods:
        method = _normalize_auth_method(raw_method)
        if not method:
            continue
        method_key = f"{method['id']}:{method.get('env_key', '')}"
        if method_key in seen:
            continue
        seen.add(method_key)
        methods.append(method)
    return methods


def _mask_env_entry(env_entry: dict[str, Any] | None) -> dict[str, Any] | None:
    if not env_entry:
        return None
    return {
        "key": env_entry.get("key"),
        "present": True,
        "value_masked": env_entry.get("value") or env_entry.get("value_masked") or "••••••••••••",
        "category": env_entry.get("category"),
        "label": env_entry.get("label"),
        "is_secret": bool(env_entry.get("is_secret")),
        "base_url": env_entry.get("base_url"),
        "updated_at": env_entry.get("updated_at"),
    }


def _build_api_key_projection(method: dict[str, Any], env_index: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    env_key = _as_str(method.get("env_key"))
    if not env_key:
        return None
    env_entry = env_index.get(env_key)
    return {
        "id": method["id"],
        "label": method.get("label") or "API Key",
        "kind": "api_key",
        "env_key": env_key,
        "present": env_entry is not None,
        "env": _mask_env_entry(env_entry),
        "actions": [API_KEY_ACTION, API_KEY_DELETE_ACTION],
    }


_TRUSTED_ACCOUNT_INSIGHTS_HOSTS = frozenset(
    {
        "developers.openai.com",
        "help.openai.com",
        "platform.openai.com",
        "status.openai.com",
    }
)


def _normalize_account_insights(manifest: dict[str, Any]) -> dict[str, Any]:
    raw = manifest.get("account_insights")
    if not isinstance(raw, dict):
        return {
            "account_info": False,
            "usage_summary": False,
            "quota_status": False,
            "subscription_info": False,
            "external_dashboard": False,
            "external_links": [],
        }
    from urllib.parse import urlparse

    links: list[dict[str, str]] = []
    for item in raw.get("external_links") or []:
        if not isinstance(item, dict):
            continue
        url = _as_str(item.get("url"))
        parsed = urlparse(url)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() not in _TRUSTED_ACCOUNT_INSIGHTS_HOSTS:
            continue
        links.append(
            {
                "id": _as_str(item.get("id"), "external_dashboard"),
                "label": _as_str(item.get("label"), "Open provider dashboard"),
                "url": url,
            }
        )
    return {
        "account_info": raw.get("account_info") is True,
        "usage_summary": raw.get("usage_summary") is True,
        "quota_status": raw.get("quota_status") is True,
        "subscription_info": raw.get("subscription_info") is True,
        "external_dashboard": raw.get("external_dashboard") is True and bool(links),
        "external_links": links,
    }


def _normalize_policy_profile_ids(policy: Any) -> list[str]:
    if not isinstance(policy, dict):
        return []
    result: list[str] = []
    for item in policy.get("profiles") or []:
        if not isinstance(item, dict) or item.get("enabled") is False:
            continue
        profile_id = _as_str(item.get("profile_id"))
        if profile_id and profile_id not in result:
            result.append(profile_id)
    return result


async def _load_oauth_account_insights(
    db: AsyncSession,
    user_id: UUID,
) -> dict[tuple[str, str, str], dict[str, Any]]:
    insights: dict[tuple[str, str, str], dict[str, Any]] = defaultdict(
        lambda: {
            "binding_count": 0,
            "fixed_binding_count": 0,
            "automatic_binding_count": 0,
            "binding_processors": [],
            "active_affinity_count": 0,
            "affinity_scope_counts": {},
            "failover_count": 0,
            "last_selected_at": None,
            "last_failover_at": None,
            "last_failover_from_profile_id": None,
        }
    )

    processor_rows = (
        await db.execute(
            select(ProcessorUnit).where(
                and_(
                    ProcessorUnit.user_id == user_id,
                    ProcessorUnit.processor_type == "llm",
                )
            )
        )
    ).scalars().all()
    for processor in processor_rows:
        config = processor.config if isinstance(processor.config, dict) else {}
        provider = _as_str(config.get("provider")).lower()
        auth_mode = _as_str(config.get("auth_mode") or config.get("auth_method"), "oauth")
        if not provider or not auth_mode:
            continue
        policy = config.get("oauth_account_policy")
        strategy = _as_str((policy or {}).get("strategy") if isinstance(policy, dict) else None, "fixed")
        profile_ids = _normalize_policy_profile_ids(policy)
        if not profile_ids:
            fixed_profile_id = _as_str(config.get("oauth_profile_id") or config.get("oauth_profile"))
            if fixed_profile_id:
                profile_ids = [fixed_profile_id]
        for profile_id in profile_ids:
            insight = insights[(provider, auth_mode, profile_id)]
            insight["binding_count"] += 1
            if strategy == "fixed":
                insight["fixed_binding_count"] += 1
            else:
                insight["automatic_binding_count"] += 1
            insight["binding_processors"].append(
                {
                    "processor_id": str(processor.processor_id),
                    "name": processor.name,
                    "strategy": strategy,
                }
            )

    affinity_rows = (
        await db.execute(
            select(ProviderOAuthAccountAffinity).where(ProviderOAuthAccountAffinity.user_id == user_id)
        )
    ).scalars().all()
    for affinity in affinity_rows:
        key = (affinity.provider, affinity.auth_mode, affinity.profile_id)
        insight = insights[key]
        insight["active_affinity_count"] += 1
        scope_counts = insight["affinity_scope_counts"]
        scope_counts[affinity.scope_type] = int(scope_counts.get(affinity.scope_type) or 0) + 1
        insight["failover_count"] += int(affinity.failover_count or 0)
        selected_at = affinity.last_selected_at or affinity.updated_at or affinity.created_at
        if selected_at and (insight["last_selected_at"] is None or selected_at > insight["last_selected_at"]):
            insight["last_selected_at"] = selected_at
        if affinity.last_failover_at and (
            insight["last_failover_at"] is None or affinity.last_failover_at > insight["last_failover_at"]
        ):
            insight["last_failover_at"] = affinity.last_failover_at
            insight["last_failover_from_profile_id"] = affinity.previous_profile_id

    for insight in insights.values():
        processors = insight["binding_processors"]
        processors.sort(key=lambda item: (str(item.get("name") or "").lower(), str(item.get("processor_id") or "")))
        for field in ("last_selected_at", "last_failover_at"):
            value = insight[field]
            if value is not None:
                insight[field] = value.isoformat().replace("+00:00", "Z")
    return dict(insights)


def _normalize_oauth_profile_projection(profile: Any) -> dict[str, Any] | None:
    """Whitelist non-secret OAuth account fields for the Studio read model."""
    if not isinstance(profile, dict):
        return None
    profile_id = _as_str(profile.get("id") or profile.get("profile_id"), "default")
    status = _as_str(profile.get("status"), "unknown")
    enabled = profile.get("enabled") is not False
    reauth_required = profile.get("reauth_required") is True
    expired = profile.get("expired") is True
    if reauth_required:
        status = "reauth_required"
    elif not enabled:
        status = "disabled"
    elif expired and status in {"", "unknown", "healthy"}:
        status = "expired"

    return {
        "id": profile_id,
        "oauth_profile_id": profile.get("oauth_profile_id"),
        "label": _as_str(profile.get("display_name") or profile.get("label"), profile_id),
        "display_name": _as_str(profile.get("display_name") or profile.get("label"), profile_id),
        "account_id": profile.get("account_id"),
        "provider_email": profile.get("provider_email"),
        "project_id": profile.get("project_id"),
        "expires_at": profile.get("expires_at"),
        "expired": expired,
        "enabled": enabled,
        "priority": int(profile.get("priority") or 0),
        "note": profile.get("note"),
        "status": status,
        "reauth_required": reauth_required,
        "error_code": profile.get("error_code"),
        "last_connected_at": profile.get("last_connected_at"),
        "actions": [
            OAUTH_PROFILE_UPDATE_ACTION,
            OAUTH_PROFILE_REAUTH_ACTION,
            OAUTH_PROFILE_DISCONNECT_ACTION,
        ],
    }


async def _build_oauth_projection(
    *,
    db: AsyncSession,
    user_id: UUID,
    provider: str,
    method: dict[str, Any],
    insights_by_profile: dict[tuple[str, str, str], dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    auth_mode = _as_str(method.get("id"))
    kind = _as_str(method.get("kind"), "oauth").lower()
    if kind not in {"oauth", "device_code"}:
        return None

    config = ProviderOAuthService.get_oauth_config(provider, auth_mode=auth_mode)
    if not config:
        return None

    try:
        raw_profiles = await ProviderOAuthService.list_profiles_async(db, user_id, provider, auth_mode=auth_mode)
        profiles: list[dict[str, Any]] = []
        for profile in raw_profiles:
            normalized = _normalize_oauth_profile_projection(profile)
            if normalized is None:
                continue
            try:
                runtime = await OAuthAccountRuntimeManager.snapshot(
                    db,
                    user_id,
                    provider,
                    auth_mode,
                    normalized["id"],
                    enabled=normalized.get("enabled") is not False,
                    durable_reauth_required=normalized.get("reauth_required") is True,
                )
                runtime_projection = runtime.as_dict()
                runtime_projection.pop("last_error_message", None)
                normalized["runtime"] = runtime_projection
                if runtime.status in {"cooldown", "reauth_required", "disabled"}:
                    normalized["status"] = runtime.status
            except Exception:
                normalized["runtime"] = {
                    "status": "unknown",
                    "unavailable": False,
                    "cooldown_until": None,
                    "last_error_code": None,
                    "last_used_at": None,
                    "last_success_at": None,
                    "last_failure_at": None,
                    "success_count": 0,
                    "failure_count": 0,
                    "backoff_level": 0,
                    "recent_requests": {},
                    "model_states": {},
                }
            normalized["insights"] = dict(
                (insights_by_profile or {}).get((provider, auth_mode, normalized["id"]))
                or {
                    "binding_count": 0,
                    "fixed_binding_count": 0,
                    "automatic_binding_count": 0,
                    "binding_processors": [],
                    "active_affinity_count": 0,
                    "affinity_scope_counts": {},
                    "failover_count": 0,
                    "last_selected_at": None,
                    "last_failover_at": None,
                    "last_failover_from_profile_id": None,
                }
            )
            profiles.append(normalized)
    except Exception:
        profiles = []

    actions = [OAUTH_START_ACTION, OAUTH_DISCONNECT_ACTION]
    flow = _as_str(config.get("flow"), kind)
    if kind == "device_code" or flow in {"device_code", "codex_device_code"}:
        actions.append(DEVICE_CODE_START_ACTION)

    return {
        "id": auth_mode,
        "label": method.get("label") or auth_mode.replace("_", " ").title(),
        "kind": kind,
        "flow": flow,
        "connected": bool(profiles),
        "profile_count": len(profiles),
        "available_profile_count": sum(
            1
            for profile in profiles
            if profile.get("enabled") is not False
            and profile.get("reauth_required") is not True
            and profile.get("expired") is not True
            and not bool((profile.get("runtime") or {}).get("unavailable"))
        ),
        "profiles": profiles,
        "actions": actions,
    }


def _resolve_status(api_keys: list[dict[str, Any]], oauth_accounts: list[dict[str, Any]]) -> str:
    api_connected = any(item.get("present") for item in api_keys)
    oauth_profiles = [profile for account in oauth_accounts for profile in account.get("profiles", [])]
    oauth_available = [
        profile
        for profile in oauth_profiles
        if profile.get("enabled") is not False
        and profile.get("reauth_required") is not True
        and profile.get("expired") is not True
        and not bool((profile.get("runtime") or {}).get("unavailable"))
    ]
    oauth_connected = bool(oauth_profiles)
    if not api_connected and not oauth_connected:
        return "missing"
    if oauth_profiles and not oauth_available:
        if any(profile.get("reauth_required") for profile in oauth_profiles):
            return "reauth_required" if not api_connected else "partially_connected"
        if all(profile.get("enabled") is False for profile in oauth_profiles):
            return "disabled" if not api_connected else "partially_connected"
        return "expired" if not api_connected else "partially_connected"
    if api_connected or oauth_available:
        return "connected"
    return "missing"


def _projection_groups(api_keys: list[dict[str, Any]], oauth_accounts: list[dict[str, Any]]) -> list[str]:
    groups: list[str] = []
    if oauth_accounts:
        groups.append("accounts")
    if api_keys:
        groups.append("api_keys")
    return groups or ["advanced"]


async def build_provider_credentials_projection(db: AsyncSession, user_id: UUID) -> dict[str, Any]:
    """Build the provider credential projection for KAIT Studio."""

    env_result = await UserEnvService.list_env(db=db, user_id=user_id, include_secrets=False)
    env_variables = env_result.get("variables") if isinstance(env_result, dict) else []
    env_index = {
        _as_str(item.get("key")): item
        for item in env_variables
        if isinstance(item, dict) and _as_str(item.get("key"))
    }

    rollout = get_oauth_multi_account_rollout()
    oauth_insights = await _load_oauth_account_insights(db, user_id) if rollout.operational_insights_enabled else {}
    providers: list[dict[str, Any]] = []
    for summary in list_providers_by_type("llm"):
        provider = _as_str(summary.get("provider") or summary.get("name"))
        if not provider:
            continue
        manifest = load_provider_manifest(provider, "llm") or {}
        if manifest.get("hidden"):
            continue

        auth_methods = _normalize_auth_methods(manifest)
        api_keys = [
            item
            for method in auth_methods
            if method.get("kind") == "api_key"
            for item in [_build_api_key_projection(method, env_index)]
            if item is not None
        ]
        oauth_accounts: list[dict[str, Any]] = []
        for method in auth_methods:
            if method.get("kind") not in {"oauth", "device_code"}:
                continue
            oauth_projection = await _build_oauth_projection(
                db=db,
                user_id=user_id,
                provider=provider,
                method=method,
                insights_by_profile=oauth_insights,
            )
            if oauth_projection:
                oauth_accounts.append(oauth_projection)

        status = _resolve_status(api_keys, oauth_accounts)
        groups = _projection_groups(api_keys, oauth_accounts)
        providers.append(
            {
                "provider": provider,
                "display_name": manifest.get("display_name") or summary.get("display_name") or provider,
                "description": manifest.get("description") or summary.get("description") or "",
                "icon": manifest.get("icon") or summary.get("icon") or "cpu",
                "color": manifest.get("color") or summary.get("color") or "#888888",
                "family": "llm",
                "base_provider": manifest.get("base_provider"),
                "default_base_url": manifest.get("default_base_url"),
                "auth_default": manifest.get("auth_default"),
                "auth_methods": auth_methods,

                "account_insights": _normalize_account_insights(manifest),
                "oauth_multi_account_rollout": rollout.as_dict(),
                "api_keys": api_keys,
                "oauth_accounts": oauth_accounts,
                "groups": groups,
                "status": status,
                "connected": status in {"connected", "partially_connected"},
            }
        )

    providers.sort(key=lambda item: ("missing" if item.get("status") == "missing" else "connected", str(item.get("display_name", "")).lower()))
    return {
        "providers": providers,
        "groups": {
            "accounts": sum(1 for item in providers if "accounts" in item.get("groups", [])),
            "api_keys": sum(1 for item in providers if "api_keys" in item.get("groups", [])),
            "advanced": len(env_index),
        },
        "advanced_env_count": len(env_index),
    }


async def build_provider_availability_index(
    db: AsyncSession,
    user_id: UUID,
    providers: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Project whether LLM providers are usable now without exposing secrets."""

    env_result = await UserEnvService.list_env(db=db, user_id=user_id, include_secrets=False)
    env_variables = env_result.get("variables") if isinstance(env_result, dict) else []
    env_keys = {
        _as_str(item.get("key"))
        for item in env_variables
        if isinstance(item, dict) and _as_str(item.get("key"))
    }
    requested = providers or [
        _as_str(item.get("provider") or item.get("name"))
        for item in list_providers_by_type("llm")
    ]
    result: dict[str, dict[str, Any]] = {}
    for raw_provider in requested:
        provider = _as_str(raw_provider).lower()
        if not provider or provider in result:
            continue
        manifest = load_provider_manifest(provider, "llm") or {}
        methods = _normalize_auth_methods(manifest)
        if not methods:
            result[provider] = {"status": "available", "auth": ["none"]}
            continue

        ready_auth: list[str] = []
        setup: list[str] = []
        oauth_profiles_found = False
        oauth_profiles_unusable = False
        for method in methods:
            kind = _as_str(method.get("kind"), method.get("id")).lower()
            method_id = _as_str(method.get("id"), kind)
            if kind == "api_key":
                env_key = _as_str(method.get("env_key"))
                if env_key and (env_key in env_keys or bool(os.getenv(env_key))):
                    ready_auth.append("api_key")
                elif env_key:
                    setup.append(env_key)
                continue
            if kind not in {"oauth", "device_code"}:
                continue
            try:
                profiles = await ProviderOAuthService.list_profiles_async(
                    db,
                    user_id,
                    provider,
                    auth_mode=method_id,
                )
            except Exception:
                profiles = []
            if profiles:
                oauth_profiles_found = True
            available_profiles = [
                profile
                for profile in profiles
                if profile.get("enabled") is not False
                and profile.get("expired") is not True
                and profile.get("reauth_required") is not True
                and _as_str(profile.get("status"), "healthy") not in {"disabled", "expired", "reauth_required"}
            ]
            if available_profiles:
                ready_auth.append(method_id)
            elif profiles:
                oauth_profiles_unusable = True
            setup_label = "OAuth" if kind == "oauth" else "device OAuth"
            if setup_label not in setup:
                setup.append(setup_label)

        if ready_auth:
            result[provider] = {"status": "available", "auth": list(dict.fromkeys(ready_auth))}
            continue
        status = "unavailable" if oauth_profiles_found and oauth_profiles_unusable else "setup_required"
        item: dict[str, Any] = {"status": status}
        if setup:
            item["setup"] = setup
        result[provider] = item
    return result


__all__ = ["build_provider_availability_index", "build_provider_credentials_projection"]
