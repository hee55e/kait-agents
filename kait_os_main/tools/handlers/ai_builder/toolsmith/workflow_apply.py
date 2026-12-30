"""Toolsmith apply workflow."""

from __future__ import annotations

import copy
from typing import Any

from .apply_contract import (
    build_apply_input_contract,
    build_missing_field_details,
    resolve_provider_profile,
)
from .contracts import (
    TS_ENV_MISSING,
    TS_INTERNAL_ERROR,
    TS_TOOL_ALREADY_EXISTS,
    TS_TOOL_NOT_FOUND,
    TS_VALIDATION_FAILED,
    toolsmith_public_handler,
    unwrap_toolsmith_data,
)
from .workflow_helpers import (
    _MODE_SET,
    _autofill_create_build_spec,
    _collect_build_spec_validation_diagnostics,
    _extract_autofilled_fields,
    _extract_inline_build_spec,
    _normalize_build_spec,
    _normalize_env_keys,
    _parse_response_options,
    _prune_nulls,
    _safe_dict,
    _trace,
)


def _pick_first_missing_field(missing_fields: list[str]) -> str:
    for field in missing_fields:
        if str(field).strip():
            return str(field).strip()
    return "build_spec"


def _build_validation_error_payload(
    *,
    missing_fields: list[str],
    provider_type_hint: str,
    hint: str,
    strict_validation_policy: dict[str, Any] | None = None,
    diagnostics: dict[str, Any] | None = None,
    required_fields_by_mode: dict[str, Any] | None = None,
    provider_profile: dict[str, Any] | None = None,
    received: Any = None,
) -> dict[str, Any]:
    primary_field = _pick_first_missing_field(missing_fields)
    error_detail: dict[str, Any] = {
        "field": primary_field,
        "expected": "non-empty value",
        "received": received,
        "hint": hint,
    }
    any_of_groups = []
    if isinstance(diagnostics, dict):
        raw_groups = diagnostics.get("required_any_of_groups", [])
        if isinstance(raw_groups, list):
            any_of_groups = [
                [f"build_spec.{str(field).strip()}" for field in group if str(field).strip()]
                for group in raw_groups
                if isinstance(group, list)
            ]
            any_of_groups = [group for group in any_of_groups if group]
    if any_of_groups:
        error_detail["require_any_of"] = any_of_groups
        error_detail["expected"] = "at least one require_any_of group must be satisfied"

    payload: dict[str, Any] = {
        "error": f"{primary_field} is required",
        "error_code": TS_VALIDATION_FAILED,
        "error_detail": error_detail,
        "missing_fields": missing_fields,
        "missing_fields_detail": build_missing_field_details(missing_fields, provider_type=provider_type_hint),
        "required_fields_by_mode": required_fields_by_mode,
        "provider_profile": provider_profile,
    }
    if isinstance(strict_validation_policy, dict):
        payload["strict_validation_policy"] = strict_validation_policy
    return payload


def _optional_contract_payload(
    *,
    response_options: dict[str, Any],
    input_contract: dict[str, Any] | None,
    utcp_guide_compact: dict[str, Any] | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"response_options": dict(response_options)}
    if bool(response_options.get("include_input_contract")) and isinstance(input_contract, dict):
        payload["input_contract"] = input_contract
    if bool(response_options.get("include_utcp_guide")) and isinstance(utcp_guide_compact, dict):
        payload["utcp_guide_compact"] = utcp_guide_compact
    return payload


def _finalize_toolsmith_payload(payload: dict[str, Any], response_options: dict[str, Any]) -> dict[str, Any]:
    if bool(response_options.get("omit_null_fields")):
        pruned = _prune_nulls(payload)
        return pruned if isinstance(pruned, dict) else payload
    return payload


