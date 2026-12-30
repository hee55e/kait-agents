"""Read-only OAuth account binding preview for creation and readiness surfaces.

This module never reads or copies token material. It composes the durable OAuth
profile inventory with the runtime health owner and emits only logical profile
references already understood by LLMFactory/OAuthAccountSelector.
"""

from __future__ import annotations

from typing import Any, Mapping
from uuid import UUID

from kait_os_main.services.oauth.provider_oauth_service import ProviderOAuthService
from kait_os_main.services.oauth.runtime.manager import OAuthAccountRuntimeManager
from kait_os_main.services.oauth.runtime.rollout import get_oauth_multi_account_rollout
from kait_os_main.services.oauth.runtime.selector import OAuthAccountSelectionPolicy

_UNUSABLE_PROFILE_STATUSES = {"disabled", "expired", "reauth_required"}


def _profile_id(profile: Mapping[str, Any]) -> str:
    return str(profile.get("id") or profile.get("profile_id") or "default").strip() or "default"


def _configured_profile_ids(
    policy: OAuthAccountSelectionPolicy,
    *,
    legacy_profile_id: str | None,
) -> list[str]:
    if policy.profiles:
        return list(dict.fromkeys(str(item.profile_id) for item in policy.profiles))
    if legacy_profile_id:
        return [str(legacy_profile_id)]
    return []


def _selectable_configured_profile_ids(
    policy: OAuthAccountSelectionPolicy,
    *,
    legacy_profile_id: str | None,
    available_by_id: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    profiles = list(policy.profiles)
    if policy.strategy == "fixed":
        if profiles:
            first = profiles[0]
            return [first.profile_id] if first.enabled and first.profile_id in available_by_id else []
        return [legacy_profile_id] if legacy_profile_id and legacy_profile_id in available_by_id else []
    return [
        item.profile_id
        for item in profiles
        if item.enabled and item.profile_id in available_by_id
    ]


async def preview_oauth_account_binding(
    *,
    db: Any,
    user_id: UUID,
    provider: str,
    auth_mode: str,
    model: str | None,
    processor_config: Mapping[str, Any] | None = None,
    auto_materialize: bool = False,
) -> dict[str, Any]:
    """Return a selector-compatible non-secret binding preview.

    Existing fixed/policy bindings are validated exactly. When no binding exists,
    ``auto_materialize`` may create a fixed reference or a fill-first policy from
    the authenticated user's currently selectable accounts.
    """

    config = dict(processor_config or {})
    try:
        raw_profiles = await ProviderOAuthService.list_profiles_async(
            db,
            user_id,
            provider,
            auth_mode=auth_mode,
        )
    except Exception:
        return {
            "ready": False,
            "issue": "OAuth account inventory is unavailable for the selected provider and authentication method.",
            "config": {},
            "selection": None,
        }

    available: list[dict[str, Any]] = []
    for raw_profile in raw_profiles:
        if not isinstance(raw_profile, Mapping):
            continue
        profile = dict(raw_profile)
        profile_id = _profile_id(profile)
        enabled = profile.get("enabled") is not False
        durable_reauth_required = profile.get("reauth_required") is True
        expired = profile.get("expired") is True
        status = str(profile.get("status") or "healthy").strip().lower()
        if not enabled or durable_reauth_required or expired or status in _UNUSABLE_PROFILE_STATUSES:
            continue
        try:
            runtime = await OAuthAccountRuntimeManager.snapshot(
                db,
                user_id,
                provider,
                auth_mode,
                profile_id,
                enabled=enabled,
                durable_reauth_required=durable_reauth_required,
                model=model,
            )
        except Exception:
            # Creation/readiness must fail closed for a profile whose runtime state
            # cannot be established; projection-only unknown is not execution proof.
            continue
        if runtime.unavailable:
            continue
        available.append(
            {
                "profile_id": profile_id,
                "priority": int(profile.get("priority") or 0),
                "provider_account_id": str(profile.get("account_id") or ""),
                "oauth_profile_uuid": str(profile.get("oauth_profile_id") or ""),
                "runtime_status": runtime.status,
            }
        )

    available.sort(
        key=lambda item: (
            -int(item["priority"]),
            str(item["provider_account_id"]),
            str(item["profile_id"]),
            str(item["oauth_profile_uuid"]),
        )
    )
    available_by_id = {str(item["profile_id"]): item for item in available}

    raw_policy = config.get("oauth_account_policy")
    legacy_profile_id = str(config.get("oauth_profile_id") or config.get("oauth_profile") or "").strip() or None
    if isinstance(raw_policy, Mapping) or legacy_profile_id:
        try:
            policy = OAuthAccountSelectionPolicy.from_config(
                dict(raw_policy) if isinstance(raw_policy, Mapping) else None,
                legacy_profile_id=legacy_profile_id,
            )
        except Exception:
            return {
                "ready": False,
                "issue": "The configured OAuth account selection policy is invalid.",
                "config": {},
                "selection": None,
            }
        configured_ids = _configured_profile_ids(policy, legacy_profile_id=legacy_profile_id)
        selectable_ids = _selectable_configured_profile_ids(
            policy,
            legacy_profile_id=legacy_profile_id,
            available_by_id=available_by_id,
        )
        if not selectable_ids:
            return {
                "ready": False,
                "issue": "The configured OAuth account reference cannot select an enabled runtime-available account.",
                "config": {},
                "selection": {
                    "strategy": policy.strategy,
                    "profile_ids": configured_ids,
                    "selectable_profile_count": 0,
                },
            }
        binding_config = (
            {"oauth_account_policy": dict(raw_policy)}
            if isinstance(raw_policy, Mapping)
            else {"oauth_profile_id": selectable_ids[0]}
        )
        return {
            "ready": True,
            "issue": None,
            "config": binding_config,
            "selection": {
                "strategy": policy.strategy,
                "profile_ids": configured_ids,
                "selectable_profile_count": len(selectable_ids),
            },
        }

    if not auto_materialize:
        return {
            "ready": False,
            "issue": "OAuth authentication is selected, but no account reference or selection policy is configured.",
            "config": {},
            "selection": None,
        }
    if not available:
        return {
            "ready": False,
            "issue": "No enabled runtime-available OAuth account matches the selected provider, authentication method, and model.",
            "config": {},
            "selection": None,
        }

    profile_ids = [str(item["profile_id"]) for item in available]
    rollout = get_oauth_multi_account_rollout()
    if len(profile_ids) == 1 or not rollout.automatic_selection_enabled:
        binding_config = {"oauth_profile_id": profile_ids[0]}
        strategy = "fixed"
        selected_ids = profile_ids[:1]
    else:
        binding_config = {
            "oauth_account_policy": {
                "strategy": "fill_first",
                "profiles": [{"profile_id": profile_id} for profile_id in profile_ids],
                "session_affinity": True,
            }
        }
        strategy = "fill_first"
        selected_ids = profile_ids

    return {
        "ready": True,
        "issue": None,
        "config": binding_config,
        "selection": {
            "strategy": strategy,
            "profile_ids": selected_ids,
            "selectable_profile_count": len(selected_ids),
        },
    }


__all__ = ["preview_oauth_account_binding"]
