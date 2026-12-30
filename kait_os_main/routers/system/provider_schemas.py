"""
Provider Schema API
프론트엔드가 Provider별 설정 UI를 동적으로 생성할 수 있도록 스키마를 제공합니다.

지원하는 Provider 타입:
- LLM: /providers/ (기존)
- STT: /providers/stt/
- TTS: /providers/tts/
- Music Generation: /providers/music/
"""

from typing import Any, cast

from fastapi import APIRouter, HTTPException

from kait_os_main.core.llm_direct.providers.registry_parts.contracts.core_options import CORE_CONFIG_OPTIONS
from kait_os_main.services.system.provider_manifest_catalog import (
    list_providers_by_type as _list_providers_by_type_ssot,
)
from kait_os_main.services.system.provider_manifest_catalog import (
    load_provider_manifest as _load_provider_manifest_ssot,
)
from kait_os_main.utils.json_utils import clone_json_value

router = APIRouter(prefix="/providers")

# config.model이 단일 진실 소스이므로 model_override는 노출하지 않는다.
HIDDEN_CONFIG_OPTION_KEYS = {"model_override"}

MODEL_UNVERIFIED_WARNING_KEY = "provider_schema.model_unverified"
MODEL_RETIRED_WARNING_KEY = "provider_schema.model_retired"
ENTRY_UNVERIFIED_WARNING_KEY = "provider_schema.option_unverified_keep_disabled"
ENTRY_UNSUPPORTED_WARNING_KEY = "provider_schema.option_unsupported_for_model"


def _clone_json_dict(value: dict[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], clone_json_value(value))


def _clone_json_list(value: list[Any]) -> list[Any]:
    return cast(list[Any], clone_json_value(value))


