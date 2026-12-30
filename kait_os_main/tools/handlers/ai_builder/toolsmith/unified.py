"""Toolsmith unified facade.

- tool_manager: thin delegate to `tool_manager_handler.py`
- toolsmith: unified plan+apply pipeline owner
"""

from __future__ import annotations

import json
from typing import Any, Iterable

from kait_os_main.utils.text_truncation import truncate_text_middle

from .contracts import (
    toolsmith_public_handler,
    TS_INTERNAL_ERROR,
    TS_VALIDATION_FAILED,
    with_action,
)
from .apply_contract import normalize_provider_type
from .workflow_helpers import (
    _DEFAULT_COMPACT_MAX_PAYLOAD_BYTES,
    _DEFAULT_MAX_INTENT_CHARS,
    _MAX_INTENT_CHARS,
    _infer_provider_type,
    _normalize_intent,
    _parse_positive_int,
    _parse_response_options,
    _prune_nulls,
)

_APPLY_OPTION_KEYS: tuple[str, ...] = (
    "dry_run",
    "bind_to_processor",
    "processor_id",
    "smoke_test",
    "strict_required",
    "skip_env_check",
    "native_validation_profile",
)

_AUTO_MINT_DEFAULT_INTENT_CONFIDENCE_THRESHOLD = 0.55
_AUTO_MINT_SUMMARY_MAX_CHARS = 160
_AUTO_MINT_MAX_NEXT_STEPS = 3


def _pick(source: dict[str, Any], keys: Iterable[str]) -> dict[str, Any]:
    return {key: source[key] for key in keys if key in source}


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _extract_auto_mint_build_spec(
    plan_env: dict[str, Any],
    plan_payload: dict[str, Any],
) -> dict[str, Any] | None:
    candidates = [
        plan_payload,
        _as_dict(plan_env.get("data")),
        _as_dict(plan_env.get("plan_result")),
    ]
    for source in candidates:
        build_spec = _as_dict(source.get("build_spec"))
        if build_spec:
            return build_spec
        build_spec_draft = _as_dict(source.get("build_spec_draft"))
        if build_spec_draft:
            return build_spec_draft
        auto_apply = _as_dict(source.get("auto_apply"))
        auto_apply_payload = _as_dict(auto_apply.get("payload"))
        build_spec_from_auto_apply = _as_dict(auto_apply_payload.get("build_spec"))
        if build_spec_from_auto_apply:
            return build_spec_from_auto_apply
        recommended_apply = _as_dict(source.get("recommended_apply_payload"))
        build_spec_from_recommended = _as_dict(recommended_apply.get("build_spec"))
        if build_spec_from_recommended:
            return build_spec_from_recommended

    return None


def _build_auto_mint_recovery_hint(
    *,
    params: dict[str, Any],
    plan_env: dict[str, Any],
    plan_payload: dict[str, Any],
) -> dict[str, Any] | None:
    intent_payload = _normalize_intent(params.get("intent"))
    intent_text = str(intent_payload.get("text") or "").strip()
    if not intent_text and isinstance(params.get("intent"), str):
        intent_text = str(params.get("intent")).strip()

    build_spec = _extract_auto_mint_build_spec(plan_env=plan_env, plan_payload=plan_payload)
    provider_type = normalize_provider_type(
        str(
            build_spec.get("provider_type")
            if isinstance(build_spec, dict) and build_spec.get("provider_type")
            else intent_payload.get("provider_type") or params.get("provider_type") or ""
        )
    )
    if not provider_type:
        provider_type = _infer_provider_type(intent_payload)

    if not provider_type:
        return None

    build_spec_hint: dict[str, Any] = {
        "provider_type": provider_type,
    }
    if provider_type == "http":
        method = str(build_spec.get("method") or "GET").upper() if isinstance(build_spec, dict) else "GET"
        url_template = str(
            build_spec.get("url_template")
            if isinstance(build_spec, dict) and build_spec.get("url_template")
            else "https://api.example.com/search"
        ).strip()
        build_spec_hint.update({"method": method, "url_template": url_template})

    recovery_hint: dict[str, Any] = {
        "build_spec_hint": build_spec_hint,
    }
    if intent_text:
        recovery_hint["intent"] = intent_text
    if isinstance(build_spec, dict):
        if isinstance(build_spec.get("tool_name"), str) and str(build_spec.get("tool_name")).strip():
            recovery_hint["tool_name"] = str(build_spec.get("tool_name")).strip()
    return recovery_hint


