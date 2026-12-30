"""
파일명: services/llm_factory.py
LLM 팩토리 - ProcessorUnit 설정에 따라 DirectLLM 인스턴스를 생성합니다.
LangChain 의존성 완전 제거 완료 (2025.08.30)

===============================================================================
IMPORTANT: 하드코딩 금지! 모든 모델별 설정은 ProcessorUnit config에서 관리
===============================================================================

예시 - ProcessorUnit config 구조:
{
    "provider": "openai",
    "model": "gpt-4o",
    "temperature": 0.7,

    # API 파라미터 변환 제어
    "use_max_completion_tokens": true,      # max_tokens → max_completion_tokens 변환
    "unsupported_params": ["logprobs"],     # 제거할 파라미터 목록
    "remove_sampling_params": true,         # temperature, top_p 등 제거

    # 모델 능력 정의
    "supports_vision": true,
    "supports_tools": true,
    "supports_streaming": true,
    "supports_reasoning": true,             # 추론 모드 지원
    "show_reasoning": true,                 # 추론 비용(Thinking) 활성화 마스터 토글

    # 특별 파라미터 (provider별)
    "reasoning_effort": "high",             # OpenAI o1 모델
    "thinking_budget": 10000,               # Google/Anthropic thinking
    "verbosity": "medium",                  # 출력 상세도

    # Custom provider
    "base_url": "https://api.example.com",  # 필수
    "api_key": "...",                       # 선택
    "model_kwargs": {                       # 추가 파라미터
        "custom_param": "value"
    }
}

하드코딩하지 마세요! UI에서 충분히 관리 가능합니다.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

# LLM Direct imports
from kait_os_main.core.llm_direct import DirectLLM
from kait_os_main.core.llm_direct.model_compatibility import cleanup_config_for_reasoning
from kait_os_main.core.llm_direct.providers.registry import ProviderRegistry
from kait_os_main.core.common.session_compaction_config import (
    promote_token_settings_to_root,
)

# 내부 모듈 imports
from kait_os_main.schemas.cognitive_architecture import ProcessorUnit
from kait_os_main.services.tools.tool_executor_service import get_client_secrets, set_client_secrets
from kait_os_main.services.oauth.provider_oauth_service import ProviderOAuthService

from kait_os_main.services.oauth.runtime import (
    OAuthAccountSelectionContext,
    OAuthAccountSelectionPolicy,
    get_oauth_account_selector,
)
from kait_os_main.config.bootstrap import load_env

# 환경변수 로드
load_env()

logger = logging.getLogger(__name__)

_OAUTH_SCOPE_WARNING_DEFAULT_MIN_INTERVAL_SECONDS = 3600.0
_oauth_scope_missing_warning_at: dict[tuple[str, str, str, str], float] = {}
_oauth_scope_missing_warning_suppressed_counts: dict[tuple[str, str, str, str], int] = {}


# ============================================================================
# LLM Factory
# ============================================================================


from kait_os_main.core.llm_direct.utils import APIKeyManager


def _inject_processor_secrets(processor: ProcessorUnit, resolved_api_key: str | None = None) -> None:
    """
    현재 프로세서의 config에서 provider별 API 키를 ContextVar에 병합 주입합니다.
    URL, API Key 등 민감 정보를 전역 컨텍스트에 설정하여 도구들이 사용할 수 있게 합니다.
    """
    current = get_client_secrets() or {}
    cfg = getattr(processor, "config", None) or {}
    provider = (cfg.get("provider") or "openai").lower()

    # 이미 해결된 키가 있으면 사용, 없으면 재조회 (APIKeyManager 사용)
    api_key = resolved_api_key

    # 키가 주입되지 않았고, config에 키가 있다면 사용
    if not api_key:
        api_key = cfg.get("api_key")

    merged = dict(current)

    if api_key:
        # ✅ Dynamic Resolution (No more hardcoded maps)
        # APIKeyManager가 {PROVIDER}_API_KEY 규칙 또는 특수 케이스를 해결
        # 모델명 기반 추론을 위해 model_name 전달 노력 (processor.config.model)
        model_name = getattr(processor, "config", {}).get("model")
        target_env = APIKeyManager.resolve_env_var_name(provider, model_name=model_name)

        merged.setdefault(target_env, api_key)

        # Special cases or aliases
        if provider == "google" or provider == "vertex":
            merged.setdefault("GOOGLE_API_KEY", api_key)

    set_client_secrets(merged)


@dataclass(slots=True)
class _FactoryContext:
    cfg: dict[str, Any]
    provider: str
    model_name: str
    user_id: str | None
    api_key_env: str | None
    raw_api_key: str | None
    manifest: dict[str, Any]
    credential_base_url: str | None = None
    credential_env_key: str | None = None
    credential_source: str = "none"


@dataclass(slots=True)
class _RuntimeProviderSelection:
    auth_mode: str | None
    effective_provider: str
    effective_manifest: dict[str, Any]


def _flatten_nested_provider_config(processor: ProcessorUnit, cfg: dict[str, Any]) -> None:
    if "llm_provider" not in cfg or not isinstance(cfg["llm_provider"], dict):
        return

    nested = cfg.pop("llm_provider")
    logger.info(
        "[LLMFactory] Migrating nested 'llm_provider' config to flat structure for processor '%s'",
        getattr(processor, "name", "unknown"),
    )
    sensitive_keys = {"api_key", "base_url", "api_base"}
    for key, val in nested.items():
        if key in sensitive_keys:
            logger.debug(
                "[LLMFactory] Skipping sensitive key '%s' during flattening to prevent credential mismatch",
                key,
            )
            continue
        if val is not None and key not in cfg:
            cfg[key] = val


def _promote_token_settings(processor: ProcessorUnit, cfg: dict[str, Any]) -> None:
    """
    Promote Studio nested token_settings to flat config keys.

    Studio provider manifest uses nested_config(`token_settings`) for UX grouping.
    Runtime components read flat keys (`input_token_limit`, `max_tokens`, ...).
    """
    promoted_keys = promote_token_settings_to_root(cfg, overwrite_existing=True)

    if promoted_keys:
        logger.info(
            "[LLMFactory] Promoted nested token_settings to flat token keys for processor '%s'",
            getattr(processor, "name", "unknown"),
        )


def _normalize_model_key(cfg: dict[str, Any]) -> None:
    """
    model을 단일 진실 소스로 유지한다.
    - model 값이 있으면 그대로 사용
    - model이 비어 있고 model_override가 있으면 승격(promote)
    """
    raw_model = cfg.get("model")
    model = raw_model.strip() if isinstance(raw_model, str) else raw_model
    if isinstance(model, str):
        cfg["model"] = model

    raw_override = cfg.get("model_override")
    model_override = raw_override.strip() if isinstance(raw_override, str) else raw_override

    if isinstance(model_override, str) and not model_override:
        model_override = None

    if isinstance(model, str) and model:
        if isinstance(model_override, str) and model_override and model_override != model:
            logger.debug(
                "[LLMFactory] Ignoring deprecated model_override='%s' because model='%s' is already set",
                model_override,
                model,
            )
        return

    if isinstance(model_override, str) and model_override:
        cfg["model"] = model_override
        logger.info("[LLMFactory] Promoted deprecated model_override to model for runtime compatibility")


def _require_provider_and_model(processor: ProcessorUnit, cfg: dict[str, Any]) -> tuple[str, str]:
    provider = cfg.get("provider")
    model_name = cfg.get("model")
    if not provider:
        raise ValueError(
            f"Processor '{getattr(processor, 'name', 'unknown')}'에 provider가 설정되지 않았습니다.\n"
            "flat config에 'provider'를 설정하세요."
        )
    if not model_name:
        raise ValueError(
            f"Processor '{getattr(processor, 'name', 'unknown')}'에 model이 설정되지 않았습니다.\n"
            "flat config에 'model'을 설정하세요."
        )
    return provider, model_name


def _extract_runtime_user_id() -> str | None:
    """
    Prefer request-scoped runtime user context when available.

    Shared/collaborative processors may have an owner user_id that differs from
    the current request user; OAuth token lookup must follow runtime user.
    """
    try:
        from kait_os_main.tools.tool_context import get_tool_execution_context
    except Exception:
        return None

    try:
        tool_ctx = get_tool_execution_context() or {}
    except Exception:
        return None

    runtime_user_id = tool_ctx.get("user_id") if isinstance(tool_ctx, dict) else None
    if isinstance(runtime_user_id, UUID):
        return str(runtime_user_id)
    if isinstance(runtime_user_id, str):
        normalized = runtime_user_id.strip()
        if normalized:
            return normalized
    return None


def _extract_runtime_user_id_from_processor(processor: ProcessorUnit) -> str | None:
    """
    Deterministic fallback for runtimes where ContextVar propagation is partial.

    ProcessorRouter injects runtime_user_id into proxy metadata/config so LLMFactory
    can still resolve OAuth user scope without relying only on ContextVar.
    """
    candidates: list[Any] = []

    if isinstance(processor, dict):
        candidates.append(processor.get("runtime_user_id"))
        metadata = processor.get("metadata")
        if isinstance(metadata, dict):
            candidates.append(metadata.get("runtime_user_id"))
        cfg = processor.get("config")
    else:
        candidates.append(getattr(processor, "runtime_user_id", None))
        metadata = getattr(processor, "metadata", None) if hasattr(processor, "metadata") else None
        if isinstance(metadata, dict):
            candidates.append(metadata.get("runtime_user_id"))
        cfg = getattr(processor, "config", None)

    if isinstance(cfg, dict):
        candidates.append(cfg.get("runtime_user_id"))
        nested_cfg = cfg.get("config")
        if isinstance(nested_cfg, dict):
            candidates.append(nested_cfg.get("runtime_user_id"))

    for candidate in candidates:
        if isinstance(candidate, UUID):
            return str(candidate)
        if isinstance(candidate, str):
            normalized = candidate.strip()
            if normalized:
                return normalized
    return None


def _extract_user_id(processor: ProcessorUnit) -> str | None:
    runtime_user_id = _extract_runtime_user_id()
    if runtime_user_id:
        return runtime_user_id
    runtime_user_id_from_processor = _extract_runtime_user_id_from_processor(processor)
    if runtime_user_id_from_processor:
        return runtime_user_id_from_processor

    user_id = getattr(processor, "user_id", None)
    if not user_id and isinstance(processor, dict):
        user_id = processor.get("user_id")
    if not user_id:
        metadata = None
        if isinstance(processor, dict):
            metadata = processor.get("metadata")
        elif hasattr(processor, "metadata"):
            metadata = getattr(processor, "metadata", {})
        if isinstance(metadata, dict):
            user_id = metadata.get("user_id")
    if not user_id:
        cfg = processor.get("config") if isinstance(processor, dict) else getattr(processor, "config", None)
        if isinstance(cfg, dict):
            user_id = cfg.get("user_id")
            nested_cfg = cfg.get("config")
            if not user_id and isinstance(nested_cfg, dict):
                user_id = nested_cfg.get("user_id")
    if isinstance(user_id, UUID):
        return str(user_id)
    return user_id


def _apply_common_config_normalization(processor: ProcessorUnit, cfg: dict[str, Any], model_name: str) -> None:
    output_limit = cfg.get("output_token_limit")
    if output_limit is not None:
        try:
            cfg["max_tokens"] = int(output_limit)
        except (TypeError, ValueError):
            logger.warning(
                "[LLMFactory] Invalid output_token_limit=%s for processor %s; ignoring",
                output_limit,
                getattr(processor, "name", "unknown"),
            )

    if cfg.get("unsupported_params") or cfg.get("remove_sampling_params"):
        normalized = cleanup_config_for_reasoning(cfg, model_name)
        cfg.clear()
        cfg.update(normalized)
        processor.config = cfg


def _sanitize_raw_api_key(cfg: dict[str, Any], provider: str) -> str | None:
    raw_api_key = cfg.get("api_key")

    if raw_api_key == "dummy-key":
        raw_api_key = None
        cfg.pop("api_key", None)
        if "llm_provider" in cfg and isinstance(cfg["llm_provider"], dict):
            cfg["llm_provider"].pop("api_key", None)

    if raw_api_key and isinstance(raw_api_key, str):
        if provider == "google" and raw_api_key.startswith("sk-"):
            logger.warning(
                "[LLMFactory] Detected OpenAI-style API key for Google provider. "
                "Ignoring explicit key to prevent INVALID_ARGUMENT."
            )
            raw_api_key = None
    return raw_api_key


def _build_factory_context(processor: ProcessorUnit) -> _FactoryContext:
    cfg = getattr(processor, "config", {}) or {}
    _flatten_nested_provider_config(processor, cfg)
    _promote_token_settings(processor, cfg)
    _normalize_model_key(cfg)
    provider, model_name = _require_provider_and_model(processor, cfg)
    user_id = _extract_user_id(processor)
    logger.debug(
        "[LLMFactory] Processor: %s, User ID: %s",
        getattr(processor, "name", "unknown"),
        user_id,
    )

    if user_id and "user_id" not in cfg:
        cfg["user_id"] = user_id

    _apply_common_config_normalization(processor, cfg, model_name)
    api_key_env = cfg.get("api_key_env")
    raw_api_key = _sanitize_raw_api_key(cfg, provider)
    manifest = ProviderRegistry.get_instance().get_metadata(provider) or {}

    return _FactoryContext(
        cfg=cfg,
        provider=provider,
        model_name=model_name,
        user_id=user_id,
        api_key_env=api_key_env,
        raw_api_key=raw_api_key,
        manifest=manifest,
    )


def _requires_openai_responses_scope(provider_name: str, model: str | None) -> bool:
    """Return whether the provider path can hit the OpenAI Responses API scope gate.

    This is used only for preflight OAuth-scope diagnostics, so it should bias toward
    warning early rather than silently letting a request fail downstream with a 401.
    """
    _ = model  # Reserved for future model-specific refinements.
    normalized_provider = str(provider_name or "").strip().lower().replace("_", "-")
    if normalized_provider in {"openai", "openai-codex", "openai-codex-oauth"}:
        return True
    return False


# `api.responses.write`는 플랫폼 API(api.openai.com) Responses 엔드포인트의 스코프다.
# ChatGPT 백엔드(Codex transport, https://chatgpt.com/backend-api/codex)는 이 스코프
# 게이트를 쓰지 않으므로, 그쪽으로 나가는 요청에 preflight 경고를 붙이면 토큰이 정상인데도
# 매 요청 오탐이 쌓인다. 알려진 non-platform 목적지에서만 경고를 끈다(그 외는 기존대로 경고).
_OAUTH_RESPONSES_SCOPE_EXEMPT_HOSTS: tuple[str, ...] = ("chatgpt.com",)


def _extract_url_host(raw_url: Any) -> str | None:
    if not isinstance(raw_url, str) or not raw_url.strip():
        return None
    try:
        parsed = urlparse(raw_url.strip())
    except ValueError:
        return None
    host = (parsed.hostname or "").strip().lower()
    return host or None


def _resolve_oauth_destination_host(context: _FactoryContext, oauth_result: Any) -> str | None:
    """Best-effort host of the endpoint this OAuth token will actually be sent to.

    Follows the same precedence as `_resolve_base_url` (explicit config → OAuth service
    metadata → auth-mode-resolved provider manifest), without touching credential lookup.
    """
    candidates: list[Any] = [
        context.cfg.get("api_base"),
        context.cfg.get("base_url"),
        getattr(oauth_result, "base_url", None),
        getattr(oauth_result, "resource_url", None),
    ]

    try:
        selection = _resolve_runtime_provider_selection(context)
        manifests: tuple[Any, ...] = (selection.effective_manifest, context.manifest)
    except Exception:  # pragma: no cover - diagnostics must never break the auth path
        manifests = (context.manifest,)

    for manifest in manifests:
        if isinstance(manifest, dict):
            candidates.append(manifest.get("default_base_url"))
            candidates.append(manifest.get("api_endpoint"))

    for candidate in candidates:
        host = _extract_url_host(candidate)
        if host:
            return host
    return None


def _oauth_destination_enforces_responses_scope(context: _FactoryContext, oauth_result: Any) -> bool:
    """Return False only when the resolved destination is a known non-platform host.

    Unknown destinations keep warning, so this narrows the preflight diagnostic without
    ever hiding a real platform-API scope failure (which still surfaces as a 401).
    """
    host = _resolve_oauth_destination_host(context, oauth_result)
    if not host:
        return True

    return not any(host == exempt or host.endswith(f".{exempt}") for exempt in _OAUTH_RESPONSES_SCOPE_EXEMPT_HOSTS)


def _resolve_runtime_provider_selection(context: _FactoryContext) -> _RuntimeProviderSelection:
    auth_mode = context.cfg.get("auth_mode") or context.cfg.get("auth_method") or context.manifest.get("auth_default")
    effective_provider = context.provider
    effective_manifest = context.manifest

    overrides = context.manifest.get("auth_mode_provider_overrides") or {}
    override_provider = overrides.get(auth_mode) if isinstance(overrides, dict) else None
    if isinstance(override_provider, str) and override_provider.strip():
        registry = ProviderRegistry.get_instance()
        override_manifest = None

        get_manifest = getattr(registry, "get_manifest", None)
        if callable(get_manifest):
            override_manifest = get_manifest(override_provider)
        elif hasattr(registry, "get_metadata"):
            override_manifest = registry.get_metadata(override_provider)

        if isinstance(override_manifest, dict) and override_manifest:
            effective_manifest = override_manifest
            effective_provider = str(override_manifest.get("provider") or override_provider).strip().lower()
        else:
            effective_provider = str(override_provider).strip().lower()

    return _RuntimeProviderSelection(
        auth_mode=auth_mode,
        effective_provider=effective_provider,
        effective_manifest=effective_manifest,
    )


def _parse_scope_set(raw_scope: Any) -> set[str]:
    if not raw_scope:
        return set()
    if isinstance(raw_scope, str):
        return {s.strip() for s in raw_scope.replace(",", " ").split() if s.strip()}
    return set()


def _oauth_scope_warning_min_interval_seconds() -> float:
    raw_value = os.getenv(
        "KAIT_LLM_OAUTH_SCOPE_WARNING_MIN_INTERVAL_SECONDS",
        str(_OAUTH_SCOPE_WARNING_DEFAULT_MIN_INTERVAL_SECONDS),
    )
    try:
        interval = float(raw_value)
    except (TypeError, ValueError):
        return _OAUTH_SCOPE_WARNING_DEFAULT_MIN_INTERVAL_SECONDS
    return max(0.0, interval)


def _should_log_oauth_scope_missing_warning(
    *,
    provider: str,
    model_name: str,
    auth_mode: str,
    required_scope: str,
) -> tuple[bool, int]:
    """Rate-limit duplicate OAuth scope diagnostics without changing auth behavior."""
    key = (
        str(provider or "").strip().lower(),
        str(model_name or "").strip().lower(),
        str(auth_mode or "").strip().lower(),
        str(required_scope or "").strip().lower(),
    )
    min_interval_seconds = _oauth_scope_warning_min_interval_seconds()
    if min_interval_seconds <= 0:
        suppressed_count = _oauth_scope_missing_warning_suppressed_counts.pop(key, 0)
        return True, suppressed_count

    now = time.monotonic()
    last_warning_at = _oauth_scope_missing_warning_at.get(key)
    if last_warning_at is not None and now - last_warning_at < min_interval_seconds:
        _oauth_scope_missing_warning_suppressed_counts[key] = (
            _oauth_scope_missing_warning_suppressed_counts.get(key, 0) + 1
        )
        return False, 0

    _oauth_scope_missing_warning_at[key] = now
    suppressed_count = _oauth_scope_missing_warning_suppressed_counts.pop(key, 0)
    return True, suppressed_count


def _iter_manifest_config_options(options: Any):
    if not isinstance(options, list):
        return
    for item in options:
        if not isinstance(item, dict):
            continue
        yield item
        nested = item.get("nested_options")
        if isinstance(nested, list):
            yield from _iter_manifest_config_options(nested)


def _collect_auth_mode_bound_option_keys(manifest: dict[str, Any]) -> dict[str, set[str]]:
    key_to_modes: dict[str, set[str]] = {}
    options = manifest.get("config_options") if isinstance(manifest, dict) else None
    for option in _iter_manifest_config_options(options):
        key = option.get("key")
        if not isinstance(key, str) or not key.strip():
            continue
        applies = option.get("applies_to_auth_modes")
        if not isinstance(applies, list):
            continue
        normalized = {str(mode).strip() for mode in applies if str(mode).strip()}
        if not normalized:
            continue
        key_to_modes[key] = normalized
    return key_to_modes


def _prune_config_for_auth_mode(cfg: dict[str, Any], manifest: dict[str, Any], auth_mode: str | None) -> None:
    if not isinstance(cfg, dict) or not auth_mode:
        return

    normalized_mode = str(auth_mode).strip()
    if not normalized_mode:
        return

    key_to_modes = _collect_auth_mode_bound_option_keys(manifest)
    if not key_to_modes:
        return

    nested_cfg = cfg.get("config")
    nested_dict = nested_cfg if isinstance(nested_cfg, dict) else None

    removed_keys: list[str] = []
    for key, allowed_modes in key_to_modes.items():
        if normalized_mode in allowed_modes:
            continue

        if key in cfg:
            cfg.pop(key, None)
            removed_keys.append(key)
        if nested_dict is not None and key in nested_dict:
            nested_dict.pop(key, None)
            removed_keys.append(f"config.{key}")

        # Legacy alias: base_url와 동일 의미로 api_base가 남으면 OAuth 경로를 오염시킬 수 있다.
        if key == "base_url":
            if "api_base" in cfg:
                cfg.pop("api_base", None)
                removed_keys.append("api_base")
            if nested_dict is not None and "api_base" in nested_dict:
                nested_dict.pop("api_base", None)
                removed_keys.append("config.api_base")

    if removed_keys:
        logger.info(
            "[LLMFactory] Pruned %d auth-incompatible config key(s) for auth_mode='%s': %s",
            len(removed_keys),
            normalized_mode,
            ", ".join(sorted(set(removed_keys))),
        )


def _normalize_factory_uuid(value: str | UUID | None) -> UUID | None:
    if isinstance(value, UUID):
        return value
    if value is None:
        return None
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _resolve_oauth_account(
    context: _FactoryContext,
    *,
    auth_mode: str,
    profile_id: str | None,
):
    """Resolve and pin the configured OAuth account policy before token lookup."""
    raw_policy = context.cfg.get("oauth_account_policy")
    if not profile_id and not isinstance(raw_policy, dict):
        return None
    if not context.user_id:
        return None
    user_uuid = _normalize_factory_uuid(context.user_id)
    if user_uuid is None:
        logger.warning(
            "[LLMFactory] Cannot validate fixed OAuth account because user_id is not a UUID: %s",
            context.user_id,
        )
        return None

    cfg = context.cfg
    invocation_id = cfg.get("oauth_invocation_id") or cfg.get("invocation_id") or cfg.get("request_id")
    sticky_retry_attempt = cfg.get("_oauth_sticky_retry_attempt") is True
    session_id = cfg.get("oauth_session_id") or cfg.get("session_id")

    continuation_id = (
        cfg.get("oauth_continuation_id")
        or cfg.get("openai_previous_response_id")
        or cfg.get("previous_response_id")
    )
    websocket_id = cfg.get("oauth_websocket_id") or cfg.get("websocket_id")
    policy = OAuthAccountSelectionPolicy.from_config(
        raw_policy,
        legacy_profile_id=profile_id,
    )
    ProviderOAuthService.ensure_durable_profiles_sync(
        user_uuid,
        context.provider,
        auth_mode=auth_mode,
    )
    selected = get_oauth_account_selector().select_sync(
        OAuthAccountSelectionContext(
            user_id=user_uuid,
            provider=context.provider,
            auth_mode=auth_mode,
            model=context.model_name,
            requested_profile_id=str(profile_id) if profile_id else None,
            invocation_id=str(invocation_id) if invocation_id else None,
            session_id=str(session_id) if session_id else None,

            continuation_id=str(continuation_id) if continuation_id else None,
            websocket_id=str(websocket_id) if websocket_id else None,
            strategy=policy.strategy,
            policy=policy,
            sticky_attempt_profile_id=(
                str(cfg.get("oauth_sticky_attempt_profile_id") or "") or None
                if sticky_retry_attempt
                else None
            ),
            sticky_expected_active_profile_id=(
                str(cfg.get("oauth_sticky_expected_active_profile_id") or "") or None
                if sticky_retry_attempt
                else None
            ),
        )
    )
    cfg["oauth_profile_id"] = selected.profile_id
    cfg["oauth_account_selection_strategy"] = selected.strategy
    cfg["oauth_selected_profile_id"] = selected.profile_id
    cfg["oauth_selected_profile_uuid"] = str(selected.oauth_profile_id)
    cfg["oauth_selected_account_audit"] = selected.as_audit_dict()
    cfg.pop("_oauth_sticky_retry_attempt", None)
    if selected.strategy == "sticky_failover":
        cfg["oauth_sticky_attempt_profile_id"] = selected.profile_id
        cfg["oauth_sticky_expected_active_profile_id"] = getattr(
            selected,
            "sticky_expected_active_profile_id",
            None,
        )
    if selected.provider_account_id:
        cfg["oauth_selected_provider_account_id"] = selected.provider_account_id
    else:
        cfg.pop("oauth_selected_provider_account_id", None)
    return selected


def _resolve_api_key(context: _FactoryContext) -> str | None:
    cfg = context.cfg
    provider = context.provider
    model_name = context.model_name
    user_id = context.user_id
    manifest = context.manifest
    raw_api_key = context.raw_api_key
    api_key_env = context.api_key_env

    auth_methods = manifest.get("auth_methods") or []
    auth_default = manifest.get("auth_default")
    explicit_auth_mode = bool(cfg.get("auth_mode") or cfg.get("auth_method"))
    auth_mode = cfg.get("auth_mode") or cfg.get("auth_method") or auth_default
    if auth_mode and not cfg.get("auth_mode"):
        cfg["auth_mode"] = auth_mode
    _prune_config_for_auth_mode(cfg, manifest, auth_mode)

    oauth_method_ordered = [
        str(m.get("id"))
        for m in auth_methods
        if str(m.get("kind")).lower() in {"oauth", "device_code"} and m.get("id")
    ]
    oauth_method_ids = set(oauth_method_ordered)
    oauth_profile_id = cfg.get("oauth_profile_id") or cfg.get("oauth_profile")

    selected_oauth_account = None
    oauth_result = None

    if (
        not explicit_auth_mode
        and user_id
        and oauth_method_ids
        and auth_mode not in oauth_method_ids
        and auth_mode not in {"oauth", "device_code"}
    ):
        for candidate_auth_mode in oauth_method_ordered:
            selected_oauth_account = _resolve_oauth_account(
                context,
                auth_mode=candidate_auth_mode,
                profile_id=oauth_profile_id,
            )
            selected_profile_id = (
                selected_oauth_account.profile_id if selected_oauth_account is not None else oauth_profile_id
            )
            oauth_result = ProviderOAuthService.get_access_token_sync(
                provider,
                user_id,
                profile_id=selected_profile_id,
                auth_mode=candidate_auth_mode,
            )
            if not oauth_result or not oauth_result.access_token:
                continue

            auth_mode = candidate_auth_mode
            cfg["auth_mode"] = candidate_auth_mode
            _prune_config_for_auth_mode(cfg, manifest, auth_mode)
            logger.info(
                "[LLMFactory] OAuth token detected for provider '%s' (implicit mode). "
                "Switching auth_mode to '%s'. Set auth_mode='api_key' to force API-key path.",
                provider,
                candidate_auth_mode,
            )
            break

    api_key = None
    if auth_mode and (auth_mode in oauth_method_ids or auth_mode in {"oauth", "device_code"}):
        if oauth_result is None and user_id:
            selected_oauth_account = _resolve_oauth_account(
                context,
                auth_mode=str(auth_mode),
                profile_id=oauth_profile_id,
            )
            selected_profile_id = (
                selected_oauth_account.profile_id if selected_oauth_account is not None else oauth_profile_id
            )
            oauth_result = ProviderOAuthService.get_access_token_sync(
                provider,
                user_id,
                profile_id=selected_profile_id,
                auth_mode=auth_mode,
            )

        if oauth_result and oauth_result.access_token:
            required_scope = "api.responses.write"
            scopes = _parse_scope_set(getattr(oauth_result, "scope", None))
            missing_required_scope = (
                _requires_openai_responses_scope(provider, model_name)
                and bool(scopes)
                and required_scope not in scopes
            )
            if missing_required_scope and _oauth_destination_enforces_responses_scope(context, oauth_result):
                should_warn, suppressed_count = _should_log_oauth_scope_missing_warning(
                    provider=provider,
                    model_name=model_name,
                    auth_mode=auth_mode,
                    required_scope=required_scope,
                )
                if should_warn:
                    suppressed_suffix = (
                        f" Suppressed duplicate warnings since last emission: {suppressed_count}."
                        if suppressed_count
                        else ""
                    )
                    logger.warning(
                        "[LLMFactory] OAuth token scope missing '%s' for %s/%s while auth_mode='%s' "
                        "(destination host=%s). "
                        "Current path remains OAuth; downstream request may fail if this endpoint requires that scope. "
                        "Set auth_mode='api_key' explicitly to switch transports if needed.%s",
                        required_scope,
                        provider,
                        model_name,
                        auth_mode,
                        _resolve_oauth_destination_host(context, oauth_result) or "unknown",
                        suppressed_suffix,
                    )

            if api_key is None:
                selected_account_id = (
                    str(getattr(selected_oauth_account, "provider_account_id", "") or "").strip() or None
                )
                token_account_id = str(getattr(oauth_result, "account_id", "") or "").strip() or None
                if (
                    selected_account_id is not None
                    and token_account_id is not None
                    and selected_account_id != token_account_id
                ):
                    raise RuntimeError(
                        "OAuth account identity mismatch between selected profile and token result."
                    )

                cfg["oauth_token"] = oauth_result.access_token
                authoritative_account_id = token_account_id or selected_account_id
                if authoritative_account_id is not None:
                    cfg["oauth_account_id"] = authoritative_account_id
                else:
                    cfg.pop("oauth_account_id", None)

                oauth_project_id_mode = manifest.get("oauth_project_id_mode", "auto")
                if (
                    oauth_result.project_id
                    and "project_id" not in cfg
                    and str(oauth_project_id_mode).lower() != "opt_in"
                ):
                    cfg["project_id"] = oauth_result.project_id

                if not (cfg.get("base_url") or cfg.get("api_base")):
                    if oauth_result.base_url:
                        cfg["base_url"] = oauth_result.base_url
                    elif oauth_result.resource_url:
                        cfg["base_url"] = oauth_result.resource_url

                oauth_token_as_api_key = manifest.get("oauth_token_as_api_key", True)
                api_key = oauth_result.access_token if oauth_token_as_api_key else None
        else:
            logger.warning(
                "[LLMFactory] OAuth token missing for provider '%s' while auth_mode='%s'. "
                "Current path remains OAuth and no automatic transport switch will occur. "
                "Set auth_mode='api_key' explicitly to use the API-key path.",
                provider,
                auth_mode,
            )
            api_key = None
    else:
        credential = APIKeyManager.get_credential_sync(
            provider=provider,
            api_key=raw_api_key,
            user_id=user_id,
            api_key_env=api_key_env,
            model_name=model_name,
        )
        context.credential_base_url = credential.base_url
        context.credential_env_key = credential.env_key
        context.credential_source = credential.source
        api_key = credential.value
    return api_key


def _resolve_base_url(context: _FactoryContext) -> str | None:
    runtime_selection = _resolve_runtime_provider_selection(context)
    resolved = APIKeyManager.get_base_url(
        runtime_selection.effective_provider,
        context.cfg.get("api_base") or context.cfg.get("base_url"),
        model_name=context.model_name,
        return_source=True,
    )
    base_url, source = resolved if isinstance(resolved, tuple) else (resolved, "unknown")
    if base_url:
        logger.debug(
            "[LLMFactory] Base URL source=%s provider=%s auth_mode=%s value=%s",
            source,
            runtime_selection.effective_provider,
            runtime_selection.auth_mode,
            base_url,
        )
        return base_url
    if context.credential_base_url:
        logger.debug(
            "[LLMFactory] Base URL source=credential_metadata provider=%s auth_mode=%s env=%s value=%s",
            runtime_selection.effective_provider,
            runtime_selection.auth_mode,
            context.credential_env_key,
            context.credential_base_url,
        )
        return context.credential_base_url
    manifest_base = runtime_selection.effective_manifest.get("default_base_url") or runtime_selection.effective_manifest.get(
        "api_endpoint"
    )
    if manifest_base:
        logger.debug(
            "[LLMFactory] Base URL source=manifest provider=%s auth_mode=%s value=%s",
            runtime_selection.effective_provider,
            runtime_selection.auth_mode,
            manifest_base,
        )
    return manifest_base


def _build_reasoning_config(cfg: dict[str, Any]) -> dict[str, Any]:
    reasoning_cfg: dict[str, Any] = {}
    raw_reasoning = cfg.get("reasoning")
    if isinstance(raw_reasoning, dict):
        reasoning_cfg.update(raw_reasoning)

    deprecated_effort = cfg.get("reasoning_effort")
    if deprecated_effort and "effort" not in reasoning_cfg:
        reasoning_cfg["effort"] = deprecated_effort

    if isinstance(cfg.get("show_reasoning"), bool) and "show_reasoning" not in reasoning_cfg:
        reasoning_cfg["show_reasoning"] = cfg["show_reasoning"]

    reasoning_toggle = None
    if isinstance(reasoning_cfg.get("enabled"), bool):
        reasoning_toggle = reasoning_cfg["enabled"]
    elif isinstance(reasoning_cfg.get("show_reasoning"), bool):
        reasoning_toggle = reasoning_cfg["show_reasoning"]
    elif reasoning_cfg:
        # 기본 정책: reasoning 블록이 있으면 ON.
        # 단, effort=none은 명시적 OFF 의도로 해석한다.
        effort_token = str(reasoning_cfg.get("effort", "")).strip().lower()
        reasoning_toggle = effort_token != "none"

    # show_reasoning/enabled는 UI 숨김이 아닌 비용(추론 실행) 제어 플래그로 단일화한다.
    if isinstance(reasoning_toggle, bool):
        reasoning_cfg["enabled"] = reasoning_toggle
        reasoning_cfg["show_reasoning"] = reasoning_toggle
        if not reasoning_toggle:
            if reasoning_cfg.get("effort") not in (None, "none"):
                logger.info(
                    "[LLMFactory] reasoning toggle is OFF; overriding reasoning.effort=%s -> none",
                    reasoning_cfg.get("effort"),
                )
            reasoning_cfg["effort"] = "none"
    return reasoning_cfg


def _build_llm_kwargs(cfg: dict[str, Any], api_key: str | None, base_url: str | None) -> dict[str, Any]:
    reasoning_cfg = _build_reasoning_config(cfg)
    # Normalize on a copy. `cfg` is the live processor.config that
    # llm_config_filter renders into the system prompt; writing the normalized
    # reasoning block back in place flipped the rendered
    # <reasoning stored="..."/> between turns (309 <-> 317 tokens), which
    # invalidated the cached system+tools prefix for the rest of the request.
    if reasoning_cfg:
        cfg = {**cfg, "reasoning": reasoning_cfg}

    kwargs = {
        "temperature": cfg.get("temperature", 0),
        "api_key": api_key,
        "base_url": base_url,
        "config": {**cfg, "base_url": base_url} if base_url else cfg.copy(),
    }
    if cfg.get("auth_mode"):
        kwargs["auth_mode"] = cfg.get("auth_mode")
    if cfg.get("auth_method"):
        kwargs["auth_method"] = cfg.get("auth_method")
    if reasoning_cfg:
        kwargs["reasoning"] = reasoning_cfg
    return kwargs


def _log_resolution_result(context: _FactoryContext, api_key: str | None, base_url: str | None) -> None:
    runtime_selection = _resolve_runtime_provider_selection(context)
    extra_lines = ""
    if runtime_selection.effective_provider == "google":
        nested_cfg = context.cfg.get("config") if isinstance(context.cfg.get("config"), dict) else {}
        vertexai_flag = nested_cfg.get("vertexai") if isinstance(nested_cfg, dict) else None
        if vertexai_flag is None:
            vertexai_flag = context.cfg.get("vertexai")
        api_version = nested_cfg.get("api_version") if isinstance(nested_cfg, dict) else None
        if api_version is None:
            api_version = context.cfg.get("api_version")
        extra_lines = f"\n  Vertex AI: {vertexai_flag}\n  API Version: {api_version}"

    masked_key = f"Present (ID: {APIKeyManager.mask_api_key(str(api_key))})" if api_key else "Missing"
    logger.debug(
        "[LLMFactory] Provider Resolution:\n"
        "  Requested Provider: %s\n"
        "  Effective Provider: %s\n"
        "  Auth Mode: %s\n"
        "  API Key Env: %s\n"
        "  Resolved API Key: %s\n"
        "  Base URL: %s%s",
        context.provider,
        runtime_selection.effective_provider,
        runtime_selection.auth_mode,
        context.api_key_env,
        masked_key,
        base_url,
        extra_lines,
    )


def _warn_if_missing_api_key(provider: str, api_key: str | None) -> None:
    if api_key:
        return
    no_key_allowlist = {"vertex", "vertexai", "antigravity", "mock", "ollama"}
    if provider not in no_key_allowlist:
        logger.warning(
            "⚠️ %s provider에 API 키가 설정되지 않았습니다. "
            "일부 API는 인증이 필요할 수 있습니다.\n"
            "설정 확인: Processor Config > api_key 또는 환경변수 설정.",
            provider,
        )


def _instantiate_direct_llm(provider: str, model_name: str, kwargs: dict[str, Any], db: Any = None):
    try:
        if db:
            kwargs["config"]["db"] = db
        return DirectLLM(provider, model_name, **kwargs)
    except Exception as exc:
        logger.error("[LLMFactory] Failed to create DirectLLM: %s", exc)
        raise ValueError(f"Failed to initialize LLM provider '{provider}': {str(exc)}") from exc


def _get_llm_for_processor(processor: ProcessorUnit, db: Any = None):
    """프로세서 설정에 따라 적절한 LLM 클라이언트를 생성합니다."""
    # Explicit SIWC selection never enters generic provider auth, Env, or key fallback.
    cfg = getattr(processor, "config", None) or {}
    nested = cfg.get("llm_provider")
    configured_provider = cfg.get("provider", nested.get("provider") if isinstance(nested, dict) else None)
    if str(configured_provider or "").strip().lower() == "openai-siwc":
        cfg = dict(cfg)
        _flatten_nested_provider_config(processor, cfg)
        from kait_os_main.services.oauth.flows.openai_siwc import SIWCBinding, availability
        from kait_os_main.services.oauth.flows.openai_siwc_protocol import SIWCError

        blocked = availability()
        if blocked:
            raise SIWCError(blocked)
        try:
            owner = UUID(str(_extract_runtime_user_id()))
            account = UUID(str(cfg.get("siwc_account_id")))
        except (ValueError, TypeError):
            raise SIWCError("runtime_owner_and_account_required") from None
        model = cfg.get("model")
        if not isinstance(model, str) or not 0 < len(model) <= 200:
            raise SIWCError("account_catalog_model_required")
        return DirectLLM("openai-siwc", model, _siwc_binding=SIWCBinding(owner, account))

    context = _build_factory_context(processor)
    owner_only = getattr(processor, "require_owner_credential", False) is True
    pinned_profile = context.cfg.get("oauth_profile_id") if owner_only else None
    api_key = _resolve_api_key(context)
    _inject_processor_secrets(processor, resolved_api_key=api_key)
    if owner_only and context.provider != "mock":
        # Detached tasks must not silently spend a machine key if the selected
        # user secret disappeared. Never infer this policy from editable config.
        if context.credential_source == "none":
            if not pinned_profile or context.cfg.get("oauth_selected_profile_id") != pinned_profile or not context.cfg.get("oauth_token"):
                raise ValueError("Selected OAuth profile is unavailable")
        elif not api_key or context.credential_source not in {"user_env", "explicit"}:
            raise ValueError("Selected owner credential is unavailable")
        elif context.credential_base_url and context.cfg.get("base_url") != context.credential_base_url:
            raise ValueError("Selected credential endpoint differs from the pinned connection")
    base_url = _resolve_base_url(context)
    _log_resolution_result(context, api_key, base_url)

    if not base_url and context.provider == "custom":
        raise ValueError(
            f"Custom provider는 base_url이 필요합니다.\n"
            f"프로세서 설정에서 config.api_base 또는 config.base_url을 설정하세요.\n"
            f"현재 config: {context.cfg}"
        )

    kwargs = _build_llm_kwargs(context.cfg, api_key, base_url)
    if owner_only:
        kwargs.update(max_retries=0, max_tokens=context.cfg["max_tokens"])
    if context.provider == "mock":
        logger.info("[LLMFactory] Mock provider: Model: %s", context.model_name)
        return DirectLLM("mock", context.model_name, **kwargs)

    runtime_selection = _resolve_runtime_provider_selection(context)
    _warn_if_missing_api_key(runtime_selection.effective_provider, api_key)
    if runtime_selection.effective_provider != context.provider:
        logger.info(
            "[LLMFactory] Creating DirectLLM for %s/%s (runtime provider=%s, auth_mode=%s)",
            context.provider,
            context.model_name,
            runtime_selection.effective_provider,
            runtime_selection.auth_mode,
        )
    else:
        logger.info("[LLMFactory] Creating DirectLLM for %s/%s", context.provider, context.model_name)
    return _instantiate_direct_llm(context.provider, context.model_name, kwargs, db=db)


def get_llm_for_processor(processor: ProcessorUnit, db: Any = None):
    """
    프로세서 설정에 따라 적절한 LLM 클라이언트를 생성합니다.
    (orchestrator.py에서 직접 호출하는 경우를 위해 public으로 노출)
    """
    return _get_llm_for_processor(processor, db=db)
