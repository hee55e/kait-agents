"""Runtime OAuth flow handlers: complete, poll, status, profiles, disconnect."""

from __future__ import annotations

from copy import deepcopy

import logging
import re
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi import HTTPException
from kait_os_main.schemas.provider_oauth_profile import (
    normalize_oauth_auth_mode,
    normalize_oauth_profile_id,
    normalize_oauth_provider,
)
from kait_os_main.schemas.user import User
from kait_os_main.services.oauth.flows.openai_codex_device import (
    is_codex_device_protocol,
    poll_codex_device_authorization,
)
from kait_os_main.services.oauth.provider_oauth_profile_service import ProviderOAuthProfileService
from kait_os_main.services.oauth.provider_oauth_service import ProviderOAuthService
from kait_os_main.services.system.user_env_service import UserEnvService
from sqlalchemy.ext.asyncio import AsyncSession

from ..contracts.models import (
    DevicePollRequest,
    DevicePollResponse,
    OAuthCancelRequest,
    OAuthCompleteRequest,
    OAuthProfileInfo,
    OAuthProfilesResponse,
    OAuthStatusResponse,
    ProviderOAuthProfileUpdate,
)
from ..core import state as oauth_state
from ..core.exchange import _apply_post_exchange, _exchange_authorization_code

logger = logging.getLogger(__name__)