def _truncate_auto_mint_summary_text(value: Any, *, max_chars: int = _AUTO_MINT_SUMMARY_MAX_CHARS) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) <= max_chars:
        return text
    return truncate_text_middle(text, max_chars=max_chars).rstrip()


def _extract_auto_mint_confidence(plan_result: dict[str, Any]) -> float | None:
    mechanism = _as_dict(plan_result.get("mechanism"))
    confidence_payload = _as_dict(mechanism.get("intent_resolution_confidence"))
    raw_score = confidence_payload.get("score")
    try:
        return round(float(raw_score), 3)
    except (TypeError, ValueError):
        return None


def _normalize_next_step_candidates(raw_steps: Any) -> list[str]:
    if not isinstance(raw_steps, list):
        return []
    normalized: list[str] = []
    for item in raw_steps:
        text = str(item or "").strip()
        if text and text not in normalized:
            normalized.append(text)
    return normalized


def _build_auto_mint_next_steps(
    *,
    plan_result: dict[str, Any],
    apply_result: dict[str, Any],
    recommended_apply_mode: str,
) -> list[str]:
    explicit_steps = _normalize_next_step_candidates(plan_result.get("next_steps"))
    if explicit_steps:
        return explicit_steps[:_AUTO_MINT_MAX_NEXT_STEPS]

    apply_data = _as_dict(apply_result.get("result"))
    apply_steps = _normalize_next_step_candidates(apply_result.get("next_steps")) or _normalize_next_step_candidates(
        apply_data.get("next_steps")
    )
    if apply_steps:
        return apply_steps[:_AUTO_MINT_MAX_NEXT_STEPS]

    execution_plan = plan_result.get("execution_plan")
    if isinstance(execution_plan, list):
        derived_from_plan = []
        for item in execution_plan:
            if not isinstance(item, dict):
                continue
            description = str(item.get("description") or "").strip()
            if description and description not in derived_from_plan:
                derived_from_plan.append(description)
        if derived_from_plan:
            return derived_from_plan[:_AUTO_MINT_MAX_NEXT_STEPS]

    recommended_mode = str(recommended_apply_mode or "create").strip().lower() or "create"
    if apply_result.get("success") is False:
        return [
            "실패/누락된 build_spec 필드를 보완하세요.",
            f"toolsmith(mode='manual_apply', apply_mode='{recommended_mode}', dry_run=true)로 재검증하세요.",
            "검증 통과 후 dry_run=false로 다시 적용하세요.",
        ][: _AUTO_MINT_MAX_NEXT_STEPS]

    if apply_result.get("success") is True:
        return [
            "dry_run 결과와 resolved_build_spec를 검토하세요.",
            "문제 없으면 dry_run=false로 동일 스펙을 적용하세요.",
            "필요하면 bind_to_processor 또는 smoke_test를 추가하세요.",
        ][: _AUTO_MINT_MAX_NEXT_STEPS]

    return [
        "recommended_apply_payload.build_spec를 검토하세요.",
        f"toolsmith(mode='manual_apply', apply_mode='{recommended_mode}', dry_run=true)로 검증하세요.",
        "검증 후 dry_run=false로 적용하세요.",
    ][: _AUTO_MINT_MAX_NEXT_STEPS]