@toolsmith_public_handler(default_error_code=TS_INTERNAL_ERROR)
async def toolsmith_apply_tool(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    from .binding import bind_tool_to_processor
    from .creation import create_user_tool, update_user_tool
    from .discovery import get_tool_info, list_user_env_keys

    response_options = _parse_response_options(params)
    include_input_contract = bool(response_options.get("include_input_contract"))
    include_provider_profiles = bool(response_options.get("include_provider_profiles"))
    include_utcp_guide = bool(response_options.get("include_utcp_guide"))

    mode = str(params.get("mode", "")).strip().lower()
    if mode not in _MODE_SET:
        fallback_contract = build_apply_input_contract(
            provider_type_hint=str(params.get("provider_type") or "").strip(),
            include_provider_profiles=include_provider_profiles,
            include_mode_templates=include_input_contract,
            include_utcp_guide=include_utcp_guide,
            include_strict_validation_policy=True,
        )
        payload = {
            "error": "mode must be one of create|update|reuse",
            "error_code": TS_VALIDATION_FAILED,
            "error_detail": {
                "field": "mode",
                "expected": "create|update|reuse",
                "received": mode or None,
                "hint": "mode를 create/update/reuse 중 하나로 지정하세요.",
            },
            "allowed_modes": sorted(_MODE_SET),
            **_optional_contract_payload(
                response_options=response_options,
                input_contract=fallback_contract,
                utcp_guide_compact=fallback_contract.get("utcp_guide_compact"),
            ),
        }
        return _finalize_toolsmith_payload(payload, response_options)

    raw_build_spec = params.get("build_spec")
    build_spec = copy.deepcopy(raw_build_spec) if isinstance(raw_build_spec, dict) else {}
    if not build_spec:
        build_spec = _extract_inline_build_spec(params)
    build_spec = _normalize_build_spec(build_spec)
    native_validation_profile = str(params.get("native_validation_profile", "") or "").strip().lower()
    if native_validation_profile and native_validation_profile not in {"open", "balanced", "strict"}:
        payload = {
            "error": "native_validation_profile must be one of open|balanced|strict",
            "error_code": TS_VALIDATION_FAILED,
            "error_detail": {
                "field": "native_validation_profile",
                "expected": "open|balanced|strict",
                "received": native_validation_profile,
                "hint": "native_validation_profile은 open, balanced, strict 중 하나여야 합니다.",
            },
            "allowed_native_validation_profile": ["open", "balanced", "strict"],
            "response_options": dict(response_options),
        }
        return _finalize_toolsmith_payload(payload, response_options)
    if native_validation_profile and not str(build_spec.get("native_validation_profile", "")).strip():
        build_spec["native_validation_profile"] = native_validation_profile
    strict_required = bool(params.get("strict_required", False))
    autofilled_fields: list[str] = []
    if mode == "create" and not strict_required:
        before_autofill = dict(build_spec)
        build_spec = _autofill_create_build_spec(build_spec)
        autofilled_fields = _extract_autofilled_fields(before_autofill, build_spec)

    provider_type_hint = str(build_spec.get("provider_type", "")).strip()
    tool_name_hint = str(build_spec.get("tool_name", "")).strip() or "my_tool"
    input_contract = build_apply_input_contract(
        tool_name_hint,
        provider_type_hint=provider_type_hint,
        include_provider_profiles=include_provider_profiles,
        include_mode_templates=include_input_contract,
        include_utcp_guide=include_utcp_guide,
        include_strict_validation_policy=True,
    )
    provider_profile = resolve_provider_profile(provider_type_hint)
    utcp_guide_compact = (
        input_contract.get("utcp_guide_compact")
        if include_utcp_guide and isinstance(input_contract, dict)
        else None
    )
    strict_validation_policy = (
        input_contract.get("strict_validation_policy")
        if isinstance(input_contract, dict)
        else None
    )

    if not build_spec:
        common_required = (
            input_contract.get("required_fields_by_mode", {})
            .get(mode, {})
            .get("common", [])
        )
        missing_fields = ["build_spec", *[str(item) for item in common_required if str(item).strip()]]
        payload = _build_validation_error_payload(
            missing_fields=missing_fields,
            provider_type_hint=provider_type_hint,
            hint="build_spec 객체를 포함하고 mode별 필수 필드를 채우세요.",
            strict_validation_policy=strict_validation_policy,
            required_fields_by_mode=input_contract.get("required_fields_by_mode"),
            provider_profile=provider_profile,
            received=None,
        )
        payload.update(
            _optional_contract_payload(
                response_options=response_options,
                input_contract=input_contract,
                utcp_guide_compact=utcp_guide_compact,
            )
        )
        return _finalize_toolsmith_payload(payload, response_options)

    tool_name = str(build_spec.get("tool_name", "")).strip()
    if not tool_name:
        missing_fields = ["build_spec.tool_name"]
        payload = _build_validation_error_payload(
            missing_fields=missing_fields,
            provider_type_hint=provider_type_hint,
            hint="build_spec.tool_name을 snake_case 문자열로 지정하세요.",
            strict_validation_policy=strict_validation_policy,
            required_fields_by_mode=input_contract.get("required_fields_by_mode"),
            provider_profile=provider_profile,
            received=build_spec.get("tool_name"),
        )
        payload.update(
            _optional_contract_payload(
                response_options=response_options,
                input_contract=input_contract,
                utcp_guide_compact=utcp_guide_compact,
            )
        )
        return _finalize_toolsmith_payload(payload, response_options)

    dry_run = bool(params.get("dry_run", False))
    bind_to_processor = bool(params.get("bind_to_processor", False))
    processor_id = params.get("processor_id")
    smoke_test = bool(params.get("smoke_test", False))
    skip_env_check = bool(params.get("skip_env_check", False))

    action_trace: list[dict[str, Any]] = []
    if mode == "create":
        action_trace.append(
            _trace(
                "autofill",
                "ok" if autofilled_fields else "skipped",
                strict_required=strict_required,
                autofilled_fields=autofilled_fields,
            )
        )

    exists_env = await get_tool_info({"tool_name": tool_name}, context)
    exists_ok, exists_data, exists_error_code, exists_error_message = unwrap_toolsmith_data(exists_env)
    if exists_ok and isinstance(exists_data, dict):
        exists = True
    elif exists_error_code == TS_TOOL_NOT_FOUND:
        exists = False
    else:
        payload = {
            "error": exists_error_message or "Failed to check tool existence",
            "error_code": exists_error_code or TS_INTERNAL_ERROR,
            "resolved_build_spec": build_spec,
            "autofilled_fields": autofilled_fields,
        }
        payload.update(
            _optional_contract_payload(
                response_options=response_options,
                input_contract=input_contract,
                utcp_guide_compact=utcp_guide_compact,
            )
        )
        return _finalize_toolsmith_payload(payload, response_options)

    action_trace.append(_trace("check_conflict", "ok", exists=exists))

    if mode == "create" and exists:
        payload = {
            "error": f"Tool '{tool_name}' already exists",
            "error_code": TS_TOOL_ALREADY_EXISTS,
            "action_trace": action_trace,
            "resolved_build_spec": build_spec,
            "autofilled_fields": autofilled_fields,
        }
        payload.update(
            _optional_contract_payload(
                response_options=response_options,
                input_contract=input_contract,
                utcp_guide_compact=utcp_guide_compact,
            )
        )
        return _finalize_toolsmith_payload(payload, response_options)
    if mode in {"update", "reuse"} and not exists:
        payload = {
            "error": f"Tool '{tool_name}' not found",
            "error_code": TS_TOOL_NOT_FOUND,
            "action_trace": action_trace,
            "resolved_build_spec": build_spec,
            "autofilled_fields": autofilled_fields,
        }
        payload.update(
            _optional_contract_payload(
                response_options=response_options,
                input_contract=input_contract,
                utcp_guide_compact=utcp_guide_compact,
            )
        )
        return _finalize_toolsmith_payload(payload, response_options)

    diagnostics = _collect_build_spec_validation_diagnostics(
        mode,
        build_spec,
        strict_create=strict_required,
        strict_update=strict_required,
    )
    missing_fields = list(diagnostics.get("missing_fields", []))
    if missing_fields:
        payload = _build_validation_error_payload(
            missing_fields=missing_fields,
            provider_type_hint=provider_type_hint,
            hint=(
                "strict_required=true에서는 provider별 필수 항목을 엄격 검증합니다. "
                "require_any_of 그룹 중 하나를 먼저 충족하세요."
            ),
            strict_validation_policy=strict_validation_policy,
            diagnostics=diagnostics,
            required_fields_by_mode=input_contract.get("required_fields_by_mode"),
            provider_profile=provider_profile,
            received=build_spec,
        )
        payload.update(
            {
                "action_trace": action_trace,
                "resolved_build_spec": build_spec,
                "autofilled_fields": autofilled_fields,
            }
        )
        payload.update(
            _optional_contract_payload(
                response_options=response_options,
                input_contract=input_contract,
                utcp_guide_compact=utcp_guide_compact,
            )
        )
        return _finalize_toolsmith_payload(payload, response_options)

    required_env_keys = _normalize_env_keys(build_spec.get("env_keys"))

    missing_env_keys: list[str] = []
    env_check_status = "ok"
    env_check_reason: str | None = None
    if skip_env_check:
        env_check_status = "skipped"
        env_check_reason = "skip_env_check=true"
    elif mode == "create":
        if required_env_keys:
            env_env = await list_user_env_keys({}, context)
            env_ok, env_data, env_error_code, env_error_message = unwrap_toolsmith_data(env_env)
            if not env_ok or not isinstance(env_data, dict):
                payload = {
                    "error": env_error_message or "Failed to inspect user env keys",
                    "error_code": env_error_code or TS_INTERNAL_ERROR,
                    "action_trace": action_trace,
                    "resolved_build_spec": build_spec,
                    "autofilled_fields": autofilled_fields,
                }
                payload.update(
                    _optional_contract_payload(
                        response_options=response_options,
                        input_contract=input_contract,
                        utcp_guide_compact=utcp_guide_compact,
                    )
                )
                return _finalize_toolsmith_payload(payload, response_options)
            user_keys = {
                str(item.get("key", "")).strip().upper()
                for item in env_data.get("env_keys", [])
                if isinstance(item, dict) and item.get("key")
            }
            missing_env_keys = sorted([key for key in required_env_keys if key.upper() not in user_keys])
    else:
        usability = exists_data.get("usability") if isinstance(exists_data, dict) else None
        if isinstance(usability, dict):
            missing_env_keys = [
                str(key).strip()
                for key in usability.get("missing_env_keys", [])
                if str(key).strip()
            ]
        else:
            env_check_status = "unknown"
            env_check_reason = "tool_info_without_usability"

    if missing_env_keys:
        action_trace.append(_trace("check_env", "failed", missing_env_keys=missing_env_keys))
        payload = {
            "error": f"Missing required env keys: {', '.join(missing_env_keys)}",
            "error_code": TS_ENV_MISSING,
            "action_trace": action_trace,
            "resolved_build_spec": build_spec,
            "autofilled_fields": autofilled_fields,
        }
        payload.update(
            _optional_contract_payload(
                response_options=response_options,
                input_contract=input_contract,
                utcp_guide_compact=utcp_guide_compact,
            )
        )
        return _finalize_toolsmith_payload(payload, response_options)

    if env_check_status == "unknown":
        action_trace.append(_trace("check_env", "unknown", reason=env_check_reason))
    elif env_check_status == "skipped":
        action_trace.append(_trace("check_env", "skipped", reason=env_check_reason))
    else:
        action_trace.append(_trace("check_env", "ok", missing_env_keys=[]))

    if dry_run:
        action_trace.append(_trace("dry_run", "ok"))
        payload = {
            "action_trace": action_trace,
            "created_or_updated_tool": None,
            "bind_result": None,
            "resolved_build_spec": build_spec,
            "autofilled_fields": autofilled_fields,
            "next_steps": [
                "dry_run=false로 재실행하여 실제 변경을 적용하세요.",
                "bind_to_processor=true를 사용하면 프로세서 바인딩까지 자동화됩니다.",
            ],
        }
        payload.update(
            _optional_contract_payload(
                response_options=response_options,
                input_contract=input_contract,
                utcp_guide_compact=utcp_guide_compact,
            )
        )
        return _finalize_toolsmith_payload(payload, response_options)

    created_or_updated_tool: dict[str, Any] | None = None
    if mode == "create":
        create_payload = dict(build_spec)
        if native_validation_profile and not str(create_payload.get("native_validation_profile", "")).strip():
            create_payload["native_validation_profile"] = native_validation_profile
        create_env = await create_user_tool(create_payload, context)
        ok, data, error_code, error_message = unwrap_toolsmith_data(create_env)
        action_trace.append(_trace("create", "ok" if ok else "failed"))
        if not ok:
            payload = {
                "error": error_message or "Create failed",
                "error_code": error_code or TS_INTERNAL_ERROR,
                "action_trace": action_trace,
                "resolved_build_spec": build_spec,
                "autofilled_fields": autofilled_fields,
            }
            payload.update(
                _optional_contract_payload(
                    response_options=response_options,
                    input_contract=input_contract,
                    utcp_guide_compact=utcp_guide_compact,
                )
            )
            return _finalize_toolsmith_payload(payload, response_options)
        created_or_updated_tool = data if isinstance(data, dict) else {}
    elif mode == "update":
        update_payload = dict(build_spec)
        if native_validation_profile and not str(update_payload.get("native_validation_profile", "")).strip():
            update_payload["native_validation_profile"] = native_validation_profile
        update_env = await update_user_tool(update_payload, context)
        ok, data, error_code, error_message = unwrap_toolsmith_data(update_env)
        action_trace.append(_trace("update", "ok" if ok else "failed"))
        if not ok:
            payload = {
                "error": error_message or "Update failed",
                "error_code": error_code or TS_INTERNAL_ERROR,
                "action_trace": action_trace,
                "resolved_build_spec": build_spec,
                "autofilled_fields": autofilled_fields,
            }
            payload.update(
                _optional_contract_payload(
                    response_options=response_options,
                    input_contract=input_contract,
                    utcp_guide_compact=utcp_guide_compact,
                )
            )
            return _finalize_toolsmith_payload(payload, response_options)
        created_or_updated_tool = data if isinstance(data, dict) else {}
    else:
        created_or_updated_tool = {"tool_name": tool_name, "mode": "reuse"}
        action_trace.append(_trace("reuse", "ok"))

    bind_result: dict[str, Any] | None = None
    if bind_to_processor:
        bind_payload = {"tool_name": tool_name}
        if processor_id:
            bind_payload["processor_id"] = processor_id
        bind_env = await bind_tool_to_processor(bind_payload, context)
        ok, data, error_code, error_message = unwrap_toolsmith_data(bind_env)
        action_trace.append(_trace("bind", "ok" if ok else "failed"))
        if not ok:
            payload = {
                "error": error_message or "Bind failed",
                "error_code": error_code or TS_INTERNAL_ERROR,
                "action_trace": action_trace,
                "created_or_updated_tool": created_or_updated_tool,
                "resolved_build_spec": build_spec,
                "autofilled_fields": autofilled_fields,
            }
            payload.update(
                _optional_contract_payload(
                    response_options=response_options,
                    input_contract=input_contract,
                    utcp_guide_compact=utcp_guide_compact,
                )
            )
            return _finalize_toolsmith_payload(payload, response_options)
        bind_result = data if isinstance(data, dict) else {}
    else:
        action_trace.append(_trace("bind", "skipped"))

    if smoke_test:
        smoke_env = await get_tool_info({"tool_name": tool_name}, context)
        ok, data, error_code, _error_message = unwrap_toolsmith_data(smoke_env)
        smoke_ok = bool(ok and isinstance(data, dict))
        if error_code == TS_TOOL_NOT_FOUND:
            smoke_ok = False
        action_trace.append(_trace("smoke_test", "ok" if smoke_ok else "failed", exists=smoke_ok))
        if not smoke_ok:
            payload = {
                "error": f"Smoke test failed: tool '{tool_name}' is not discoverable",
                "error_code": TS_INTERNAL_ERROR,
                "action_trace": action_trace,
                "created_or_updated_tool": created_or_updated_tool,
                "bind_result": bind_result,
                "resolved_build_spec": build_spec,
                "autofilled_fields": autofilled_fields,
            }
            payload.update(
                _optional_contract_payload(
                    response_options=response_options,
                    input_contract=input_contract,
                    utcp_guide_compact=utcp_guide_compact,
                )
            )
            return _finalize_toolsmith_payload(payload, response_options)
    else:
        action_trace.append(_trace("smoke_test", "skipped"))

    payload = {
        "action_trace": action_trace,
        "created_or_updated_tool": created_or_updated_tool,
        "bind_result": bind_result,
        "availability": {
            # bind_to_processor는 current processor.allowed_tools를 즉시 갱신하고,
            # 같은 요청 안의 다음 재귀 스텝에서 발생하는 후속 LLM 호출부터
            # tool/function binding이 in-turn hot-rebind 될 수 있다.
            # 이미 provider로 발행된 단일 호출 payload를 되돌려 바꾸지는 않는다.
            "same_turn_hot_reload": bool(bind_to_processor),
            "effective_from": "next_recursion_step_after_bind" if bind_to_processor else "after_apply",
        },
        "resolved_build_spec": build_spec,
        "autofilled_fields": autofilled_fields,
        "next_steps": [
            "get_tool_info로 최종 스펙을 검증하세요.",
            "필요하면 get_processor_tools로 바인딩 상태를 확인하세요.",
            "bind_to_processor=true이면 새 도구는 같은 요청 안의 다음 재귀 스텝에서 발생하는 후속 LLM 호출부터 함수 목록/LLM 바인딩에 반영될 수 있습니다. 이미 발행된 단일 모델 호출 payload를 되돌려 바꾸지는 않습니다.",
        ],
    }
    payload.update(
        _optional_contract_payload(
            response_options=response_options,
            input_contract=input_contract,
            utcp_guide_compact=utcp_guide_compact,
        )
    )
    return _finalize_toolsmith_payload(payload, response_options)
