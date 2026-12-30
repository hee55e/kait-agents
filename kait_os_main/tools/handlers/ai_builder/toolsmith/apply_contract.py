"""SSOT for toolsmith apply-tool input contract, provider profiles, and validation hints."""

from __future__ import annotations

from typing import Any

from kait_os_main.config.tool_metadata import PROVIDER_METADATA, get_allowed_provider_types

UTCP_GUIDE_SOURCE = "kait_os_main/utcp/UTCP_DEVELOPER_GUIDE.md"

UPDATE_PATCH_FIELDS = (
    "description",
    "inputs_schema",
    "outputs_schema",
    "python_code",
    "url_template",
    "method",
    "headers",
    "body_template",
    "query",
    "query_params",
    "timeout",
    "post_processor",
    "body_preprocessor",
    "async_operation",
    "system_prompt",
    "model",
    "temperature",
    "max_tokens",
    "env_keys",
    "display_name",
    "version",
    "metadata",
    "icon_url",
    "tags",
    "tool_provider",
    "provider_config",
)

_PROVIDER_ALIAS_MAP: dict[str, str] = {
    "python": "native",
    "https": "http",
    "ws": "websocket",
    "wss": "websocket",
}

_TOOLSMITH_PROVIDER_OVERRIDES: dict[str, dict[str, Any]] = {
    "native": {
        "required_fields": [],
        "required_any_of": [
            ["python_code"],
            ["handler"],
            ["module", "function"],
            ["implementation"],
            ["tool_provider"],
            ["provider_config"],
        ],
        "optional_fields": ["module", "function", "handler", "implementation", "native_validation_profile"],
        "notes": "Toolsmith는 native에서 python_code 직작성 또는 handler/module/function 지정 둘 다 허용합니다.",
        "decorator_template": (
            "@tool(name='my_tool', description='도구 설명')\n"
            "def my_tool(param: str) -> str:\n"
            "    return param\n"
        ),
    },
    "http": {
        "required_fields": ["url_template"],
        "optional_fields": [
            "method",
            "headers",
            "body_template",
            "query",
            "timeout",
            "post_processor",
            "body_preprocessor",
            "async_operation",
        ],
    },
    "llm": {
        "required_fields": ["system_prompt"],
        "optional_fields": ["model", "temperature", "max_tokens", "provider"],
    },
    "cli": {
        "required_fields": ["command_name"],
        "optional_fields": ["param_style", "command_template", "flag_mapping", "output_format", "working_dir", "env_vars"],
    },
}

_FIELD_HELP_TEXT: dict[str, str] = {
    "build_spec": "build_spec 객체 자체가 누락되었습니다.",
    "build_spec.tool_name": "생성/수정/재사용 대상 도구 이름입니다.",
    "build_spec.description": "도구 설명입니다. create 모드에서 기본 설명이 자동 보정될 수 있습니다.",
    "build_spec.provider_type": "실행 provider 타입입니다. 예: native/http/cli/terminal/graphql 등",
    "build_spec.python_code": "native/python 시 execute(params) 함수를 포함한 코드입니다.",
    "build_spec.native_validation_profile": "native/python 코드 검증 프로파일(open|balanced|strict)입니다.",
    "build_spec.url_template": "HTTP 호출 URL 템플릿입니다.",
    "build_spec.system_prompt": "LLM provider의 시스템 프롬프트입니다.",
    "build_spec.<at_least_one_patch_field>": "update 모드는 최소 1개 변경 필드가 필요합니다.",
}


def normalize_provider_type(provider_type: str | None) -> str:
    normalized = str(provider_type or "").strip().lower()
    if not normalized:
        return ""
    return _PROVIDER_ALIAS_MAP.get(normalized, normalized)


def _sorted_unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for value in values:
        item = str(value or "").strip()
        if not item or item in seen:
            continue
        seen.add(item)
        deduped.append(item)
    return deduped


def _collect_registry_provider_types() -> set[str]:
    registry_types, _handler_manifests = _collect_handler_registry_snapshot()
    return registry_types