def _extract_auto_mint_missing_fields(*sources: Any) -> list[str]:
    discovered: list[str] = []

    def _append(value: Any) -> None:
        text = str(value or "").strip()
        if text and text not in discovered:
            discovered.append(text)

    def _walk(value: Any) -> None:
        if isinstance(value, dict):
            direct_missing = value.get("missing_fields")
            if isinstance(direct_missing, list):
                for item in direct_missing:
                    _append(item)
            field = value.get("field")
            if isinstance(field, str):
                _append(field)
            for nested_key in (
                "error_detail",
                "validation_error",
                "detail",
                "clarification",
                "auto_apply",
                "apply_result",
                "plan_result",
                "recommended_apply_payload",
            ):
                nested = value.get(nested_key)
                if nested is not None:
                    _walk(nested)
        elif isinstance(value, list):
            for item in value:
                _walk(item)

    for source in sources:
        _walk(source)

    return discovered


def _build_auto_mint_summary_fields(
    *,
    intent: Any,
    plan_result: dict[str, Any],
    apply_result: dict[str, Any],
) -> dict[str, Any]:
    intent_payload = _normalize_intent(intent)
    summary_source = (
        intent_payload.get("text")
        or " ".join(
            part
            for part in (
                str(intent_payload.get("tool_name") or "").strip(),
                str(intent_payload.get("provider_type") or "").strip(),
            )
            if part
        )
    )
    recommended_apply_payload = _as_dict(plan_result.get("recommended_apply_payload"))
    build_spec_draft = _as_dict(plan_result.get("build_spec_draft"))
    if not build_spec_draft:
        build_spec_draft = _as_dict(recommended_apply_payload.get("build_spec"))
    recommended_apply_mode = str(
        plan_result.get("recommended_action")
        or recommended_apply_payload.get("mode")
        or "create"
    ).strip() or "create"
    summary_fields: dict[str, Any] = {
        "intent_summary": _truncate_auto_mint_summary_text(summary_source),
        "recommended_apply_mode": recommended_apply_mode,
        "confidence": _extract_auto_mint_confidence(plan_result),
        "next_steps": _build_auto_mint_next_steps(
            plan_result=plan_result,
            apply_result=apply_result,
            recommended_apply_mode=recommended_apply_mode,
        ),
    }
    if build_spec_draft:
        summary_fields["build_spec_draft"] = build_spec_draft
    if recommended_apply_payload:
        summary_fields["recommended_apply_payload"] = recommended_apply_payload
    missing_fields = _extract_auto_mint_missing_fields(plan_result, apply_result)
    if missing_fields:
        summary_fields["missing_fields"] = missing_fields
    return summary_fields


def _normalize_toolsmith_mode(raw_mode: Any) -> str:
    mode = str(raw_mode or "auto_mint").strip().lower()
    if mode == "auto":
        return "auto_mint"
    if mode == "apply":
        return "manual_apply"
    return mode


def _safe_dict(raw_value: Any) -> dict[str, Any]:
    if isinstance(raw_value, dict):
        return dict(raw_value)
    return {}


def _measure_payload_bytes(payload: dict[str, Any]) -> int:
    try:
        return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    except Exception:
        return 0


def _mark_payload_truncated(payload: dict[str, Any], *, max_payload_bytes: int, actual_payload_bytes: int) -> None:
    meta = payload.get("meta")
    if not isinstance(meta, dict):
        meta = {}

    limits = meta.get("limits")
    if not isinstance(limits, dict):
        limits = {}
    limits["max_payload_bytes"] = int(max_payload_bytes)
    limits["actual_payload_bytes"] = int(actual_payload_bytes)

    warnings = meta.get("warnings")
    if not isinstance(warnings, list):
        warnings = []
    warning = f"payload truncated to satisfy max_payload_bytes={int(max_payload_bytes)}"
    if warning not in warnings:
        warnings.append(warning)

    meta["truncated"] = True
    meta["limits"] = limits
    meta["warnings"] = warnings
    payload["meta"] = meta
    for _ in range(2):
        limits["actual_payload_bytes"] = _measure_payload_bytes(payload)


