from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import UUID

from kait_os_main.core.common.secret_classifier import scan_value
from kait_os_main.core.common.uuid_utils import resolve_user_uuid
from kait_os_main.core.runtime.env_alias_context import normalize_env_key_alias_overrides
from kait_os_main.core.runtime.service_ports import get_user_env_service
from kait_os_main.tools.utcp_locator import find_utcp_tool_manifest

_ENV_EXPR_RE = re.compile(r"\$\{env\.([A-Za-z_][A-Za-z0-9_]*)\}")


@dataclass(frozen=True, slots=True)
class GenerateCredentialRequirement:
    env_keys: tuple[str, ...]
    mode: str = "all"
    source: str = "manual"


def _normalize_env_key(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _dedupe_env_keys(values: list[Any] | tuple[Any, ...] | set[Any]) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        key = _normalize_env_key(value)
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(key)
    return tuple(result)



def _extract_metadata(manual: Mapping[str, Any]) -> dict[str, Any]:
    metadata = manual.get("metadata")
    return dict(metadata) if isinstance(metadata, Mapping) else {}


def _extract_env_template_keys(value: Any) -> set[str]:
    try:
        text = json.dumps(value, ensure_ascii=False)
    except Exception:
        text = str(value)
    return set(_ENV_EXPR_RE.findall(text))


@lru_cache(maxsize=256)
def _manual_path_by_name(name: str) -> Path | None:
    return find_utcp_tool_manifest(name)


@lru_cache(maxsize=256)
def _manual_file_payload(name: str) -> dict[str, Any]:
    path = _manual_path_by_name(name)
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _collect_manual_env_keys(manual_name: str) -> tuple[str, ...]:
    manual = _manual_file_payload(manual_name)
    metadata = _extract_metadata(manual)

    env_keys: list[Any] = []
    raw_env_keys = manual.get("env_keys")
    if isinstance(raw_env_keys, (list, tuple, set)):
        env_keys.extend(raw_env_keys)
    env_keys.extend(sorted(_extract_env_template_keys(manual)))

    for metadata_key in ("credential_env_fallbacks", "env_fallbacks", "required_env", "required_env_keys"):
        value = metadata.get(metadata_key)
        if isinstance(value, (list, tuple, set)):
            env_keys.extend(value)

    download_auth = metadata.get("download_auth")
    if isinstance(download_auth, Mapping):
        env_keys.append(download_auth.get("env_key"))

    return _dedupe_env_keys(env_keys)


def _provider_alias_groups(env_keys: tuple[str, ...], metadata: Mapping[str, Any]) -> list[GenerateCredentialRequirement]:
    keys = set(env_keys)
    groups: list[GenerateCredentialRequirement] = []

    if {"GOOGLE_API_KEY", "GEMINI_API_KEY"} & keys:
        groups.append(GenerateCredentialRequirement(("GOOGLE_API_KEY", "GEMINI_API_KEY"), mode="any", source="google_api_key_alias"))
    if {"XAI_OAUTH_ACCESS_TOKEN", "XAI_API_KEY"} & keys:
        groups.append(GenerateCredentialRequirement(("XAI_OAUTH_ACCESS_TOKEN",), mode="all", source="xai_oauth_token"))
        groups.append(GenerateCredentialRequirement(("XAI_API_KEY",), mode="all", source="xai_api_key"))
    # An API-only manual never inherits authorization from a ChatGPT login.
    if "OPENAI_OAUTH_ACCESS_TOKEN" in keys:
        groups.append(GenerateCredentialRequirement(("OPENAI_OAUTH_ACCESS_TOKEN",), source="openai_oauth_token"))
    if "OPENAI_API_KEY" in keys:
        groups.append(GenerateCredentialRequirement(("OPENAI_API_KEY",), source="openai_api_key"))
    if {"GOOGLE_VERTEX_SERVICE_ACCOUNT_JSON", "GOOGLE_VERTEX_PROJECT_ID", "GOOGLE_VERTEX_LOCATION"} <= keys:
        auth_modes = metadata.get("auth_modes")
        groups.append(GenerateCredentialRequirement(("GEMINI_API_KEY",), mode="all", source="nanobanana_api_key"))
        groups.append(
            GenerateCredentialRequirement(
                ("GOOGLE_VERTEX_SERVICE_ACCOUNT_JSON", "GOOGLE_VERTEX_PROJECT_ID", "GOOGLE_VERTEX_LOCATION"),
                mode="all",
                source="nanobanana_vertex_service_account_json" if isinstance(auth_modes, list) else "vertex_service_account_json",
            )
        )
    return groups


def credential_requirements_for_route(route: Any) -> tuple[GenerateCredentialRequirement, ...]:
    manual_name = str(getattr(route, "dependency_manual_name", None) or getattr(route, "target_ref", "") or "").strip()
    env_keys = _collect_manual_env_keys(manual_name) if manual_name else ()
    manual = _manual_file_payload(manual_name) if manual_name else {}
    metadata = _extract_metadata(manual)

    groups = _provider_alias_groups(env_keys, metadata)
    if groups:
        return tuple(groups)
    if env_keys:
        return (GenerateCredentialRequirement(env_keys, mode="all", source="manual_env_keys"),)
    return ()


def env_refs_for_engine(
    binding_payload: Mapping[str, Any] | None,
    engine_id: str | None,
) -> dict[str, str]:
    if not isinstance(binding_payload, Mapping):
        return {}
    raw = binding_payload.get("engine_env_key_refs")
    if not isinstance(raw, Mapping):
        return {}
    requested_engine_id = str(engine_id or "")
    engine_refs = raw.get(requested_engine_id)
    if not isinstance(engine_refs, Mapping):
        try:
            from .registry import get_generate_registry

            engine = get_generate_registry().get_engine(requested_engine_id)
            compatibility_alias = str((getattr(engine, "metadata", {}) or {}).get("compatibility_alias_for") or "").strip()
            if compatibility_alias:
                engine_refs = raw.get(compatibility_alias)
        except Exception:
            engine_refs = None
    return normalize_env_key_alias_overrides(engine_refs if isinstance(engine_refs, Mapping) else {})


def build_env_alias_overrides_for_engine(
    *,
    binding_payload: Mapping[str, Any] | None,
    engine_id: str | None,
) -> dict[str, str]:
    return env_refs_for_engine(binding_payload, engine_id)


_SPEECH_KEY = "OPENAI_API_KEY"


@dataclass(slots=True)
class _DependencyKey:
    owner: UUID
    action: str
    value: str | None = field(repr=False)


# This is not part of tool context: that dict is copied to request metadata and
# may be serialized. Invalidate the shared cell even in inherited child tasks.
_active_key: ContextVar[_DependencyKey | None] = ContextVar("generate_dependency_key", default=None)


def encrypted_owner(context: Mapping[str, Any]) -> UUID | None:
    owners = {resolve_user_uuid(context[key]) for key in ("user_id", "user", "owner_user_id", "current_user_id")
              if context.get(key) is not None}
    return owners.pop() if len(owners) == 1 else None


async def load_encrypted_dependency_key(
    route: Any, db: Any, user_id: Any, refs: Mapping[str, str],
) -> _DependencyKey | None:
    """Use the identical source and type checks for readiness and both execution paths."""
    uid = resolve_user_uuid(user_id)
    if db is None or uid is None or not (getattr(route, "metadata", {}) or {}).get("user_env_only"):
        return None
    if refs and refs != {_SPEECH_KEY: _SPEECH_KEY}:
        return None
    requirements = credential_requirements_for_route(route)
    if len(requirements) != 1 or requirements[0].env_keys != (_SPEECH_KEY,):
        return None
    value = await get_user_env_service().get_encrypted_env(db, uid, _SPEECH_KEY)
    if not isinstance(value, str) or not value or len(value) > 8192:
        return None
    # Compatibility stores may contain OAuth credentials under API key names.
    # A key-shaped value is not proof of access or of project entitlement.
    hits = scan_value(value)
    if not any(hit.pattern_id == "openai_style_secret_key" and hit.start == 0 and hit.end == len(value)
               for hit in hits):
        return None
    return _DependencyKey(uid, route.target_ref, value)


def isolate_dependency_env(context: dict[str, Any]) -> None:
    """No ambient credentials or client overrides enter native preflight."""
    context.update(_user_env_cache={}, _user_env_cache_loaded=True, _private_env_keys=(),
                   _operation_user_env_projection={}, _env_key_alias_overrides={}, env_key_alias_overrides={})


@contextmanager
def dependency_key_scope(key: _DependencyKey | None) -> Iterator[None]:
    handle = _active_key.set(key)
    try:
        yield
    finally:
        if key is not None:
            key.value = None
        _active_key.reset(handle)


def take_dependency_key(uid: UUID, action: str) -> str | None:
    key = _active_key.get()
    if key is None or key.owner != uid or key.action != action:
        return None
    value, key.value = key.value, None
    return value


def _env_value_present(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


async def resolve_generate_credential_readiness(
    *,
    route: Any,
    binding_payload: Mapping[str, Any] | None,
    env_values: Mapping[str, Any] | None = None,
    db: Any = None,
    user_id: Any = None,
    resolved_options: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    engine_id = str(getattr(route, "engine_id", "") or "")
    requirements = credential_requirements_for_route(route)
    engine_options = (binding_payload or {}).get("engine_options", {})
    options = engine_options.get(engine_id, {}) if isinstance(engine_options, Mapping) else {}
    options = resolved_options if resolved_options is not None else options
    options = options if isinstance(options, Mapping) else {}
    is_openai_image = getattr(route, "target_ref", None) == "openai_generate_image"
    route_metadata = getattr(route, "metadata", {}) or {}
    user_env_only = bool(route_metadata.get("user_env_only"))
    is_xai_media = str(getattr(route, "target_ref", "")).startswith("xai_imagine_")
    oauth_provider = "openai" if is_openai_image else "grok" if is_xai_media else None
    oauth_source = "openai_oauth_token" if is_openai_image else "xai_oauth_token"
    api_source = "openai_api_key" if is_openai_image else "xai_api_key"
    auth_mode = str(options.get("auth_mode") or options.get("auth_method") or "auto").strip().lower()
    profile_id = str(options.get("oauth_profile_id") or options.get("oauth_profile") or "").strip()
    oauth_profile = None
    profile_lookup_failed = False
    if oauth_provider:
        if auth_mode in {"oauth", "device_code"}:
            requirements = tuple(r for r in requirements if r.source == oauth_source)
        elif auth_mode in {"api_key", "apikey", "api-key", "key"}:
            requirements = tuple(r for r in requirements if r.source == api_source)
        if any(r.source == oauth_source for r in requirements) and db is not None and user_id is not None:
            # Read only metadata from the shared OAuth owner. Readiness does not
            # refresh credentials or claim account/model entitlement.
            from kait_os_main.services.oauth.provider_oauth_service import ProviderOAuthService

            try:
                profiles = await ProviderOAuthService.list_profiles_async(
                    db, user_id, oauth_provider, auth_mode="device_code" if is_openai_image else "oauth",
                )
                oauth_profile = next((p for p in profiles if p.get("id") == (profile_id or "default")), None)
            except Exception:
                profile_lookup_failed = True
    env_refs = env_refs_for_engine(binding_payload, engine_id)
    env_values_map: dict[str, Any] = {} if user_env_only else dict(env_values or {})

    required_keys: list[str] = []
    for requirement in requirements:
        for key in requirement.env_keys:
            ref = env_refs.get(key) or key
            if ref not in required_keys:
                required_keys.append(ref)

    if user_env_only:
        if await load_encrypted_dependency_key(route, db, user_id, env_refs) is not None:
            env_values_map[_SPEECH_KEY] = "present"
    elif db is not None and user_id is not None and required_keys:
        user_values = await get_user_env_service().get_env_values(db, user_id, required_keys)
        for key, value in user_values.items():
            if value is not None:
                env_values_map[key] = value

    for key in required_keys:
        if not user_env_only and key not in env_values_map:
            system_value = os.getenv(key)
            if system_value is not None:
                env_values_map[key] = system_value

    # Match the ElevenLabs execution owner: canonical connector wins over legacy
    # UserEnv. This is metadata-only; capability reads never refresh/use a token.
    connector = None
    connector_lookup_failed = False
    is_elevenlabs = str(getattr(route, "target_ref", "")).startswith("elevenlabs_")
    if is_elevenlabs and db is not None and user_id is not None:
        from kait_os_main.crud.user import crud_user_connector
        try:
            connector = await crud_user_connector.get_connector(db, user_id, "elevenlabs")
        except Exception:
            connector_lookup_failed = True

    groups: list[dict[str, Any]] = []
    satisfied = False
    missing_union: list[str] = []
    for requirement in requirements:
        members: list[dict[str, Any]] = []
        present_count = 0
        missing_for_group: list[str] = []
        for default_key in requirement.env_keys:
            env_key_ref = env_refs.get(default_key) or default_key
            present = _env_value_present(env_values_map.get(env_key_ref))
            present_count += 1 if present else 0
            if not present:
                missing_for_group.append(env_key_ref)
                if env_key_ref not in missing_union:
                    missing_union.append(env_key_ref)
            members.append(
                {
                    "default_env_key": default_key,
                    "env_key_ref": env_key_ref,
                    "overridden": env_key_ref != default_key,
                    "present": present,
                }
            )
        group_ok = not requirement.env_keys or (
            present_count > 0 if requirement.mode == "any" else present_count == len(requirement.env_keys)
        )
        if oauth_provider and requirement.source == oauth_source:
            if oauth_profile is not None:
                group_ok = oauth_profile.get("reauth_required") is not True and oauth_profile.get("enabled") is not False
            elif profile_id or profile_lookup_failed or (is_xai_media and db is not None and user_id is not None):
                # xAI execution does not read the legacy UserEnv OAuth token.
                # Preserve only the process-token fallback used by that owner.
                group_ok = bool(is_xai_media and not profile_id and not profile_lookup_failed
                                and _env_value_present(os.getenv("XAI_OAUTH_ACCESS_TOKEN")))
            if group_ok:
                missing_for_group = []
        satisfied = satisfied or group_ok
        groups.append(
            {
                "mode": requirement.mode,
                "source": requirement.source,
                "satisfied": group_ok,
                "env_keys": members,
                "missing_env_keys": missing_for_group,
            }
        )

    if not requirements:
        satisfied = not user_env_only

    oauth_diagnostic: dict[str, Any] = {}
    status = "ready" if satisfied else "required_env_missing"
    if oauth_provider and any(r.source == oauth_source for r in requirements):
        oauth_diagnostic = {
            "auth_mode": auth_mode,
            "oauth_profile_id": profile_id or None,
            "oauth_profile_status": (oauth_profile or {}).get("status"),
            "oauth_runtime_validation_required": True,
        }
        if not satisfied:
            if profile_lookup_failed and (profile_id or auth_mode in {"oauth", "device_code"}):
                status = "oauth_profile_lookup_failed"
            elif oauth_profile and oauth_profile.get("enabled") is False:
                status = "oauth_profile_disabled"
            elif oauth_profile and oauth_profile.get("reauth_required") is True:
                status = "oauth_reauth_required"
            elif profile_id and oauth_profile is None:
                status = "oauth_profile_missing"
            if status.startswith("oauth_"):
                missing_union = []
    provider_diagnostic: dict[str, Any] = {
        "provider": "openai" if is_openai_image or route_metadata.get("provider") == "openai" else "xai" if is_xai_media else "elevenlabs" if is_elevenlabs else "provider",
        "runtime_validation_required": bool(requirements),
        "validation_status": "not_checked",
    }
    if user_env_only:
        provider_diagnostic.update(selected_source="user_env", auth_mode="api_key")
    if is_elevenlabs and db is not None and user_id is not None:
        canonical = connector is not None and bool(getattr(connector, "encrypted_credentials", None))
        provider_diagnostic["selected_source"] = "connector" if canonical else "user_or_system_env"
        if connector_lookup_failed:
            satisfied, status = False, "connector_lookup_failed"
        elif canonical:
            connector_status = str(getattr(connector, "status", "") or "")
            expires_at = getattr(connector, "expires_at", None)
            from datetime import datetime, timezone
            expired = expires_at is not None and expires_at.replace(tzinfo=expires_at.tzinfo or timezone.utc) <= datetime.now(timezone.utc)
            satisfied = connector_status == "connected" and not expired
            status = "ready" if satisfied else "connector_expired" if expired or connector_status == "expired" else "connector_auth_error"
            # The handler will select this connector, not an unrelated legacy key.
            for group in groups:
                group["source"] = "connector"
                group["satisfied"] = satisfied
                group["missing_env_keys"] = []
            if not satisfied:
                provider_diagnostic["validation_status"] = "rejected" if connector_status == "error" else "not_checked"
            missing_union = []
    return {
        **oauth_diagnostic,
        **provider_diagnostic,
        "required": bool(requirements),
        "satisfied": satisfied,
        "status": status,
        "requirements": groups,
        "missing_env_keys": [] if satisfied else missing_union,
        "engine_env_key_refs": env_refs,
    }


__all__ = [
    "GenerateCredentialRequirement",
    "build_env_alias_overrides_for_engine",
    "credential_requirements_for_route",
    "env_refs_for_engine",
    "resolve_generate_credential_readiness",
]