def _collect_handler_registry_snapshot() -> tuple[set[str], dict[str, dict[str, Any]]]:
    registry_types: set[str] = set()
    handler_manifests: dict[str, dict[str, Any]] = {}

    try:
        from kait_os_main.tools.handlers.registry import get_handler_registry

        registry = get_handler_registry()
        for raw_provider_type in registry.list_provider_types():
            normalized_provider = normalize_provider_type(raw_provider_type) or str(raw_provider_type or "").strip().lower()
            if not normalized_provider:
                continue

            registry_types.add(normalized_provider)
            info = registry.get_handler_info(raw_provider_type) or {}
            manifest = info.get("manifest") if isinstance(info, dict) else {}
            manifest = manifest if isinstance(manifest, dict) else {}

            capabilities = manifest.get("capabilities")
            if not isinstance(capabilities, dict):
                capabilities = {}

            required_extras = manifest.get("required_extras", info.get("required_extras", []))
            if not isinstance(required_extras, list):
                required_extras = []

            handler_meta = {
                "handler_name": manifest.get("handler_name") or info.get("class_name"),
                "class_name": info.get("class_name"),
                "category": manifest.get("category") or info.get("category"),
                "display_name": manifest.get("display_name"),
                "description": manifest.get("description"),
                "version": manifest.get("version"),
                "required_extras": _sorted_unique([str(item) for item in required_extras]),
                "capabilities": capabilities,
            }

            if normalized_provider not in handler_manifests:
                handler_manifests[normalized_provider] = handler_meta

            provider_aliases = info.get("provider_types", []) if isinstance(info, dict) else []
            if isinstance(provider_aliases, list):
                for alias in provider_aliases:
                    normalized_alias = normalize_provider_type(alias) or str(alias or "").strip().lower()
                    if not normalized_alias:
                        continue
                    registry_types.add(normalized_alias)
                    handler_manifests.setdefault(normalized_alias, handler_meta)
    except Exception:
        return set(), {}

    return registry_types, handler_manifests