def _maybe_prune_payload(payload: dict[str, Any], response_options: dict[str, Any]) -> dict[str, Any]:
    if bool(response_options.get("omit_null_fields")):
        pruned = _prune_nulls(payload)
        if isinstance(pruned, dict):
            payload = pruned
    else:
        payload = dict(payload)

    # compact 기본 정책: 큰 보조 섹션 제거로 토큰 사용량을 제한한다.
    if str(response_options.get("verbosity") or "compact").strip().lower() == "compact":
        data = payload.get("data")
        if isinstance(data, dict):
            compact_data = dict(data)
            for key in ("provider_profiles", "execution_plan", "toolsmith_only_flow"):
                compact_data.pop(key, None)
            payload["data"] = compact_data

    max_payload_bytes = response_options.get("max_payload_bytes")
    try:
        max_payload_limit = int(max_payload_bytes) if max_payload_bytes is not None else 0
    except (TypeError, ValueError):
        max_payload_limit = 0

    if max_payload_limit > 0:
        raw_size = _measure_payload_bytes(payload)
        truncated_by_limit = False
        if raw_size > max_payload_limit:
            data = payload.get("data")
            if isinstance(data, dict):
                compact_data = dict(data)
                for key in ("plan_payload", "apply_payload", "response_options"):
                    compact_data.pop(key, None)
                payload["data"] = compact_data
                raw_size = _measure_payload_bytes(payload)
                truncated_by_limit = True

        if raw_size > max_payload_limit:
            data = payload.get("data")
            if isinstance(data, dict):
                compact_data = dict(data)
                for key in (
                    "provider_profiles",
                    "execution_plan",
                    "toolsmith_only_flow",
                    "plan_result",
                    "apply_result",
                    "auto_mint_recovery",
                    "recovery_hint",
                    "build_spec_draft",
                    "recommended_apply_payload",
                    "created_or_updated_tool",
                    "resolved_build_spec",
                    "action_trace",
                ):
                    compact_data.pop(key, None)
                payload["data"] = compact_data
                raw_size = _measure_payload_bytes(payload)
                truncated_by_limit = True

        if raw_size > max_payload_limit:
            data = payload.get("data")
            if isinstance(data, dict):
                minimal_data: dict[str, Any] = {}
                for key in (
                    "mode",
                    "path",
                    "action",
                    "intent_summary",
                    "recommended_apply_mode",
                    "confidence",
                    "next_steps",
                ):
                    if key in data:
                        minimal_data[key] = data[key]
                payload["data"] = minimal_data or None
                raw_size = _measure_payload_bytes(payload)
                truncated_by_limit = True

        if truncated_by_limit:
            _mark_payload_truncated(
                payload,
                max_payload_bytes=max_payload_limit,
                actual_payload_bytes=raw_size,
            )

    if "success" in payload:
        payload.setdefault("error_code", None)
        payload.setdefault("error_message", None)
        payload.setdefault("data", None)
        payload.setdefault("meta", {})

    return payload