def _normalize_model_id(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


CORE_CONFIG_OPTION_KEYS = {
    _normalize_model_id(option.get("key"))
    for option in CORE_CONFIG_OPTIONS
    if isinstance(option, dict) and _normalize_model_id(option.get("key"))
}


def _normalize_auth_mode(value: Any) -> str | None:
    normalized = _normalize_model_id(value).lower()
    return normalized or None


def _entry_applies_to_auth_mode(entry: Any, auth_mode: str | None) -> bool:
    if not auth_mode or not isinstance(entry, dict):
        return True

    raw_modes = entry.get("applies_to_auth_modes")
    if not isinstance(raw_modes, list) or not raw_modes:
        return True

    allowed = {_normalize_model_id(mode).lower() for mode in raw_modes if _normalize_model_id(mode)}
    return auth_mode in allowed


def _resolve_auth_mode_override_manifest(manifest: dict[str, Any], auth_mode: str | None) -> dict[str, Any] | None:
    if not auth_mode or not isinstance(manifest, dict):
        return None

    raw_overrides = manifest.get("auth_mode_provider_overrides")
    if not isinstance(raw_overrides, dict):
        return None

    override_provider = _normalize_model_id(raw_overrides.get(auth_mode)).lower()
    manifest_provider = _normalize_model_id(manifest.get("provider")).lower()
    if not override_provider or override_provider == manifest_provider:
        return None

    override_manifest = _load_provider_manifest_ssot(override_provider)
    if not isinstance(override_manifest, dict) or override_manifest.get("hidden"):
        return None

    return _clone_json_dict(override_manifest)


def _resolve_manifest_entries_for_auth_mode(
    manifest: dict[str, Any],
    *,
    auth_mode: str | None,
    entry_key: str,
    override_manifest: dict[str, Any] | None = None,
) -> list[Any]:
    if not isinstance(manifest, dict):
        return []

    source_manifest = override_manifest or manifest

    if auth_mode:
        raw_by_mode = manifest.get(f"{entry_key}_by_auth_mode")
        if isinstance(raw_by_mode, dict):
            mode_entries = raw_by_mode.get(auth_mode)
            if isinstance(mode_entries, list):
                if entry_key == "config_options":
                    merged_entries: list[Any] = []
                    seen_option_keys: set[str] = set()

                    base_entries = manifest.get(entry_key)
                    if isinstance(base_entries, list):
                        for entry in base_entries:
                            if not isinstance(entry, dict):
                                continue
                            option_key = _normalize_model_id(entry.get("key"))
                            if option_key not in CORE_CONFIG_OPTION_KEYS:
                                continue
                            if not _entry_applies_to_auth_mode(entry, auth_mode):
                                continue
                            merged_entries.append(clone_json_value(entry))
                            if option_key:
                                seen_option_keys.add(option_key)

                    for entry in mode_entries:
                        if not isinstance(entry, dict):
                            merged_entries.append(clone_json_value(entry))
                            continue
                        option_key = _normalize_model_id(entry.get("key"))
                        if option_key and option_key in seen_option_keys:
                            merged_entries = [
                                item
                                for item in merged_entries
                                if not isinstance(item, dict) or _normalize_model_id(item.get("key")) != option_key
                            ]
                        merged_entries.append(clone_json_value(entry))
                        if option_key:
                            seen_option_keys.add(option_key)

                    return merged_entries
                return _clone_json_list(mode_entries)

    raw_entries = source_manifest.get(entry_key)
    if not isinstance(raw_entries, list):
        return []

    resolved_entries: list[Any] = []
    for entry in raw_entries:
        if not _entry_applies_to_auth_mode(entry, auth_mode):
            continue
        resolved_entries.append(clone_json_value(entry))
    return resolved_entries


def _find_supported_model_info(supported_models: list[Any], selected_model: str | None) -> dict[str, Any] | None:
    if not selected_model:
        return None
    selected = _normalize_model_id(selected_model)
    if not selected:
        return None
    for model_info in supported_models:
        if not isinstance(model_info, dict):
            continue
        model_id = _normalize_model_id(model_info.get("id"))
        if model_id and model_id == selected:
            return model_info
    return None


def _find_retired_model_info(retired_models: list[Any], selected_model: str | None) -> dict[str, Any] | None:
    if not selected_model:
        return None
    selected = _normalize_model_id(selected_model)
    if not selected:
        return None
    for model_info in retired_models:
        if not isinstance(model_info, dict):
            continue
        model_id = _normalize_model_id(model_info.get("id"))
        if model_id and model_id == selected:
            return model_info
    return None


def _build_model_verification(
    supported_models: list[Any],
    selected_model: str | None,
    retired_models: list[Any] | None = None,
) -> dict[str, Any]:
    normalized_model = _normalize_model_id(selected_model)
    model_info = _find_supported_model_info(supported_models, normalized_model if normalized_model else None)
    retired_model_info = _find_retired_model_info(retired_models or [], normalized_model if normalized_model else None)
    if not normalized_model:
        return {
            "selected_model": None,
            "matched_model_id": None,
            "status": "unspecified",
            "verified": False,
            "warning": None,
            "warning_i18n_key": None,
        }
    if model_info:
        return {
            "selected_model": normalized_model,
            "matched_model_id": _normalize_model_id(model_info.get("id")) or normalized_model,
            "status": "verified",
            "verified": True,
            "warning": None,
            "warning_i18n_key": None,
        }
    if retired_model_info:
        replacement = _normalize_model_id(retired_model_info.get("recommended_replacement"))
        retirement_date = _normalize_model_id(
            retired_model_info.get("retirement_date") or retired_model_info.get("shutdown_date")
        )
        replacement_hint = f" Recommended replacement: '{replacement}'." if replacement else ""
        retirement_hint = f" It retired on {retirement_date}." if retirement_date else ""
        return {
            "selected_model": normalized_model,
            "matched_model_id": None,
            "status": "unverified",
            "verified": False,
            "warning": f"Model '{normalized_model}' is retired and no longer callable.{retirement_hint}{replacement_hint}",
            "warning_i18n_key": MODEL_RETIRED_WARNING_KEY,
            "reason_code": "retired_model",
        }
    return {
        "selected_model": normalized_model,
        "matched_model_id": None,
        "status": "unverified",
        "verified": False,
        "warning": (
            f"Model '{normalized_model}' is not declared in this provider manifest. "
            "Advanced options and native tools are available in compatibility mode and may fail at runtime."
        ),
        "warning_i18n_key": MODEL_UNVERIFIED_WARNING_KEY,
    }


def _coerce_str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [_normalize_model_id(item) for item in value if _normalize_model_id(item)]


def _evaluate_entry_support(
    entry: dict[str, Any],
    *,
    selected_model: str | None,
    selected_model_info: dict[str, Any] | None,
) -> tuple[bool, str | None]:
    applies_to_models = _coerce_str_list(entry.get("applies_to_models"))
    if applies_to_models:
        if not selected_model:
            return False, "requires_model_selection"
        if selected_model not in applies_to_models:
            return False, "model_not_listed"

    required_capabilities = _coerce_str_list(entry.get("applies_to_capabilities"))
    if required_capabilities:
        if not selected_model_info:
            return False, "unknown_model_capabilities"
        supports = set(_coerce_str_list(selected_model_info.get("supports")))
        if not all(cap in supports for cap in required_capabilities):
            return False, "missing_required_capabilities"

    return True, None


def _build_entry_compatibility(
    entry: dict[str, Any],
    *,
    selected_model: str | None,
    selected_model_info: dict[str, Any] | None,
    model_verification: dict[str, Any],
) -> dict[str, Any]:
    verification_status = model_verification.get("status")

    if verification_status == "unspecified":
        return {
            "status": "unspecified",
            "verified": False,
            "reason_code": None,
            "warning": None,
            "warning_i18n_key": None,
        }

    if not model_verification.get("verified"):
        return {
            "status": "unverified",
            "verified": False,
            "reason_code": "model_not_declared",
            "warning": (
                "This setting is not explicitly verified for the selected custom model. "
                "Keep disabled unless you have provider-side confirmation."
            ),
            "warning_i18n_key": ENTRY_UNVERIFIED_WARNING_KEY,
        }

    supported, reason_code = _evaluate_entry_support(
        entry,
        selected_model=selected_model,
        selected_model_info=selected_model_info,
    )
    if supported:
        return {
            "status": "verified",
            "verified": True,
            "reason_code": None,
            "warning": None,
            "warning_i18n_key": None,
        }
    return {
        "status": "unsupported",
        "verified": False,
        "reason_code": reason_code,
        "warning": "This setting is not declared as compatible with the selected model in the manifest.",
        "warning_i18n_key": ENTRY_UNSUPPORTED_WARNING_KEY,
    }


def _normalize_config_option_with_compatibility(
    raw_option: dict[str, Any],
    *,
    selected_model: str | None,
    selected_model_info: dict[str, Any] | None,
    model_verification: dict[str, Any],
) -> dict[str, Any]:
    option = dict(raw_option)
    compatibility = _build_entry_compatibility(
        option,
        selected_model=selected_model,
        selected_model_info=selected_model_info,
        model_verification=model_verification,
    )
    option["compatibility"] = compatibility

    # 미검증 모델에서는 제약 옵션의 boolean 기본값을 fail-safe(비활성)로 강제
    if compatibility.get("status") == "unverified" and str(option.get("type")) == "boolean":
        option["default"] = False

    nested_options = option.get("nested_options")
    if isinstance(nested_options, list):
        normalized_nested: list[dict[str, Any]] = []
        for raw_nested in nested_options:
            if not isinstance(raw_nested, dict):
                continue
            normalized_nested.append(
                _normalize_config_option_with_compatibility(
                    raw_nested,
                    selected_model=selected_model,
                    selected_model_info=selected_model_info,
                    model_verification=model_verification,
                )
            )
        option["nested_options"] = normalized_nested

    return option


@router.get("/{provider}/schema")
async def get_provider_schema(
    provider: str,
    model: str | None = None,
    auth_mode: str | None = None,
) -> dict[str, Any]:
    """
    특정 Provider의 설정 스키마를 반환합니다.

    이 엔드포인트는 프론트엔드가 Provider별로 다른 설정 UI를 동적으로 렌더링할 수 있도록 합니다.

    **Parameters:**
    - provider: Provider 이름 (google, openai, anthropic 등)
    - model: (Optional) 모델 ID. 제공 시 해당 모델에 적용 가능한 native_tools만 필터링

    **사용 예시:**
    ```javascript
    // 전체 스키마
    const schema = await kaitApi.get('/providers/google/schema');

    // 특정 모델에 맞는 스키마 (native_tools 필터링됨)
    const schema = await kaitApi.get('/providers/google/schema?model=gemini-2.5-pro');
    ```

    **응답 예시:**
    ```json
    {
      "provider": "google",
      "display_name": "Google (Gemini)",
      "supported_models": [...],
      "config_options": [...],
      "native_tools": [...],  // model 파라미터가 있으면 필터링됨
      "tool_categories": {    // 프론트엔드가 도구를 분류하는데 사용
        "native_tools": {
          "display_name": "Native Tools",
          "icon": "⚡",
          "description": "프로바이더 내장 도구",
          "exclusive": true  // true면 다른 카테고리 도구와 동시 사용 불가
        }
      }
    }
    ```
    """
    manifest = _load_provider_manifest_ssot(provider)

    if manifest is None:
        # Manifest가 없으면 빈 스키마 반환 (하위 호환성)
        return {
            "provider": provider,
            "display_name": provider.capitalize(),
            "supported_models": [],
            "config_options": [],
            "native_tools": [],
            "tool_categories": {},
            "note": "This provider does not have a schema manifest yet.",
        }

    manifest = _clone_json_dict(manifest)
    selected_auth_mode = _normalize_auth_mode(auth_mode)
    override_manifest = _resolve_auth_mode_override_manifest(manifest, selected_auth_mode)
    supported_models = _resolve_manifest_entries_for_auth_mode(
        manifest,
        auth_mode=selected_auth_mode,
        entry_key="supported_models",
        override_manifest=override_manifest,
    )
    retired_models = _resolve_manifest_entries_for_auth_mode(
        manifest,
        auth_mode=selected_auth_mode,
        entry_key="retired_models",
        override_manifest=override_manifest,
    )
    manifest["supported_models"] = supported_models
    manifest["retired_models"] = retired_models
    manifest["native_tools"] = _resolve_manifest_entries_for_auth_mode(
        manifest,
        auth_mode=selected_auth_mode,
        entry_key="native_tools",
        override_manifest=override_manifest,
    )
    manifest["config_options"] = _resolve_manifest_entries_for_auth_mode(
        manifest,
        auth_mode=selected_auth_mode,
        entry_key="config_options",
        override_manifest=override_manifest,
    )
    manifest["auth_mode"] = selected_auth_mode
    selected_model = _normalize_model_id(model) or None
    selected_model_info = _find_supported_model_info(supported_models, selected_model)
    model_verification = _build_model_verification(supported_models, selected_model, retired_models)

    # ===== Config Options 호환성 메타 주입 =====
    normalized_options: list[dict[str, Any]] = []
    for raw_option in manifest.get("config_options", []) or []:
        if not isinstance(raw_option, dict):
            continue
        option_key = _normalize_model_id(raw_option.get("key"))
        if option_key in HIDDEN_CONFIG_OPTION_KEYS:
            continue
        normalized_options.append(
            _normalize_config_option_with_compatibility(
                raw_option,
                selected_model=selected_model,
                selected_model_info=selected_model_info,
                model_verification=model_verification,
            )
        )
    manifest["config_options"] = normalized_options

    # ===== Native Tools 호환성 메타 주입 + 모델 검증 시에만 필터링 =====
    native_tools = manifest.get("native_tools", []) or []
    normalized_tools: list[dict[str, Any]] = []
    for raw_tool in native_tools:
        if not isinstance(raw_tool, dict):
            continue
        tool = dict(raw_tool)
        tool["compatibility"] = _build_entry_compatibility(
            tool,
            selected_model=selected_model,
            selected_model_info=selected_model_info,
            model_verification=model_verification,
        )
        normalized_tools.append(tool)

    if selected_model and model_verification.get("verified"):
        filtered_tools: list[dict[str, Any]] = []
        for tool in normalized_tools:
            supported, _ = _evaluate_entry_support(
                tool,
                selected_model=selected_model,
                selected_model_info=selected_model_info,
            )
            if supported:
                filtered_tools.append(tool)
        manifest["native_tools"] = filtered_tools
    else:
        manifest["native_tools"] = normalized_tools

    # ===== Tool Categories 메타데이터 추가 =====
    # 프론트엔드가 도구를 어떻게 표시하고 분류할지 백엔드가 정의
    tool_categories = {
        "native_tools": {
            "display_name": "Native Tools",
            "icon": "⚡",
            "description": f"{manifest.get('display_name', provider)} 프로바이더 내장 도구",
            "exclusive": provider == "google",  # Google은 native tools 사용 시 UTCP 도구 사용 불가
            "priority": 1,  # 표시 우선순위 (낮을수록 먼저 표시)
        },
        "mcp": {
            "display_name": "MCP Tools",
            "icon": "🔌",
            "description": "Model Context Protocol 통합 도구",
            "exclusive": False,
            "priority": 2,
        },
        "utcp": {
            "display_name": "UTCP Tools",
            "icon": "🛠️",
            "description": "범용 도구",
            "exclusive": False,
            "priority": 3,
        },
    }

    manifest["tool_categories"] = tool_categories
    manifest["model_verification"] = model_verification

    return manifest


@router.get("/")
async def list_providers() -> dict[str, Any]:
    """
    사용 가능한 모든 Provider 목록과 간단한 정보를 반환합니다.

    **응답 예시:**
    ```json
    {
      "providers": [
        {
          "provider": "google",
          "display_name": "Google (Gemini)",
          "icon": "google",
          "color": "#4285F4"
        },
        ...
      ]
    }
    ```
    """
    return {"providers": _list_providers_by_type_ssot("llm")}


# ========== System One Providers ==========


@router.get("/system-one/")
async def list_system_one_providers() -> dict[str, Any]:
    """Typed evaluation providers; intentionally separate from LLM providers."""
    return {"providers": _list_providers_by_type_ssot("system_one")}


@router.get("/system-one/{provider}/schema")
async def get_system_one_provider_schema(provider: str) -> dict[str, Any]:
    manifest = _load_provider_manifest_ssot(provider, "system_one")
    if manifest is None:
        raise HTTPException(status_code=404, detail="System One provider not found")
    return manifest


# ========== STT Providers ==========


@router.get("/stt/")
async def list_stt_providers() -> dict[str, Any]:
    """
    사용 가능한 모든 STT (Speech-to-Text) Provider 목록을 반환합니다.

    **응답 예시:**
    ```json
    {
      "providers": [
        {
          "provider": "generic",
          "display_name": "OpenAI 호환 STT",
          "icon": "mic",
          "color": "#10A37F"
        },
        ...
      ]
    }
    ```
    """
    return {"providers": _list_providers_by_type_ssot("stt")}


@router.get("/stt/{provider}/schema")
async def get_stt_provider_schema(provider: str) -> dict[str, Any]:
    """
    특정 STT Provider의 설정 스키마를 반환합니다.

    **사용 예시:**
    ```javascript
    const schema = await kaitApi.get('/providers/stt/generic/schema');
    // schema.supported_models, schema.config_options 등 사용
    ```
    """
    manifest = _load_provider_manifest_ssot(provider, "stt")

    if manifest is None:
        return {
            "provider": provider,
            "display_name": provider.capitalize(),
            "supported_models": [],
            "config_options": [],
            "note": "This STT provider does not have a schema manifest yet.",
        }

    return manifest


# ========== TTS Providers ==========


@router.get("/tts/")
async def list_tts_providers() -> dict[str, Any]:
    """
    사용 가능한 모든 TTS (Text-to-Speech) Provider 목록을 반환합니다.

    **응답 예시:**
    ```json
    {
      "providers": [
        {
          "provider": "elevenlabs",
          "display_name": "ElevenLabs TTS",
          "icon": "volume-2",
          "color": "#2ECC71"
        },
        ...
      ]
    }
    ```
    """
    return {"providers": _list_providers_by_type_ssot("tts")}


@router.get("/tts/{provider}/schema")
async def get_tts_provider_schema(provider: str) -> dict[str, Any]:
    """
    특정 TTS Provider의 설정 스키마를 반환합니다.

    **사용 예시:**
    ```javascript
    const schema = await kaitApi.get('/providers/tts/elevenlabs/schema');
    // schema.voices, schema.supported_models 등 사용
    ```
    """
    manifest = _load_provider_manifest_ssot(provider, "tts")

    if manifest is None:
        return {
            "provider": provider,
            "display_name": provider.capitalize(),
            "supported_models": [],
            "config_options": [],
            "voices": {},
            "note": "This TTS provider does not have a schema manifest yet.",
        }

    return manifest


# ========== Music Generation Providers ==========


@router.get("/music/")
async def list_music_generation_providers() -> dict[str, Any]:
    """
    사용 가능한 모든 Music Generation Provider 목록을 반환합니다.

    **응답 예시:**
    ```json
    {
      "providers": [
        {
          "provider": "gemini",
          "display_name": "Gemini Lyria Realtime",
          "icon": "music",
          "color": "#4285F4"
        }
      ]
    }
    ```
    """
    return {"providers": _list_providers_by_type_ssot("music_generation")}


@router.get("/music/{provider}/schema")
async def get_music_generation_provider_schema(provider: str) -> dict[str, Any]:
    """
    특정 Music Generation Provider의 설정 스키마를 반환합니다.

    **사용 예시:**
    ```javascript
    const schema = await kaitApi.get('/providers/music/gemini/schema');
    // schema.supported_models, schema.presets 등 사용
    ```
    """
    manifest = _load_provider_manifest_ssot(provider, "music_generation")

    if manifest is None:
        return {
            "provider": provider,
            "display_name": provider.capitalize(),
            "supported_models": [],
            "config_options": [],
            "note": "This music generation provider does not have a schema manifest yet.",
        }

    return manifest
