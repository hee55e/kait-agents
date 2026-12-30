"""Toolsmith planning workflow."""

from __future__ import annotations

import re
from typing import Any

from .apply_contract import (
    build_apply_input_contract,
    normalize_provider_type,
    resolve_provider_profile,
)
from .contracts import (
    TS_INTERNAL_ERROR,
    TS_TOOL_NOT_FOUND,
    TS_VALIDATION_FAILED,
    toolsmith_public_handler,
    unwrap_toolsmith_data,
)
from .workflow_helpers import (
    _DEFAULT_INTENT_CONFIDENCE_THRESHOLD,
    _DEFAULT_MAX_INTENT_CHARS,
    _DEFAULT_PLAN_CANDIDATE_LIMIT,
    _enrich_http_intent_from_text,
    _estimate_intent_resolution_confidence,
    _MAX_INTENT_CHARS,
    _MAX_PLAN_CANDIDATE_LIMIT,
    _assess_reuse_confidence,
    _build_plan_search_targets,
    _build_spec_draft,
    _collect_candidate_tools,
    _extract_candidate_name,
    _extract_mode_hint,
    _fallback_tool_name_from_intent,
    _infer_provider_type,
    _is_sum_intent,
    _normalize_intent,
    _parse_probability,
    _parse_positive_int,
    _parse_response_options,
    _prune_nulls,
    _truncate_text,
)