@toolsmith_public_handler(default_error_code=TS_INTERNAL_ERROR)
async def tool_manager(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    from .tool_manager_handler import handle_tool_manager

    return await handle_tool_manager(params, context)


@toolsmith_public_handler(default_error_code=TS_INTERNAL_ERROR)
async def toolsmith(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    from .workflow import toolsmith_apply_tool, toolsmith_plan_tool

    response_options = _parse_response_options(
        params,
        defaults={"max_payload_bytes": _DEFAULT_COMPACT_MAX_PAYLOAD_BYTES},
    )

    mode = _normalize_toolsmith_mode(params.get("mode"))
    if (
        mode == "manual_apply"
        and "response_options" not in params
        and "max_payload_bytes" not in params
        and int(response_options.get("max_payload_bytes") or 0) == 2048
    ):
        response_options = dict(response_options)
        response_options["max_payload_bytes"] = 0
    if mode not in {"auto_mint", "manual_apply"}:
        return {
            "error": "mode must be one of auto_mint|manual_apply",
            "error_code": TS_VALIDATION_FAILED,
            "error_detail": {
                "field": "mode",
                "expected": "auto_mint|manual_apply",
                "received": mode or None,
                "hint": "mode를 auto_mint 또는 manual_apply로 지정하세요.",
            },
            "allowed_modes": ["auto_mint", "manual_apply"],
        }

    if mode == "manual_apply":
        apply_mode = str(params.get("apply_mode") or "create").strip().lower()
        if apply_mode not in {"create", "update", "reuse"}:
            return {
                "error": "apply_mode must be one of create|update|reuse",
                "error_code": TS_VALIDATION_FAILED,
                "error_detail": {
                    "field": "apply_mode",
                    "expected": "create|update|reuse",
                    "received": apply_mode or None,
                    "hint": "manual_apply에서는 apply_mode를 create/update/reuse 중 하나로 지정하세요.",
                },
                "allowed_apply_modes": ["create", "update", "reuse"],
            }

        build_spec = _safe_dict(params.get("build_spec"))
        if not build_spec:
            build_spec = _pick(
                params,
                (
                    "tool_name",
                    "description",
                    "provider_type",
                    "inputs_schema",
                    "outputs_schema",
                    "python_code",
                    "url_template",
                    "method",
                    "headers",
                    "query",
                    "query_params",
                    "body_template",
                    "body_preprocessor",
                    "async_operation",
                    "env_keys",
                    "display_name",
                    "category",
                    "version",
                    "metadata",
                    "icon_url",
                    "tags",
                    "model",
                    "system_prompt",
                    "command_name",
                    "tool_provider",
                ),
            )

        if not build_spec:
            return {
                "error": "build_spec is required for manual_apply mode",
                "error_code": TS_VALIDATION_FAILED,
                "error_detail": {
                    "field": "build_spec",
                    "expected": "object",
                    "received": None,
                    "hint": "manual_apply에서는 build_spec 객체를 포함해야 합니다.",
                },
            }

        apply_payload: dict[str, Any] = {
            "mode": apply_mode,
            "build_spec": build_spec,
            "response_options": response_options,
        }
        for key in _APPLY_OPTION_KEYS:
            if key in params:
                apply_payload[key] = params[key]

        env = await toolsmith_apply_tool(apply_payload, context)
        apply_result = env.get("data") if isinstance(env, dict) and isinstance(env.get("data"), dict) else None
        wrapped_payload = {
                "success": bool(env.get("success")) if isinstance(env, dict) else False,
                "error_code": env.get("error_code") if isinstance(env, dict) else TS_INTERNAL_ERROR,
                "error_message": env.get("error_message") if isinstance(env, dict) else "apply failed",
                "data": {
                    "mode": mode,
                    "path": "manual_apply",
                    "apply_payload": apply_payload if bool(response_options.get("include_apply_payload")) else None,
                    "apply_result": apply_result,
                    "created_or_updated_tool": apply_result.get("created_or_updated_tool") if isinstance(apply_result, dict) else None,
                    "bind_result": apply_result.get("bind_result") if isinstance(apply_result, dict) else None,
                    "availability": apply_result.get("availability") if isinstance(apply_result, dict) else None,
                    "resolved_build_spec": apply_result.get("resolved_build_spec") if isinstance(apply_result, dict) else None,
                    "action_trace": apply_result.get("action_trace") if isinstance(apply_result, dict) else None,
                    "autofilled_fields": apply_result.get("autofilled_fields") if isinstance(apply_result, dict) else None,
                    "next_steps": apply_result.get("next_steps") if isinstance(apply_result, dict) else None,
                    "response_options": response_options,
                },
                "meta": env.get("meta") if isinstance(env, dict) else {},
            }
        return with_action(_maybe_prune_payload(wrapped_payload, response_options), "manual_apply")

    intent = params.get("intent")
    if not intent:
        return {
            "error": "intent is required for auto_mint mode",
            "error_code": TS_VALIDATION_FAILED,
            "error_detail": {
                "field": "intent",
                "expected": "non-empty string or object",
                "received": None,
                "hint": "auto_mint 모드에서는 intent를 반드시 포함해야 합니다.",
            },
        }

    intent_payload = _normalize_intent(intent)
    normalized_intent_text = str(intent_payload.get("text", "")).strip()
    max_intent_chars = _parse_positive_int(
        params.get("max_intent_chars"),
        default=_DEFAULT_MAX_INTENT_CHARS,
        minimum=1,
        maximum=_MAX_INTENT_CHARS,
        field="max_intent_chars",
    )
    if normalized_intent_text and len(normalized_intent_text) > max_intent_chars:
        return {
            "error": "intent exceeds max_intent_chars",
            "error_code": TS_VALIDATION_FAILED,
            "error_detail": {
                "field": "intent",
                "expected": f"length <= {max_intent_chars}",
                "received": len(normalized_intent_text),
                "hint": "intent 길이를 줄이거나 max_intent_chars 값을 증가시키세요.",
            },
            "limits": {"max_intent_chars": max_intent_chars},
        }

    plan_payload: dict[str, Any] = {
        "intent": intent,
        "auto_apply": True,
        "response_options": response_options,
    }
    for key in (
        "target_processor_id",
        "provider_type",
        "include_provider_profiles",
        "candidate_limit",
        "max_intent_chars",
        "intent_confidence_threshold",
    ):
        if key in params:
            plan_payload[key] = params[key]
    if "intent_confidence_threshold" not in plan_payload:
        plan_payload["intent_confidence_threshold"] = _AUTO_MINT_DEFAULT_INTENT_CONFIDENCE_THRESHOLD

    auto_apply_options = _safe_dict(params.get("auto_apply_options"))
    if "dry_run" in params and "dry_run" not in auto_apply_options:
        auto_apply_options["dry_run"] = bool(params.get("dry_run"))
    if "bind_to_processor" in params and "bind_to_processor" not in auto_apply_options:
        auto_apply_options["bind_to_processor"] = bool(params.get("bind_to_processor"))
    if "processor_id" in params and "processor_id" not in auto_apply_options:
        auto_apply_options["processor_id"] = params.get("processor_id")
    if "smoke_test" in params and "smoke_test" not in auto_apply_options:
        auto_apply_options["smoke_test"] = bool(params.get("smoke_test"))
    if "strict_required" in params and "strict_required" not in auto_apply_options:
        auto_apply_options["strict_required"] = bool(params.get("strict_required"))
    if "skip_env_check" in params and "skip_env_check" not in auto_apply_options:
        auto_apply_options["skip_env_check"] = bool(params.get("skip_env_check"))
    if "native_validation_profile" in params and "native_validation_profile" not in auto_apply_options:
        auto_apply_options["native_validation_profile"] = params.get("native_validation_profile")
    if "response_options" not in auto_apply_options:
        auto_apply_options["response_options"] = {
            "verbosity": response_options.get("verbosity"),
            "include_input_contract": bool(response_options.get("include_input_contract")),
            "include_provider_profiles": bool(response_options.get("include_provider_profiles")),
            "include_utcp_guide": bool(response_options.get("include_utcp_guide")),
        }
    if "dry_run" not in auto_apply_options:
        auto_apply_options["dry_run"] = True
    plan_payload["auto_apply_options"] = auto_apply_options

    plan_env = await toolsmith_plan_tool(plan_payload, context)
    plan_data = plan_env.get("data") if isinstance(plan_env, dict) and isinstance(plan_env.get("data"), dict) else {}
    recoverable_validation_failure = bool(
        isinstance(plan_env, dict)
        and plan_env.get("success") is False
        and str(plan_env.get("error_code") or "") == TS_VALIDATION_FAILED
        and (
            isinstance(plan_data.get("plan_result"), dict)
            or isinstance(plan_data.get("clarification"), dict)
        )
    )
    auto_mint_failed = bool(isinstance(plan_env, dict) and plan_env.get("success") is False)
    auto_mint_error = None
    if isinstance(plan_env, dict):
        auto_mint_error = plan_env.get("error") or plan_env.get("error_message")
        if auto_mint_error:
            auto_mint_error = str(auto_mint_error)
        elif auto_mint_failed:
            auto_mint_error = "plan failed"
    effective_plan_result: dict[str, Any] | None
    if recoverable_validation_failure and isinstance(plan_data.get("plan_result"), dict):
        effective_plan_result = dict(plan_data.get("plan_result") or {})
    else:
        effective_plan_result = plan_data if isinstance(plan_data, dict) else None
    wrapped_success = (
        bool(plan_env.get("success"))
        if isinstance(plan_env, dict)
        else False
    ) or recoverable_validation_failure
    wrapped_payload = {
        "success": wrapped_success,
        "error_code": (
            None
            if wrapped_success
            else (plan_env.get("error_code") if isinstance(plan_env, dict) else TS_INTERNAL_ERROR)
        ),
        "error_message": (
            None
            if wrapped_success
            else (
                plan_env.get("error_message")
                if isinstance(plan_env, dict) and plan_env.get("error_message")
                else auto_mint_error or "plan failed"
            )
        ),
        "data": {
            "mode": mode,
            "path": "auto_mint",
            "plan_payload": plan_payload if bool(response_options.get("include_plan_payload")) else None,
            "plan_result": effective_plan_result,
            "apply_result": (
                (effective_plan_result or {}).get("auto_apply")
                if isinstance(effective_plan_result, dict)
                else None
            ),
            "response_options": response_options,
        },
        "meta": plan_env.get("meta") if isinstance(plan_env, dict) else {},
    }
    if isinstance(wrapped_payload.get("data"), dict):
        apply_result = wrapped_payload["data"].get("apply_result")
        summary_fields = _build_auto_mint_summary_fields(
            intent=intent,
            plan_result=effective_plan_result if isinstance(effective_plan_result, dict) else {},
            apply_result=apply_result if isinstance(apply_result, dict) else {},
        )
        missing_fields = _extract_auto_mint_missing_fields(plan_data, effective_plan_result, apply_result)
        if missing_fields:
            summary_fields.setdefault("missing_fields", missing_fields)
        wrapped_payload["data"].update(summary_fields)
    if recoverable_validation_failure:
        wrapped_payload.setdefault("data", {})
        wrapped_payload["data"]["auto_mint_recovery"] = {
            "status": (
                "requires_manual_apply"
                if isinstance(plan_data.get("plan_result"), dict)
                else "requires_clarification"
            ),
            "error_code": plan_env.get("error_code") if isinstance(plan_env, dict) else TS_VALIDATION_FAILED,
            "error_message": auto_mint_error or "validation failed",
            "error_detail": plan_data.get("error_detail") if isinstance(plan_data, dict) else None,
            "clarification": plan_data.get("clarification") if isinstance(plan_data, dict) else None,
        }
    if isinstance(plan_env, dict) and (auto_mint_error or auto_mint_failed):
        recovery_hint = _build_auto_mint_recovery_hint(
            params=params,
            plan_env=plan_env,
            plan_payload=plan_payload,
        )
        if recovery_hint:
            wrapped_payload.setdefault("data", {})
            wrapped_payload["data"]["recovery_hint"] = recovery_hint

    return with_action(_maybe_prune_payload(wrapped_payload, response_options), "auto_mint")


__all__ = ["tool_manager", "toolsmith"]