def _validated_profile_id(profile_id: str | None) -> str | None:
    if profile_id is None:
        return None
    try:
        return normalize_oauth_profile_id(profile_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _state_expired(state_payload: dict[str, Any]) -> bool:
    expires_at = ProviderOAuthService._parse_int(state_payload.get("expires_at"))
    return bool(expires_at and int(time.time() * 1000) >= expires_at)


async def cancel_provider_oauth_logic(
    provider: str,
    payload: OAuthCancelRequest,
    user: User,
) -> dict[str, Any]:
    async with oauth_state._state_lock:
        state_payload = oauth_state._oauth_states.get(payload.state)
        if not state_payload:
            return {"success": True, "status": "expired"}
        if state_payload.get("user_id") != str(user.user_id):
            raise HTTPException(status_code=403, detail="Unauthorized OAuth state")
        if state_payload.get("provider") != provider:
            raise HTTPException(status_code=400, detail="Provider mismatch")
        oauth_state._oauth_states.pop(payload.state, None)
    return {"success": True, "status": "cancelled"}


async def complete_provider_oauth_logic(
    provider: str,
    payload: OAuthCompleteRequest,
    db: AsyncSession,
    user: User,
) -> dict[str, Any]:
    async with oauth_state._state_lock:
        state_payload = oauth_state._oauth_states.get(payload.state)

    if not state_payload:
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state")
    if state_payload.get("user_id") != str(user.user_id):
        raise HTTPException(status_code=403, detail="Unauthorized OAuth state")
    if state_payload.get("provider") != provider:
        raise HTTPException(status_code=400, detail="Provider mismatch")

    code = _extract_manual_authorization_code(payload.code) if payload.code else _extract_code_from_redirect(payload)
    if not code:
        raise HTTPException(status_code=400, detail="Missing authorization code")

    success = await _exchange_authorization_code(provider=provider, payload=state_payload, code=code, db=db)
    if not success:
        raise HTTPException(status_code=400, detail="OAuth token exchange failed")

    async with oauth_state._state_lock:
        oauth_state._oauth_states.pop(payload.state, None)

    return {"success": True}


def _extract_code_from_redirect(payload: OAuthCompleteRequest) -> str | None:
    if not payload.redirect_url:
        return None

    raw_value = payload.redirect_url.strip()
    if not raw_value:
        return None

    try:
        parsed = urlparse(raw_value)
        query_candidates = [parse_qs(parsed.query)]
        if parsed.fragment:
            query_candidates.append(parse_qs(parsed.fragment.lstrip("?")))
        if not parsed.scheme and not parsed.netloc and "=" in raw_value:
            query_candidates.append(parse_qs(raw_value.lstrip("?")))

        for query in query_candidates:
            error = (query.get("error") or [None])[0]
            if error:
                error_description = (query.get("error_description") or [None])[0]
                error_code = (query.get("error_code") or [None])[0]
                error_uri = (query.get("error_uri") or [None])[0]
                detail_parts = [f"error={error}"]
                if error_description:
                    detail_parts.append(f"description={error_description}")
                if error_code:
                    detail_parts.append(f"code={error_code}")
                if error_uri:
                    detail_parts.append(f"uri={error_uri}")
                raise HTTPException(status_code=400, detail=" / ".join(detail_parts))

            state_in_url = (query.get("state") or [None])[0]
            if state_in_url and state_in_url != payload.state:
                raise HTTPException(status_code=400, detail="OAuth state mismatch")

            code = (query.get("code") or [None])[0]
            if code:
                return code.strip()

        if parsed.scheme and parsed.netloc:
            return None

        return _extract_manual_authorization_code(raw_value)
    except HTTPException:
        raise
    except Exception:
        return _extract_manual_authorization_code(raw_value)


def _extract_manual_authorization_code(raw_value: str) -> str | None:
    candidate_source = raw_value.strip().strip('"').strip("'")
    if not candidate_source:
        return None

    parsed = urlparse(candidate_source)
    if parsed.scheme and parsed.netloc:
        for query in (parse_qs(parsed.query), parse_qs(parsed.fragment.lstrip("?"))):
            code = (query.get("code") or [None])[0]
            if code:
                return code.strip()
        return None

    if not parsed.scheme and not parsed.netloc and parsed.fragment:
        fragment_query = parse_qs(parsed.fragment.lstrip("?"))
        if fragment_query.get("code"):
            return (fragment_query.get("code") or [None])[0]
        candidate_source = parsed.path or candidate_source

    candidates = [
        candidate
        for candidate in re.findall(r"[A-Za-z0-9._~+/=-]{20,}", candidate_source)
        if _looks_like_manual_authorization_code_candidate(candidate)
    ]
    if candidates:
        return max(candidates, key=len)

    if any(ch.isspace() for ch in candidate_source):
        return None
    return candidate_source if _looks_like_manual_authorization_code_candidate(candidate_source) else None


def _looks_like_manual_authorization_code_candidate(candidate: str) -> bool:
    lower_candidate = candidate.lower()
    if re.search(r"\.(?:ps1|sh|bash|cmd|bat|exe|msi)(?:$|[/?#])", lower_candidate):
        return False
    if "://" in lower_candidate or "\\" in candidate:
        return False
    if "/" in candidate and "." in candidate:
        return False
    return True


async def poll_device_oauth_logic(
    provider: str,
    payload: DevicePollRequest,
    db: AsyncSession,
    user: User,
) -> DevicePollResponse:
    async with oauth_state._state_lock:
        state_payload = oauth_state._oauth_states.get(payload.state)

    if not state_payload:
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state")
    if state_payload.get("user_id") != str(user.user_id):
        raise HTTPException(status_code=403, detail="Unauthorized OAuth state")
    if state_payload.get("provider") != provider:
        raise HTTPException(status_code=400, detail="Provider mismatch")
    if _state_expired(state_payload):
        async with oauth_state._state_lock:
            oauth_state._oauth_states.pop(payload.state, None)
        return DevicePollResponse(status="error", message="device_auth_expired")

    config = state_payload.get("config") or {}
    token_url = state_payload.get("token_url")
    client_id = state_payload.get("client_id")
    client_secret = state_payload.get("client_secret")
    code_verifier = state_payload.get("code_verifier")
    device_code = state_payload.get("device_code")
    user_code = state_payload.get("user_code")

    if not token_url:
        raise HTTPException(status_code=400, detail="Token URL missing")

    if is_codex_device_protocol(config):
        now_ms = int(time.time() * 1000)
        async with oauth_state._state_lock:
            next_poll_at = ProviderOAuthService._parse_int(state_payload.get("next_poll_at")) or 0
            if now_ms < next_poll_at:
                retry_after = max(1, (next_poll_at - now_ms + 999) // 1000)
                return DevicePollResponse(
                    status="pending",
                    message="poll_interval_not_elapsed",
                    retry_after_seconds=retry_after,
                )
            interval_seconds = max(
                2,
                ProviderOAuthService._parse_int(state_payload.get("poll_interval"))
                or ProviderOAuthService._parse_int(config.get("default_interval_seconds"))
                or 5,
            )
            state_payload["next_poll_at"] = now_ms + interval_seconds * 1000
        device_auth_id = state_payload.get("device_auth_id")
        if not device_auth_id or not user_code:
            return DevicePollResponse(status="error", message="device_authorization_state_missing")
        poll_result = await poll_codex_device_authorization(
            config=config,
            device_auth_id=str(device_auth_id),
            user_code=str(user_code),
        )
        if poll_result.status != "success":
            if poll_result.retry_after_seconds:
                async with oauth_state._state_lock:
                    state_payload["next_poll_at"] = int(time.time() * 1000) + poll_result.retry_after_seconds * 1000
            return DevicePollResponse(
                status=poll_result.status,
                message=poll_result.message,
                retry_after_seconds=poll_result.retry_after_seconds,
            )
        if not poll_result.authorization_code:
            return DevicePollResponse(status="error", message="authorization_code_missing")

        if not poll_result.code_verifier:
            return DevicePollResponse(status="error", message="pkce_material_missing")
        state_payload["code_verifier"] = poll_result.code_verifier
        if poll_result.code_challenge:
            state_payload["code_challenge"] = poll_result.code_challenge

        success = await _exchange_authorization_code(
            provider=provider,
            payload=state_payload,
            code=poll_result.authorization_code,
            db=db,
        )
        if not success:
            return DevicePollResponse(status="error", message="token_exchange_failed")
        async with oauth_state._state_lock:
            oauth_state._oauth_states.pop(payload.state, None)
        return DevicePollResponse(status="success")


    grant_type = config.get("device_code_grant_type") or "urn:ietf:params:oauth:grant-type:device_code"
    device_code_param = config.get("device_code_param") or "device_code"
    if config.get("device_code_param") == "user_code":
        device_code_param = "user_code"

    token_payload: dict[str, Any] = {
        "grant_type": grant_type,
        "client_id": client_id,
        device_code_param: device_code if device_code_param == "device_code" else user_code,
    }
    if client_secret:
        token_payload["client_secret"] = client_secret
    if code_verifier:
        token_payload["code_verifier"] = code_verifier
    token_payload.update(config.get("token_params", {}) or {})

    data = await _poll_device_token_response(token_url=token_url, token_payload=token_payload, config=config)
    if isinstance(data, DevicePollResponse):
        return data

    token = ProviderOAuthService._parse_token_response(data, config)
    try:
        token = await _apply_post_exchange(provider, token, config)
    except Exception as exc:
        logger.error("OAuth post-exchange failed for %s: %s", provider, exc)
        return DevicePollResponse(status="error", message="post_exchange_failed")

    if not token.access_token:
        return DevicePollResponse(status="error", message="Token missing")

    profile_id = state_payload.get("profile_id")
    await ProviderOAuthService.store_tokens_async(
        db,
        user.user_id,
        provider,
        token,
        profile_id=profile_id,
        auth_mode=state_payload.get("auth_mode"),
    )

    async with oauth_state._state_lock:
        oauth_state._oauth_states.pop(payload.state, None)

    return DevicePollResponse(status="success", expires_at=token.expires_at)


async def _poll_device_token_response(
    *,
    token_url: str,
    token_payload: dict[str, Any],
    config: dict[str, Any],
) -> dict[str, Any] | DevicePollResponse:
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                token_url,
                data=token_payload,
                headers={"Accept": "application/json"},
                timeout=15,
            )
            raw_text = await resp.aread()
            try:
                data = resp.json()
            except Exception:
                data = {}

            if not resp.is_success:
                error = data.get("error") or data.get("error_description") or raw_text.decode(
                    "utf-8", errors="replace"
                )
                pending_errors = set(config.get("pending_errors", ["authorization_pending", "slow_down"]))
                if isinstance(error, str) and error in pending_errors:
                    return DevicePollResponse(status="pending", message=error)
                return DevicePollResponse(status="error", message=error or "device_code_error")
    except Exception as exc:
        return DevicePollResponse(status="error", message=str(exc))

    status_field = config.get("status_field") or "status"
    if status_field in data:
        status_value = data.get(status_field)
        if status_value == config.get("error_status_value", "error"):
            return DevicePollResponse(status="error", message="device_code_error")
        if status_value != config.get("success_status_value", "success"):
            return DevicePollResponse(status="pending", message=str(status_value))

    return data


async def provider_oauth_status_logic(
    provider: str,
    auth_mode: str | None,
    profile_id: str | None,
    db: AsyncSession,
    user: User,
) -> OAuthStatusResponse:
    profile_id = _validated_profile_id(profile_id)
    config = ProviderOAuthService.get_oauth_config(provider, auth_mode=auth_mode)
    if not config:
        raise HTTPException(status_code=404, detail="OAuth not supported")

    keys = ProviderOAuthService._get_env_keys_for_profile(provider, profile_id, auth_mode)
    access_token = await ProviderOAuthService.get_env_async(db, user.user_id, keys["access_token"])
    expires_at_raw = await ProviderOAuthService.get_env_async(db, user.user_id, keys["expires_at"])

    expires_at = ProviderOAuthService._parse_int(expires_at_raw)
    runtime_state = await ProviderOAuthService.get_oauth_runtime_state_async(
        db,
        user.user_id,
        provider,
        profile_id=profile_id,
        auth_mode=auth_mode,
    )
    now_ms = int(time.time() * 1000)
    expired = bool(expires_at and now_ms >= expires_at)

    return OAuthStatusResponse(
        provider=provider,
        connected=bool(access_token) and runtime_state.get("reauth_required") is not True,
        expires_at=expires_at,
        expired=expired,
        status=runtime_state.get("status") or ("expired" if expired else ("healthy" if access_token else "disconnected")),
        reauth_required=runtime_state.get("reauth_required") is True,
        error_code=runtime_state.get("error_code"),
    )


async def provider_oauth_profiles_logic(
    provider: str,
    auth_mode: str | None,
    db: AsyncSession,
    user: User,
) -> OAuthProfilesResponse:
    config = ProviderOAuthService.get_oauth_config(provider, auth_mode=auth_mode)
    if not config:
        raise HTTPException(status_code=404, detail="OAuth not supported")

    profiles = await ProviderOAuthService.list_profiles_async(db, user.user_id, provider, auth_mode=auth_mode)
    return OAuthProfilesResponse(
        provider=provider,
        profiles=[OAuthProfileInfo(**profile) for profile in profiles],
    )


async def provider_oauth_profile_update_logic(
    provider: str,
    auth_mode: str | None,
    profile_id: str,
    payload: ProviderOAuthProfileUpdate,
    db: AsyncSession,
    user: User,
):
    profile_id = _validated_profile_id(profile_id)
    assert profile_id is not None
    config = ProviderOAuthService.get_oauth_config(provider, auth_mode=auth_mode)
    if not config:
        raise HTTPException(status_code=404, detail="OAuth not supported")

    profiles = await ProviderOAuthService.list_profiles_async(db, user.user_id, provider, auth_mode=auth_mode)
    if profile_id not in {str(profile.get("id") or "default") for profile in profiles}:
        raise HTTPException(status_code=404, detail="OAuth profile not found")

    record = await ProviderOAuthProfileService.update_profile(
        db, user.user_id, provider, auth_mode, profile_id, payload
    )
    if record is None:
        raise HTTPException(status_code=404, detail="OAuth profile not found")
    return {
        "success": True,
        "profile": OAuthProfileInfo(
            id=record.profile_id,
            label=record.display_name,
            oauth_profile_id=record.oauth_profile_id,
            display_name=record.display_name,
            account_id=record.provider_account_id,
            enabled=record.enabled,
            priority=record.priority,
            note=record.note,
            provider_email=record.provider_email,
            last_connected_at=record.last_connected_at,
        ).model_dump(mode="json"),
    }


def _processor_oauth_scope_matches(
    config: Any,
    *,
    provider: str,
    auth_mode: str,
) -> bool:
    if not isinstance(config, dict):
        return False
    try:
        return (
            normalize_oauth_provider(config.get("provider")) == provider
            and normalize_oauth_auth_mode(config.get("auth_mode")) == auth_mode
        )
    except ValueError:
        return False


def _normalized_profile_id_or_none(value: Any) -> str | None:
    if not str(value or "").strip():
        return None
    try:
        return normalize_oauth_profile_id(str(value))
    except ValueError:
        return None


def _oauth_config_profile_ids(config: Any) -> set[str]:
    if not isinstance(config, dict):
        return set()
    profile_ids: set[str] = set()
    for key in ("oauth_profile_id", "oauth_selected_profile_id"):
        if profile_id := _normalized_profile_id_or_none(config.get(key)):
            profile_ids.add(profile_id)
    policy = config.get("oauth_account_policy")
    if isinstance(policy, dict):
        if anchor_profile_id := _normalized_profile_id_or_none(policy.get("anchor_profile_id")):
            profile_ids.add(anchor_profile_id)
        raw_profiles = policy.get("profiles")
        if isinstance(raw_profiles, list):
            for raw_profile in raw_profiles:
                if not isinstance(raw_profile, dict):
                    continue
                if profile_id := _normalized_profile_id_or_none(raw_profile.get("profile_id")):
                    profile_ids.add(profile_id)
    return profile_ids


def _rank_remaining_oauth_profiles(profiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    indexed_profiles = list(enumerate(profiles))
    return [
        profile
        for _, profile in sorted(
            indexed_profiles,
            key=lambda item: (
                -int(item[1].get("priority") or 0),
                item[0],
            ),
        )
    ]


def _replacement_oauth_profile_id(profiles: list[dict[str, Any]]) -> str | None:
    for profile in _rank_remaining_oauth_profiles(profiles):
        profile_id = _normalized_profile_id_or_none(profile.get("id"))
        if (
            profile_id
            and profile.get("enabled") is not False
            and profile.get("reauth_required") is not True
        ):
            return profile_id
    return None


def _reconcile_oauth_config_after_disconnect(
    config: Any,
    *,
    provider: str,
    auth_mode: str,
    removed_profile_ids: set[str],
    remaining_profiles: list[dict[str, Any]],
) -> tuple[Any, bool]:
    if not _processor_oauth_scope_matches(config, provider=provider, auth_mode=auth_mode):
        return config, False
    if not (_oauth_config_profile_ids(config) & removed_profile_ids):
        return config, False

    next_config = deepcopy(config)
    ranked_profiles = _rank_remaining_oauth_profiles(remaining_profiles)
    remaining_by_id = {
        profile_id: profile
        for profile in ranked_profiles
        if (profile_id := _normalized_profile_id_or_none(profile.get("id")))
    }
    remaining_ids = set(remaining_by_id)
    replacement_profile_id = _replacement_oauth_profile_id(ranked_profiles)

    if not remaining_ids:
        next_config.pop("oauth_profile_id", None)
        next_config.pop("oauth_selected_profile_id", None)
        next_config.pop("oauth_account_policy", None)
        return next_config, next_config != config

    selected_profile_id = _normalized_profile_id_or_none(next_config.get("oauth_profile_id"))
    if selected_profile_id not in remaining_ids:
        if replacement_profile_id:
            next_config["oauth_profile_id"] = replacement_profile_id
        else:
            next_config.pop("oauth_profile_id", None)

    if "oauth_selected_profile_id" in next_config:
        legacy_selected = _normalized_profile_id_or_none(next_config.get("oauth_selected_profile_id"))
        if legacy_selected not in remaining_ids:
            if replacement_profile_id:
                next_config["oauth_selected_profile_id"] = replacement_profile_id
            else:
                next_config.pop("oauth_selected_profile_id", None)

    raw_policy = next_config.get("oauth_account_policy")
    if isinstance(raw_policy, dict):
        next_policy = deepcopy(raw_policy)
        existing_by_id: dict[str, dict[str, Any]] = {}
        raw_profiles = next_policy.get("profiles")
        if isinstance(raw_profiles, list):
            for raw_profile in raw_profiles:
                if not isinstance(raw_profile, dict):
                    continue
                existing_id = _normalized_profile_id_or_none(raw_profile.get("profile_id"))
                if existing_id in remaining_ids and existing_id not in existing_by_id:
                    existing_by_id[existing_id] = deepcopy(raw_profile)

        reconciled_profiles: list[dict[str, Any]] = []
        for remaining_id, remaining_profile in remaining_by_id.items():
            policy_profile = existing_by_id.get(remaining_id, {"profile_id": remaining_id})
            policy_profile["profile_id"] = remaining_id
            policy_profile["enabled"] = (
                remaining_profile.get("enabled") is not False
                and remaining_profile.get("reauth_required") is not True
            )
            policy_profile["priority"] = int(remaining_profile.get("priority") or 0)
            reconciled_profiles.append(policy_profile)
        next_policy["profiles"] = reconciled_profiles

        strategy = str(next_policy.get("strategy") or "fixed").strip().lower()
        if strategy == "sticky_failover":
            anchor_profile_id = _normalized_profile_id_or_none(next_policy.get("anchor_profile_id"))
            if anchor_profile_id not in remaining_ids:
                anchor_profile_id = replacement_profile_id or reconciled_profiles[0]["profile_id"]
            next_policy["anchor_profile_id"] = anchor_profile_id
        else:
            next_policy.pop("anchor_profile_id", None)
        next_config["oauth_account_policy"] = next_policy

    return next_config, next_config != config


async def _reconcile_processor_oauth_configs(
    db: AsyncSession,
    *,
    user_id: Any,
    provider: str,
    auth_mode: str,
    removed_profile_ids: set[str],
    remaining_profiles: list[dict[str, Any]],
) -> int:
    from kait_os_main.db_models.cognitive_architecture import ProcessorUnit
    from sqlalchemy import select

    result = await db.execute(
        select(ProcessorUnit).where(ProcessorUnit.user_id == user_id).with_for_update()
    )
    updated_count = 0
    for processor in result.scalars().all():
        next_config, config_changed = _reconcile_oauth_config_after_disconnect(
            getattr(processor, "config", None),
            provider=provider,
            auth_mode=auth_mode,
            removed_profile_ids=removed_profile_ids,
            remaining_profiles=remaining_profiles,
        )

        presets_changed = False
        next_presets = deepcopy(getattr(processor, "config_presets", None))
        if isinstance(next_presets, list):
            for preset in next_presets:
                if not isinstance(preset, dict) or "config" not in preset:
                    continue
                next_preset_config, preset_changed = _reconcile_oauth_config_after_disconnect(
                    preset.get("config"),
                    provider=provider,
                    auth_mode=auth_mode,
                    removed_profile_ids=removed_profile_ids,
                    remaining_profiles=remaining_profiles,
                )
                if preset_changed:
                    preset["config"] = next_preset_config
                    presets_changed = True

        if config_changed:
            processor.config = next_config
        if presets_changed:
            processor.config_presets = next_presets
        if config_changed or presets_changed:
            updated_count += 1

    if updated_count:
        await db.flush()
    return updated_count


async def provider_oauth_disconnect_logic(
    provider: str,
    auth_mode: str | None,
    profile_id: str | None,
    db: AsyncSession,
    user: User,
) -> dict[str, Any]:
    profile_id = _validated_profile_id(profile_id)
    config = ProviderOAuthService.get_oauth_config(provider, auth_mode=auth_mode)
    if not config:
        raise HTTPException(status_code=404, detail="OAuth not supported")

    normalized_provider = normalize_oauth_provider(provider)
    normalized_auth_mode = normalize_oauth_auth_mode(
        ProviderOAuthService.resolve_oauth_auth_mode(normalized_provider, auth_mode)
    )
    profiles = await ProviderOAuthService.list_profiles_async(
        db,
        user.user_id,
        provider,
        auth_mode=auth_mode,
    )
    catalog_profile_ids = [
        profile_id_value
        for profile in profiles
        if (profile_id_value := _normalized_profile_id_or_none(profile.get("id")))
    ]
    profile_ids = [profile_id] if profile_id else (catalog_profile_ids or ["default"])
    removed_profile_ids = set(profile_ids)
    remaining_profiles = [
        profile
        for profile in profiles
        if _normalized_profile_id_or_none(profile.get("id")) not in removed_profile_ids
    ]

    reconciled_processor_count = await _reconcile_processor_oauth_configs(
        db,
        user_id=user.user_id,
        provider=normalized_provider,
        auth_mode=normalized_auth_mode,
        removed_profile_ids=removed_profile_ids,
        remaining_profiles=remaining_profiles,
    )

    for pid in profile_ids:
        keys = ProviderOAuthService._get_env_keys_for_profile(provider, pid, auth_mode)
        for key in keys.values():
            await UserEnvService.delete_env(
                db,
                user.user_id,
                key,
                commit=False,
                raise_on_error=True,
            )
        await ProviderOAuthProfileService.delete_profile_metadata(
            db, user.user_id, provider, auth_mode, pid
        )

    await ProviderOAuthProfileService.clear_lifecycle_state(
        db,
        user.user_id,
        provider,
        auth_mode,
        profile_id=profile_id,
    )
    await db.commit()
    UserEnvService._invalidate_request_user_env_cache(user.user_id)

    return {
        "success": True,
        "removed_profile_ids": sorted(removed_profile_ids),
        "remaining_profile_ids": sorted(
            profile_id_value
            for profile in remaining_profiles
            if (profile_id_value := _normalized_profile_id_or_none(profile.get("id")))
        ),
        "replacement_profile_id": _replacement_oauth_profile_id(remaining_profiles),
        "reconciled_processor_count": reconciled_processor_count,
    }


__all__ = [
    "cancel_provider_oauth_logic",
    "complete_provider_oauth_logic",
    "poll_device_oauth_logic",
    "provider_oauth_status_logic",
    "provider_oauth_profiles_logic",
    "provider_oauth_profile_update_logic",
    "provider_oauth_disconnect_logic",
]