def _build_profile_from_metadata(
    provider_type: str,
    *,
    registry_types: set[str] | None = None,
    handler_manifests: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    normalized = normalize_provider_type(provider_type) or "native"
    metadata = PROVIDER_METADATA.get(normalized, {}) if isinstance(PROVIDER_METADATA, dict) else {}
    override = _TOOLSMITH_PROVIDER_OVERRIDES.get(normalized, {})
    if registry_types is None or handler_manifests is None:
        discovered_registry_types, discovered_handler_manifests = _collect_handler_registry_snapshot()
        resolved_registry_types = registry_types if registry_types is not None else discovered_registry_types
        resolved_handler_manifests = handler_manifests if handler_manifests is not None else discovered_handler_manifests
    else:
        resolved_registry_types = registry_types
        resolved_handler_manifests = handler_manifests
    handler_manifest = resolved_handler_manifests.get(normalized, {}) if isinstance(resolved_handler_manifests, dict) else {}

    if isinstance(override, dict) and "required_fields" in override:
        required_fields_source = override.get("required_fields", [])
    else:
        required_fields_source = metadata.get("required_fields", []) if isinstance(metadata, dict) else []
    required_fields = _sorted_unique([str(field) for field in required_fields_source])
    required_any_of = [
        _sorted_unique([str(field) for field in group if str(field).strip()])
        for group in (override.get("required_any_of", []) if isinstance(override, dict) else [])
        if isinstance(group, list)
    ]

    optional_fields = _sorted_unique(
        [str(field) for field in override.get("optional_fields", [])]
        + [str(field) for field in metadata.get("optional_fields", [])]
    )
    aliases = _sorted_unique([str(item) for item in metadata.get("aliases", [])] if isinstance(metadata, dict) else [])
    is_registry_supported = normalized in resolved_registry_types if resolved_registry_types else bool(handler_manifest)
    if normalized in {"native", "python"}:
        is_registry_supported = True

    profile = {
        "provider_type": normalized,
        "display_name": metadata.get("name") or handler_manifest.get("display_name") or normalized,
        "description": metadata.get("description") or handler_manifest.get("description") or "",
        "category": metadata.get("category") or "dynamic",
        "required_fields": required_fields,
        "required_any_of": required_any_of,
        "optional_fields": optional_fields,
        "aliases": aliases,
        "supported_by_handler_registry": is_registry_supported,
        "default_template": metadata.get("default_template"),
    }
    if handler_manifest:
        profile["handler_manifest"] = {
            "handler_name": handler_manifest.get("handler_name"),
            "class_name": handler_manifest.get("class_name"),
            "category": handler_manifest.get("category"),
            "required_extras": handler_manifest.get("required_extras", []),
            "capabilities": handler_manifest.get("capabilities", {}),
            "version": handler_manifest.get("version"),
        }
        profile["execution_category"] = handler_manifest.get("category")
        profile["required_extras"] = handler_manifest.get("required_extras", [])
    elif normalized in {"native", "python"}:
        profile["handler_manifest"] = {
            "handler_name": "native_fallback",
            "class_name": "NativeHandler",
            "category": profile.get("category") or "common",
            "required_extras": [],
            "capabilities": {},
            "version": None,
        }
        profile["execution_category"] = profile["handler_manifest"]["category"]
        profile["required_extras"] = []
    if override.get("notes"):
        profile["notes"] = str(override["notes"])
    if override.get("decorator_template"):
        profile["decorator_template"] = str(override["decorator_template"])
    return profile


def build_provider_profiles() -> dict[str, dict[str, Any]]:
    allowed_provider_types = _sorted_unique([normalize_provider_type(item) for item in get_allowed_provider_types(include_dynamic=True)])
    registry_types, handler_manifests = _collect_handler_registry_snapshot()
    provider_types = _sorted_unique([*allowed_provider_types, *sorted(registry_types)])
    profiles: dict[str, dict[str, Any]] = {}
    for provider_type in provider_types:
        if provider_type in profiles:
            continue
        profiles[provider_type] = _build_profile_from_metadata(
            provider_type,
            registry_types=registry_types,
            handler_manifests=handler_manifests,
        )

    # UX alias: python을 native의 별칭으로 항상 노출
    if "native" in profiles:
        python_profile = dict(profiles["native"])
        python_profile["provider_type"] = "python"
        python_profile["alias_for"] = "native"
        aliases = [*python_profile.get("aliases", []), "native"]
        python_profile["aliases"] = _sorted_unique([str(item) for item in aliases])
        profiles["python"] = python_profile

    return dict(sorted(profiles.items(), key=lambda item: item[0]))


def resolve_provider_profile(provider_type: str | None) -> dict[str, Any] | None:
    normalized = normalize_provider_type(provider_type)
    if not normalized and str(provider_type or "").strip().lower() == "python":
        normalized = "python"
    profiles = build_provider_profiles()
    if not normalized:
        return None
    if normalized in profiles:
        return profiles[normalized]
    # fallback: 동적 provider도 최소 프로필 제공
    registry_types, handler_manifests = _collect_handler_registry_snapshot()
    return _build_profile_from_metadata(
        normalized,
        registry_types=registry_types,
        handler_manifests=handler_manifests,
    )


def build_mode_templates(
    tool_name_hint: str = "my_tool",
    provider_type_hint: str | None = "native",
) -> dict[str, dict[str, Any]]:
    provider_type = normalize_provider_type(provider_type_hint) or "native"
    create_build_spec: dict[str, Any] = {
        "tool_name": tool_name_hint,
        "description": "도구 설명",
        "provider_type": provider_type,
        "inputs_schema": {"type": "object", "properties": {}, "required": []},
        "outputs_schema": {"type": "object", "properties": {"result": {"type": "object"}}},
    }

    if provider_type in {"native", "python"}:
        create_build_spec["python_code"] = "def execute(params):\n    return {'result': params}\n"
        create_build_spec["native_validation_profile"] = "open"
    elif provider_type == "http":
        create_build_spec["url_template"] = "https://api.example.com/v1/resource"
        create_build_spec["method"] = "GET"
        create_build_spec["query"] = {"q": "${inputs.query}"}
    elif provider_type == "llm":
        create_build_spec["model"] = "gpt-4o-mini"
        create_build_spec["system_prompt"] = "You are a reliable tool executor."
        create_build_spec["temperature"] = 0.3
    elif provider_type == "cli":
        create_build_spec["command_name"] = ""
        create_build_spec["param_style"] = "named"
    else:
        create_build_spec["tool_provider"] = {"provider_type": provider_type}

    return {
        "create": {
            "mode": "create",
            "build_spec": create_build_spec,
        },
        "update": {
            "mode": "update",
            "build_spec": {
                "tool_name": tool_name_hint,
                "description": "업데이트할 설명",
            },
        },
        "reuse": {
            "mode": "reuse",
            "build_spec": {
                "tool_name": tool_name_hint,
            },
        },
    }


def _build_provider_specific_required_fields(profiles: dict[str, dict[str, Any]]) -> tuple[dict[str, list[str]], dict[str, list[list[str]]]]:
    provider_specific: dict[str, list[str]] = {}
    provider_any_of: dict[str, list[list[str]]] = {}
    for provider_type, profile in profiles.items():
        required = [f"build_spec.{field}" for field in profile.get("required_fields", [])]
        if required:
            provider_specific[provider_type] = required

        raw_groups = profile.get("required_any_of", [])
        groups: list[list[str]] = []
        if isinstance(raw_groups, list):
            for group in raw_groups:
                if not isinstance(group, list):
                    continue
                group_fields = [f"build_spec.{field}" for field in group if str(field).strip()]
                if group_fields:
                    groups.append(group_fields)
        if groups:
            provider_any_of[provider_type] = groups
    return provider_specific, provider_any_of


def build_required_fields_by_mode(
    provider_profiles: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    profiles = provider_profiles if isinstance(provider_profiles, dict) else build_provider_profiles()
    provider_specific, provider_any_of = _build_provider_specific_required_fields(profiles)
    return {
        "create": {
            "common": ["build_spec.tool_name", "build_spec.description", "build_spec.provider_type"],
            "provider_specific": provider_specific,
            "provider_any_of": provider_any_of,
            "strict_mode_note": (
                "strict_required=true일 때 provider별 required/provider_any_of 규칙을 엄격 적용합니다. "
                "단, provider_any_of는 그룹 중 하나만 충족해도 통과합니다."
            ),
        },
        "update": {
            "common": ["build_spec.tool_name"],
            "at_least_one_patch_field": [f"build_spec.{field}" for field in UPDATE_PATCH_FIELDS],
        },
        "reuse": {
            "common": ["build_spec.tool_name"],
        },
    }


def build_missing_field_details(
    missing_fields: list[str],
    *,
    provider_type: str | None = None,
) -> list[dict[str, Any]]:
    normalized_missing = _sorted_unique([str(field) for field in missing_fields])
    profile = resolve_provider_profile(provider_type)
    details: list[dict[str, Any]] = []
    for field in normalized_missing:
        detail: dict[str, Any] = {"field": field, "reason": _FIELD_HELP_TEXT.get(field, "필수 필드가 누락되었습니다.")}
        if field == "build_spec.<at_least_one_patch_field>":
            detail["allowed_patch_fields"] = [f"build_spec.{name}" for name in UPDATE_PATCH_FIELDS]
        if field == "build_spec.provider_type":
            detail["allowed_provider_types"] = sorted(build_provider_profiles().keys())
        if profile:
            field_name = field.removeprefix("build_spec.")
            if field_name in profile.get("required_fields", []):
                detail["required_by_provider"] = profile.get("provider_type")
            for group in profile.get("required_any_of", []):
                if isinstance(group, list) and field_name in group:
                    detail["required_any_of_group"] = [f"build_spec.{name}" for name in group]
        details.append(detail)
    return details


def build_apply_input_contract(
    tool_name_hint: str = "my_tool",
    provider_type_hint: str | None = None,
    *,
    include_provider_profiles: bool = True,
    include_mode_templates: bool = True,
    include_utcp_guide: bool = True,
    include_strict_validation_policy: bool = True,
) -> dict[str, Any]:
    profiles = build_provider_profiles()
    contract: dict[str, Any] = {
        "required_fields_by_mode": build_required_fields_by_mode(provider_profiles=profiles),
        "provider_profile": resolve_provider_profile(provider_type_hint),
    }
    if include_mode_templates:
        contract["mode_templates"] = build_mode_templates(tool_name_hint=tool_name_hint, provider_type_hint=provider_type_hint)
    if include_provider_profiles:
        contract["provider_profiles"] = profiles
    if include_utcp_guide:
        contract["utcp_guide_compact"] = _build_utcp_guide_compact(provider_type_hint)
    if include_strict_validation_policy:
        contract["strict_validation_policy"] = build_strict_validation_policy(
            provider_type_hint=provider_type_hint,
            provider_profiles=profiles,
        )
    return contract


def _build_utcp_guide_compact(provider_type_hint: str | None = None) -> dict[str, Any]:
    profile = resolve_provider_profile(provider_type_hint)
    normalized_provider = normalize_provider_type(provider_type_hint) or "native"
    create_template = build_mode_templates(
        tool_name_hint="my_tool",
        provider_type_hint=normalized_provider,
    ).get("create", {})

    required_fields = []
    required_any_of = []
    if isinstance(profile, dict):
        required_fields = [str(item) for item in profile.get("required_fields", []) if str(item).strip()]
        raw_any_of = profile.get("required_any_of", [])
        if isinstance(raw_any_of, list):
            for group in raw_any_of:
                if not isinstance(group, list):
                    continue
                cleaned = [str(item) for item in group if str(item).strip()]
                if cleaned:
                    required_any_of.append(cleaned)

    return {
        "source": UTCP_GUIDE_SOURCE,
        "core_rules": [
            "provider_type별 required/any_of를 먼저 충족한 뒤 apply 실행",
            "HTTP는 query를 표준 필드로 사용하고 query_params는 호환 alias로만 취급",
            "환경변수는 ${env.KEY} + env_keys를 함께 유지",
            "생성 순서는 plan -> apply(dry_run) -> apply(real) -> bind -> smoke_test",
        ],
        "canonical_field_map": {
            "http_query_field": "query",
            "legacy_aliases": {
                "query_params": "query",
                "name": "tool_name",
                "inputs": "inputs_schema",
                "outputs": "outputs_schema",
            },
        },
        "provider_focus": {
            "provider_type": normalized_provider,
            "required_fields": required_fields,
            "required_any_of": required_any_of,
            "create_template": create_template.get("build_spec", {}),
        },
    }


def build_strict_validation_policy(
    *,
    provider_type_hint: str | None = None,
    provider_profiles: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    profiles = provider_profiles if isinstance(provider_profiles, dict) else build_provider_profiles()
    normalized_provider = normalize_provider_type(provider_type_hint) or "native"
    profile = profiles.get(normalized_provider) or resolve_provider_profile(normalized_provider) or {}
    required_all = ["tool_name", "description", "provider_type"]
    required_all.extend([str(item) for item in profile.get("required_fields", []) if str(item).strip()])
    required_all = _sorted_unique(required_all)

    required_any_of: list[list[str]] = []
    for group in profile.get("required_any_of", []):
        if not isinstance(group, list):
            continue
        cleaned = [str(item) for item in group if str(item).strip()]
        if cleaned:
            required_any_of.append(cleaned)

    return {
        normalized_provider: {
            "require_all": required_all,
            "require_any_of": required_any_of,
            "note": "strict에서도 require_any_of는 그룹 중 하나만 충족하면 통과합니다.",
            "source": UTCP_GUIDE_SOURCE,
        }
    }


def build_apply_usage_hints(
    tool_name_hint: str = "my_tool",
    provider_type_hint: str | None = None,
) -> dict[str, Any]:
    profiles = build_provider_profiles()
    required_by_mode = build_required_fields_by_mode(provider_profiles=profiles)
    return {
        "build_spec_required": "build_spec는 mode별 최소 필드를 따라야 하며, strict_required=false면 제약을 최대한 완화합니다.",
        "strict_required": (
            "strict_required=true일 때만 provider별 엄격 필드(및 update 패치 최소 1개) 검증을 강제합니다. "
            "기본(false)은 실행 가능한 최소 정보 중심으로 동작합니다."
        ),
        "required_fields_by_mode": required_by_mode,
        "mode_templates": build_mode_templates(tool_name_hint=tool_name_hint, provider_type_hint=provider_type_hint),
        "provider_profile": resolve_provider_profile(provider_type_hint),
        "provider_profiles": profiles,
        "utcp_guide_compact": _build_utcp_guide_compact(provider_type_hint),
        "strict_validation_policy": build_strict_validation_policy(
            provider_type_hint=provider_type_hint,
            provider_profiles=profiles,
        ),
    }


__all__ = [
    "UPDATE_PATCH_FIELDS",
    "build_apply_input_contract",
    "build_apply_usage_hints",
    "build_missing_field_details",
    "build_mode_templates",
    "build_provider_profiles",
    "build_required_fields_by_mode",
    "build_strict_validation_policy",
    "normalize_provider_type",
    "resolve_provider_profile",
]