@toolsmith_public_handler(default_error_code=TS_INTERNAL_ERROR)
async def toolsmith_plan_tool(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    from .discovery import get_tool_info, list_tools
    from .workflow_apply import toolsmith_apply_tool

    candidate_limit = _parse_positive_int(
        params.get("candidate_limit"),
        default=_DEFAULT_PLAN_CANDIDATE_LIMIT,
        minimum=1,
        maximum=_MAX_PLAN_CANDIDATE_LIMIT,
        field="candidate_limit",
    )
    max_intent_chars = _parse_positive_int(
        params.get("max_intent_chars"),
        default=_DEFAULT_MAX_INTENT_CHARS,
        minimum=1,
        maximum=_MAX_INTENT_CHARS,
        field="max_intent_chars",
    )
    intent_confidence_threshold = _parse_probability(
        params.get("intent_confidence_threshold"),
        default=_DEFAULT_INTENT_CONFIDENCE_THRESHOLD,
        field="intent_confidence_threshold",
    )

    intent_payload = _normalize_intent(params.get("intent"))
    if not intent_payload.get("text") and not intent_payload.get("tool_name"):
        return {"error": "intent is required", "error_code": TS_VALIDATION_FAILED}

    intent_text, intent_truncated = _truncate_text(intent_payload.get("text"), max_chars=max_intent_chars)
    intent_payload["text"] = intent_text

    response_options = _parse_response_options(
        params,
        defaults={"include_provider_profiles": bool(params.get("include_provider_profiles", False))},
    )
    include_provider_profiles = bool(response_options.get("include_provider_profiles"))
    include_utcp_guide = bool(response_options.get("include_utcp_guide"))
    include_apply_contract = bool(response_options.get("include_apply_contract"))
    verbosity = str(response_options.get("verbosity") or "compact").strip().lower()
    include_execution_details = verbosity == "verbose"
    include_provider_profile = include_execution_details or include_provider_profiles or include_apply_contract

    mode_hint = _extract_mode_hint(intent_payload)
    extracted_tool_name = _extract_candidate_name(intent_payload)
    tool_name = extracted_tool_name or _fallback_tool_name_from_intent(intent_payload)
    tool_name_inferred_low_confidence = not bool(extracted_tool_name)
    explicit_provider_type = normalize_provider_type(
        str(params.get("provider_type") or intent_payload.get("provider_type") or "").strip()
    )
    provider_type = explicit_provider_type or _infer_provider_type(intent_payload)
    if provider_type == "http":
        intent_payload = _enrich_http_intent_from_text(intent_payload)
    auto_apply_requested = bool(params.get("auto_apply", False))
    raw_auto_apply_options = params.get("auto_apply_options")
    auto_apply_options = raw_auto_apply_options if isinstance(raw_auto_apply_options, dict) else {}
    search_targets = _build_plan_search_targets(
        intent_payload,
        intent_text=intent_text,
        tool_name=extracted_tool_name,
        candidate_limit=candidate_limit,
    )

    candidate_tools: list[dict[str, Any]] = []
    search_warnings: list[str] = []
    if search_targets:
        candidate_tools, search_warnings = await _collect_candidate_tools(
            list_tools_func=list_tools,
            context=context,
            search_targets=search_targets,
            intent_text=intent_text,
            candidate_limit=candidate_limit,
        )

    intent_resolution_confidence = _estimate_intent_resolution_confidence(
        intent_payload=intent_payload,
        intent_text=intent_text,
        extracted_tool_name=extracted_tool_name,
        inferred_tool_name=tool_name,
        provider_type=provider_type,
        explicit_provider_type=explicit_provider_type,
        candidate_tools=candidate_tools,
    )

    # intent에서 tool_name을 확실히 추출하지 못한 경우(tool_name fallback),
    # 후보 재사용 판정에서 이름 불일치 페널티를 주지 않는다.
    reuse_confidence = _assess_reuse_confidence(
        candidate_tools,
        tool_name=tool_name if not tool_name_inferred_low_confidence else "",
    )

    exists = False
    exists_error: str | None = None
    if tool_name:
        exists_env = await get_tool_info({"tool_name": tool_name}, context)
        ok, data, _error_code, _error_message = unwrap_toolsmith_data(exists_env)
        exists = bool(ok and isinstance(data, dict))
        if not ok and _error_code != TS_TOOL_NOT_FOUND:
            exists_error = _error_message or "tool_lookup_failed"

    if exists:
        recommended_action = "update"
        decision_basis = "name_conflict_existing_tool"
    elif candidate_tools and reuse_confidence.get("passes"):
        recommended_action = "reuse"
        decision_basis = "candidate_tools_high_confidence"
    elif candidate_tools:
        recommended_action = "create"
        decision_basis = "candidate_confidence_below_threshold"
    else:
        recommended_action = "create"
        decision_basis = "no_conflict_and_no_reusable_candidate"

    warnings: list[str] = []
    if mode_hint:
        if mode_hint == "create" and exists:
            warnings.append("intent는 create를 원하지만 동일 이름 도구가 이미 존재해 update를 권장합니다.")
        elif mode_hint == "update" and not exists:
            warnings.append("intent는 update를 원하지만 동일 이름 도구가 없어 create/reuse를 권장합니다.")
        elif mode_hint == "reuse" and (not candidate_tools or not reuse_confidence.get("passes")):
            warnings.append("intent는 reuse를 원하지만 신뢰도 높은 재사용 후보를 찾지 못해 create를 권장합니다.")
        else:
            recommended_action = mode_hint
            decision_basis = f"intent_mode_hint:{mode_hint}"

    confidence_score = float(intent_resolution_confidence.get("score", 0.0))
    low_confidence_requires_clarification = (
        recommended_action == "create"
        and confidence_score < float(intent_confidence_threshold)
        and not bool(extracted_tool_name)
        and not bool(explicit_provider_type)
    )
    if low_confidence_requires_clarification:
        payload = {
            "error": "intent resolution confidence below threshold; clarification required",
            "error_code": TS_VALIDATION_FAILED,
            "error_detail": {
                "field": "intent",
                "expected": "tool_name/provider_type가 충분히 특정된 intent",
                "received": intent_text or None,
                "hint": "tool_name, provider_type, 핵심 입출력 계약을 함께 명시하세요.",
            },
            "clarification": {
                "required_fields": ["tool_name", "provider_type"],
                "recommended_fields": ["inputs_schema", "outputs_schema"],
                "example": {
                    "tool_name": "web_search_compact",
                    "provider_type": "http",
                    "inputs_schema": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                        "required": ["query"],
                    },
                    "outputs_schema": {
                        "type": "object",
                        "properties": {"results": {"type": "array"}},
                        "required": ["results"],
                    },
                },
            },
            "mechanism": {
                "decision_basis": decision_basis,
                "recommended_action": recommended_action,
                "intent_resolution_confidence": intent_resolution_confidence,
                "intent_confidence_threshold": intent_confidence_threshold,
            },
            "warnings": search_warnings[:3],
            "response_options": response_options,
        }
        if bool(response_options.get("omit_null_fields")):
            return _prune_nulls(payload)
        return payload

    explicit_http_plan_requested = bool(explicit_provider_type) or bool(
        re.search(r"\b(http|https|rest|endpoint|webhook)\b", intent_text, re.IGNORECASE)
    )
    if (
        recommended_action == "create"
        and provider_type == "http"
        and explicit_http_plan_requested
        and not str(intent_payload.get("url_template") or intent_payload.get("url") or "").strip()
    ):
        payload = {
            "error": "HTTP intent is missing an endpoint URL; clarification required",
            "error_code": TS_VALIDATION_FAILED,
            "error_detail": {
                "field": "intent.url_template",
                "expected": "explicit http(s) endpoint URL",
                "received": None,
                "hint": "endpoint URL을 구조화 intent의 url_template에 넣거나 자연어에 전체 URL을 명시하세요.",
            },
            "clarification": {
                "required_fields": ["url_template"],
                "recommended_fields": ["method", "headers", "body_template", "env_keys"],
            },
            "mechanism": {
                "decision_basis": decision_basis,
                "recommended_action": recommended_action,
                "provider_type": provider_type,
            },
            "warnings": search_warnings[:3],
            "response_options": response_options,
        }
        if bool(response_options.get("omit_null_fields")):
            return _prune_nulls(payload)
        return payload

    required_env_keys: list[str] = []
    if recommended_action == "reuse" and candidate_tools:
        first = candidate_tools[0]
        if isinstance(first, dict):
            required_env_keys = list(first.get("required_env_keys", []))

    if recommended_action == "create" and tool_name_inferred_low_confidence:
        warnings.append(
            f"tool_name을 intent로부터 자동 추정했습니다({tool_name}). 충돌 회피를 위해 build_spec.tool_name 명시를 권장합니다."
        )
    if candidate_tools and not reuse_confidence.get("passes"):
        warnings.append("재사용 후보는 존재하지만 이름/매치 신뢰도가 낮아 create를 권장합니다.")
    if provider_type == "http" and not required_env_keys:
        warnings.append("HTTP 도구는 API 키 등 env_keys가 필요할 가능성이 높습니다.")
    if _is_sum_intent(intent_text):
        warnings.append("계산/변환 intent로 판단되어 무관한 검색 도구 추천은 제외했습니다.")
    if intent_truncated:
        warnings.append(f"intent가 {max_intent_chars}자로 절단되었습니다. 핵심 요구사항을 앞부분에 배치하세요.")
    if exists_error:
        warnings.append("도구 존재 확인 중 비정상 응답이 있어 이름 충돌 판정 신뢰도가 낮습니다.")
    warnings.extend(search_warnings[:3])

    risk = {
        "level": "medium" if recommended_action == "update" else "low",
        "warnings": warnings,
    }
    apply_contract = build_apply_input_contract(
        tool_name or "my_tool",
        provider_type_hint=provider_type,
        include_provider_profiles=include_provider_profiles,
        include_utcp_guide=include_utcp_guide,
        include_strict_validation_policy=True,
    )
    provider_profile = resolve_provider_profile(provider_type)

    required_fields_by_mode = apply_contract.get("required_fields_by_mode", {})
    mode_requirements = required_fields_by_mode.get(recommended_action, {})
    execution_plan = [
        {
            "step": "confirm_mode",
            "description": f"추천 모드={recommended_action}. mode_hint={mode_hint or 'auto'}",
        },
        {
            "step": "fill_build_spec",
            "description": "build_spec를 채우고 provider 프로필의 required/any_of를 확인",
            "required_common": mode_requirements.get("common", []),
        },
        {
            "step": "apply",
            "description": "toolsmith_apply_tool(mode, build_spec, dry_run/bind_to_processor 옵션) 실행",
        },
    ]
    if recommended_action == "create":
        execution_plan.append(
            {
                "step": "validate_env",
                "description": "필요 env key를 list_user_env_keys/check_env_available로 선검증",
            }
        )
    if auto_apply_requested:
        execution_plan.append(
            {
                "step": "auto_apply",
                "description": "auto_apply=true로 즉시 apply를 연계 실행 (기본 dry_run=true)",
            }
        )

    target_processor_id = params.get("target_processor_id")
    recommended_apply_payload: dict[str, Any] = {
        "mode": recommended_action,
        "build_spec": _build_spec_draft(intent_payload, provider_type, tool_name),
        "dry_run": True,
        "strict_required": True,
    }
    if target_processor_id:
        recommended_apply_payload["bind_to_processor"] = True
        recommended_apply_payload["processor_id"] = target_processor_id

    plan_data = {
        "recommended_action": recommended_action,
        "candidate_tools": candidate_tools,
        "required_env_keys": required_env_keys,
        "build_spec_draft": dict(recommended_apply_payload["build_spec"]),
        "provider_profile": provider_profile if include_provider_profile else None,
        "provider_profiles": apply_contract.get("provider_profiles") if include_provider_profiles else None,
        "execution_plan": execution_plan if include_execution_details else None,
        "recommended_apply_payload": recommended_apply_payload,
        "toolsmith_only_flow": (
            [
                "toolsmith_plan_tool(intent)로 recommended_apply_payload 확보",
                "recommended_apply_payload 그대로 toolsmith_apply_tool에 dry_run=true 실행",
                "검증 통과 후 dry_run=false로 동일 payload 재실행",
                "필요 시 bind_to_processor=true + processor_id로 바인딩",
                "smoke_test=true로 discoverability 확인",
            ]
            if include_execution_details
            else None
        ),
        "utcp_guide_compact": apply_contract.get("utcp_guide_compact") if include_utcp_guide else None,
        "mechanism": {
            "mode_hint": mode_hint or None,
            "decision_basis": decision_basis,
            "tool_exists": exists,
            "provider_type": provider_type,
            "search_targets": search_targets,
            "candidate_limit": candidate_limit,
            "intent_max_chars": max_intent_chars,
            "intent_truncated": intent_truncated,
            "reuse_confidence": reuse_confidence,
            "tool_name_inferred_low_confidence": tool_name_inferred_low_confidence,
            "intent_resolution_confidence": intent_resolution_confidence,
            "intent_confidence_threshold": intent_confidence_threshold,
        },
        "apply_contract": apply_contract if include_apply_contract else None,
        "risk": risk,
        "warnings": warnings,
        "target_processor_id": target_processor_id,
        "auto_apply": None,
        "response_options": response_options,
    }

    if auto_apply_requested:
        allowed_auto_apply_option_keys = {
            "dry_run",
            "bind_to_processor",
            "processor_id",
            "smoke_test",
            "strict_required",
            "skip_env_check",
            "native_validation_profile",
            "response_options",
        }
        auto_apply_payload: dict[str, Any] = {
            "mode": recommended_action,
            "build_spec": dict(plan_data["build_spec_draft"]),
        }
        for key in allowed_auto_apply_option_keys:
            if key in auto_apply_options:
                auto_apply_payload[key] = auto_apply_options[key]
        if "dry_run" not in auto_apply_payload:
            auto_apply_payload["dry_run"] = True
        if not isinstance(auto_apply_payload.get("response_options"), dict):
            auto_apply_payload["response_options"] = {
                "verbosity": response_options.get("verbosity"),
                "include_input_contract": bool(response_options.get("include_input_contract")),
                "include_provider_profiles": bool(response_options.get("include_provider_profiles")),
                "include_utcp_guide": bool(response_options.get("include_utcp_guide")),
            }
        if auto_apply_payload.get("bind_to_processor") and not auto_apply_payload.get("processor_id"):
            target_processor_id = params.get("target_processor_id")
            if target_processor_id:
                auto_apply_payload["processor_id"] = target_processor_id

        auto_apply_env = await toolsmith_apply_tool(auto_apply_payload, context)
        auto_apply_ok, auto_apply_data, auto_apply_error_code, auto_apply_error_message = unwrap_toolsmith_data(auto_apply_env)
        auto_apply_summary = {
            "requested": True,
            "success": bool(auto_apply_ok),
            "error_code": auto_apply_error_code,
            "error_message": auto_apply_error_message,
            "payload": auto_apply_payload if bool(response_options.get("include_apply_payload")) else None,
            "result": auto_apply_data if isinstance(auto_apply_data, dict) else None,
        }
        plan_data["auto_apply"] = auto_apply_summary

        if not auto_apply_ok:
            error_payload = {
                "error": auto_apply_error_message or "Auto apply failed",
                "error_code": auto_apply_error_code or TS_INTERNAL_ERROR,
                "plan_result": plan_data,
            }
            if bool(response_options.get("omit_null_fields")):
                error_payload = _prune_nulls(error_payload)
            return error_payload

    if bool(response_options.get("omit_null_fields")):
        return _prune_nulls(plan_data)
    return plan_data
