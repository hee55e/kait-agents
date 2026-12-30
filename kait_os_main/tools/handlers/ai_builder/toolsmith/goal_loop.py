"""Goal-driven Toolsmith loop for UTCP JSON generation."""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any
from uuid import UUID

from kait_os_main.core.common.tool_result_summary import truncate_tool_result_text_for_model_context
from kait_os_main.tools.handlers.filesystem.contracts.envelope import FS_CONTRACT_META_KEY, attach_contract_meta

from .apply_contract import normalize_provider_type
from .contracts import (
    TS_INTERNAL_ERROR,
    TS_TOOL_ALREADY_EXISTS,
    TS_VALIDATION_FAILED,
    toolsmith_public_handler,
    unwrap_toolsmith_data,
)
from .shared_context import get_context_with_fallback
from .workflow_helpers import (
    _fallback_tool_name_from_intent,
    _normalize_env_keys,
    _parse_positive_int,
    _parse_response_options,
    _prune_nulls,
    _truncate_text,
)

_DEFAULT_MAX_ITERATIONS = 3
_MAX_MAX_ITERATIONS = 6
_DEFAULT_CANDIDATE_LIMIT = 8
_MAX_CANDIDATE_LIMIT = 20
_DEFAULT_MAX_GOAL_CHARS = 4000
_MAX_GOAL_CHARS = 20000
_DEFAULT_TARGET_CATEGORY = "ai_builder/custom"
_DEFAULT_RESPONSE_MAX_PAYLOAD_BYTES = 2048
_DEFAULT_INCLUDE_TEXT_FIELDS = False
_DEFAULT_GUIDE_EXCERPT_MAX_CHARS = 6000
_ALLOWED_GOAL_ACTIONS = {"draft", "auto_apply"}
_ALLOWED_RESEARCH_MODES = {"off", "recommended", "required"}
_ALLOWED_FINAL_OUTPUT_MODES = {"tool_args_json", "utcp_manifest"}
_EXTERNAL_PROVIDER_TYPES = {"http", "https", "graphql", "grpc", "websocket", "mcp", "sse", "http_stream"}
_TOOL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,63}$")

_GOAL_LOOP_INVARIANTS: tuple[str, ...] = (
    "UTCP_DEVELOPER_GUIDE.md must be referenced before emitting tool JSON.",
    "AI-friendly contract: minimal required inputs and explicit output schema.",
    "Context budget first: avoid redundant fields and cap payload by max_payload_bytes.",
    "Canonical-first: prefer one composable tool over many overlapping tools.",
    "Handler debt is forbidden: keep logic split by responsibility.",
    "Plugin-first: optional capabilities should stay installable as plugins.",
    "JSON-only output contract: final artifact must be valid single-tool UTCP JSON.",
)

_JSON_ONLY_INSTRUCTION = (
    "Return only one valid UTCP tool JSON object. "
    "No prose, no markdown, no extra keys outside contract."
)

_DEFAULT_MISSION_DIRECTIVE = (
    "Drive the goal to completion with maximum rigor. "
    "Before final JSON, verify UTCP contract fitness, remove duplicate arguments, "
    "prefer minimal canonical tool surfaces, and produce deterministic outputs."
)


def _safe_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    return {}


def _safe_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return list(value)
    return []


def _safe_bool(value: Any, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "y", "on"}:
            return True
        if normalized in {"0", "false", "no", "n", "off"}:
            return False
    return bool(value)


def _extract_options(params: dict[str, Any]) -> dict[str, Any]:
    return _safe_dict(params.get("options"))


def _pick_param(params: dict[str, Any], options: dict[str, Any], key: str, default: Any = None) -> Any:
    if key in params:
        return params.get(key)
    if key in options:
        return options.get(key)
    return default


def _normalize_identifier(value: Any) -> str | None:
    if value in (None, "", {}):
        return None
    if isinstance(value, UUID):
        return str(value)
    return str(value).strip() or None


def _to_jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(_to_jsonable(key)): _to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_to_jsonable(item) for item in value]
    return str(value)


def _json_dumps(value: Any, *, indent: int | None = None) -> str:
    return json.dumps(_to_jsonable(value), ensure_ascii=False, indent=indent)


def _dedupe_text(items: list[str]) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for raw in items:
        text = str(raw or "").strip()
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        output.append(text)
    return output


def _build_fix_hints(
    *,
    issues: list[str],
    validation_error_code: Any,
    validation_error_message: Any,
) -> list[str]:
    hints: list[str] = []
    issue_set = {str(item).strip() for item in issues if str(item).strip()}
    error_message = str(validation_error_message or "").strip().lower()

    if "missing:tool_provider.url_template_or_url" in issue_set or "url_template" in error_message:
        hints.append("HTTP 도구라면 build_spec.url_template 또는 build_spec.url을 명시하세요.")
    if "missing:tool_provider.native_implementation" in issue_set:
        hints.append("native 도구라면 python_code 또는 module/function 조합을 제공하세요.")
    if "missing:tool_provider.command_name" in issue_set:
        hints.append("CLI 도구라면 build_spec.command_name을 지정하세요.")
    if "missing:tool_provider.url" in issue_set:
        hints.append("GraphQL 도구라면 build_spec.url을 명시하세요.")
    if str(validation_error_code or "").strip() == TS_TOOL_ALREADY_EXISTS or "already exists" in error_message:
        hints.append("동일 이름 도구가 이미 존재합니다. build_spec.tool_name을 변경하거나 update/reuse 모드를 사용하세요.")
    if "apply_validation_failed" in issue_set:
        hints.append("toolsmith_apply_tool dry_run(strict_required=true) 기준으로 build_spec를 재보정하세요.")
    if not hints:
        hints.append("validation.result.error_detail.field를 확인해 해당 필드를 채운 뒤 재시도하세요.")
    return _dedupe_text(hints)


def _extract_json_candidate(text: str) -> dict[str, Any]:
    payload = str(text or "").strip()
    if not payload:
        return {}
    if payload.startswith("```"):
        lines = payload.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        payload = "\n".join(lines).strip()
    try:
        loaded = json.loads(payload)
        if isinstance(loaded, dict):
            return loaded
    except Exception:
        pass

    start = payload.find("{")
    end = payload.rfind("}")
    if start >= 0 and end > start:
        sliced = payload[start : end + 1]
        try:
            loaded = json.loads(sliced)
            if isinstance(loaded, dict):
                return loaded
        except Exception:
            return {}
    return {}


async def _plan_with_llm(
    *,
    goal: str,
    provider_type_hint: str,
    research_guideline: dict[str, Any],
    mission_directive: str,
    guide_excerpt: str,
    invariants: list[str],
    processor_defaults: dict[str, Any],
    context_map: dict[str, Any],
    resolved_processor_id: Any,
    explicit_provider: Any,
    explicit_model: Any,
    explicit_api_key: Any,
    max_tokens: int,
) -> tuple[bool, dict[str, Any], dict[str, Any]]:
    telemetry: dict[str, Any] = {
        "attempted": True,
        "success": False,
        "backend": "llm",
        "provider": None,
        "model": None,
        "latency_ms": None,
        "error": None,
    }
    plan_data: dict[str, Any] = {}
    started_at = time.perf_counter()
    try:
        from types import SimpleNamespace

        from kait_os_main.core.common.uuid_utils import coerce_uuid
        from kait_os_main.crud.ai import get_processor_unit
        from kait_os_main.services.processor_runner.main import ProcessorRunnerService
        from kait_os_main.tools.tool_context import get_current_processor

        db = context_map.get("db") if isinstance(context_map, dict) else None
        user_id = coerce_uuid(context_map.get("user_id") if isinstance(context_map, dict) else None)
        session_id = coerce_uuid(context_map.get("session_id") if isinstance(context_map, dict) else None)
        ai_instance_id = coerce_uuid(context_map.get("ai_instance_id") if isinstance(context_map, dict) else None)
        if db is None:
            raise ValueError("planning requires db in tool context")
        if user_id is None:
            raise ValueError("planning requires user_id in tool context")
        if session_id is None:
            raise ValueError("planning requires session_id in tool context")
        if ai_instance_id is None:
            raise ValueError("planning requires ai_instance_id in tool context")

        requested_processor_id = coerce_uuid(resolved_processor_id)
        current_processor = get_current_processor()
        current_processor_id = coerce_uuid(getattr(current_processor, "processor_id", None)) if current_processor else None

        planner_processor = None
        if requested_processor_id is not None and current_processor is not None and current_processor_id == requested_processor_id:
            planner_processor = current_processor
        elif requested_processor_id is not None:
            planner_processor = await get_processor_unit(db, requested_processor_id)
            if planner_processor is None:
                raise ValueError(f"planner processor not found: {requested_processor_id}")
        elif current_processor is not None:
            planner_processor = current_processor
        else:
            raise ValueError("no planner processor is active; provide processor_id or run inside processor context")

        planner_config = getattr(planner_processor, "config", None)
        if not isinstance(planner_config, dict):
            planner_config = {}

        provider = str(explicit_provider or planner_config.get("provider") or processor_defaults.get("provider") or "").strip().lower()
        model = str(explicit_model or planner_config.get("model") or processor_defaults.get("model") or "").strip()
        if not provider:
            raise ValueError("planner processor missing provider")
        if not model:
            raise ValueError("planner processor missing model")
        telemetry["provider"] = provider
        telemetry["model"] = model

        planner_payload = {
            "goal": goal,
            "mission_directive": mission_directive,
            "provider_type_hint": provider_type_hint or None,
            "research_guideline": research_guideline,
            "utcp_invariants": invariants,
            "utcp_developer_guide_excerpt": guide_excerpt,
            "required_contract": {
                "recommended_action": "create|update|reuse",
                "build_spec_draft": {
                    "tool_name": "snake_case",
                    "provider_type": provider_type_hint or "http|native|llm|cli|graphql|mcp",
                    "description": "string",
                    "inputs_schema": {
                        "type": "object",
                        "properties": "dict",
                        "required": "array",
                    },
                    "outputs_schema": {
                        "type": "object",
                        "properties": {"result": {"type": "object"}},
                        "required": ["result"],
                    },
                },
            },
        }

        planner_instruction = (
            "You are a strict UTCP tool planner operating inside a processor runtime.\n"
            "Return JSON only with keys: recommended_action, build_spec_draft.\n"
            "No prose, no markdown, no extra keys.\n\n"
            + _json_dumps(planner_payload, indent=2)
        )

        config_overrides: dict[str, Any] = {
            "provider": provider,
            "model": model,
            "streaming_enabled": False,
            "max_tokens": max_tokens,
        }
        if explicit_api_key not in (None, ""):
            config_overrides["api_key"] = str(explicit_api_key)
        if processor_defaults.get("temperature") is not None:
            config_overrides["temperature"] = processor_defaults.get("temperature")

        runner = ProcessorRunnerService(db=db, user=SimpleNamespace(user_id=user_id), execution_log_service=None)
        output = await runner.run_processor_and_get_logs(
            processor=planner_processor,
            input_text=planner_instruction,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            pipeline_state={
                "execution_logs": [],
                "current_step": 1,
                "total_steps": 1,
                "current_input": planner_instruction,
                "previous_output": None,
                "original_user_input": planner_instruction,
                "allow_partial_filter_failures": True,
                "request_metadata": {"source": "toolsmith_goal_loop", "phase": "planner"},
            },
            node_config={"config_overrides": config_overrides},
        )
        if isinstance(output, str):
            content = output.strip()
        else:
            content = _json_dumps(output).strip()
        parsed = _extract_json_candidate(content)
        if not parsed:
            raise ValueError("LLM planner returned non-JSON output")

        recommended_action = str(parsed.get("recommended_action") or "create").strip().lower()
        if recommended_action not in {"create", "update", "reuse"}:
            recommended_action = "create"

        build_spec = _extract_build_spec(parsed)
        if not build_spec:
            build_spec = _safe_dict(parsed.get("build_spec_draft"))
        if not build_spec:
            raise ValueError("LLM planner response missing build_spec_draft")

        plan_data = {
            "recommended_action": recommended_action,
            "build_spec_draft": build_spec,
            "planner_source": "llm",
        }
        telemetry["success"] = True
        telemetry["latency_ms"] = max(0, int((time.perf_counter() - started_at) * 1000))
        return True, plan_data, telemetry
    except Exception as exc:
        telemetry["error"] = str(exc)
        telemetry["latency_ms"] = max(0, int((time.perf_counter() - started_at) * 1000))
        return False, plan_data, telemetry


def _normalize_goal(raw_goal: Any) -> str:
    if isinstance(raw_goal, dict):
        for key in ("goal", "text", "intent", "task", "description"):
            value = raw_goal.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""
    if isinstance(raw_goal, str):
        return raw_goal.strip()
    return str(raw_goal or "").strip()


def _resolve_processor_id(params: dict[str, Any], context_map: dict[str, Any]) -> tuple[Any, str]:
    explicit_processor_id = params.get("processor_id")
    if explicit_processor_id:
        return _normalize_identifier(explicit_processor_id), "param"

    context_processor_id = context_map.get("processor_id") if isinstance(context_map, dict) else None
    if context_processor_id:
        return _normalize_identifier(context_processor_id), "context"

    try:
        from kait_os_main.tools.tool_context import get_current_processor

        current_processor = get_current_processor()
    except Exception:
        current_processor = None

    if current_processor is not None:
        current_processor_id = getattr(current_processor, "processor_id", None)
        if current_processor_id:
            return _normalize_identifier(current_processor_id), "current_processor"

    return None, "none"


def _normalize_research_mode(raw_mode: Any) -> str:
    mode = str(raw_mode or "recommended").strip().lower()
    if mode not in _ALLOWED_RESEARCH_MODES:
        return "recommended"
    return mode


def _normalize_text_list(raw_value: Any) -> list[str]:
    if not isinstance(raw_value, list):
        return []
    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_value:
        text = str(item or "").strip()
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        normalized.append(text)
    return normalized


def _normalize_research_bundle(raw_bundle: Any) -> dict[str, Any]:
    bundle = _safe_dict(raw_bundle)
    normalized = {
        "web_search_queries": _normalize_text_list(bundle.get("web_search_queries")),
        "source_urls": _normalize_text_list(bundle.get("source_urls")),
        "api_spec_urls": _normalize_text_list(bundle.get("api_spec_urls")),
        "key_facts": _normalize_text_list(bundle.get("key_facts")),
        "constraints": _normalize_text_list(bundle.get("constraints")),
        "open_questions": _normalize_text_list(bundle.get("open_questions")),
    }
    summary = str(bundle.get("summary") or "").strip()
    if summary:
        normalized["summary"] = summary
    return normalized


def _bundle_evidence_count(bundle: dict[str, Any]) -> int:
    if not isinstance(bundle, dict):
        return 0
    count = 0
    for key in ("source_urls", "api_spec_urls", "key_facts"):
        count += len(_normalize_text_list(bundle.get(key)))
    return count


def _build_research_guideline(
    *,
    research_mode: str,
    research_bundle: dict[str, Any],
    mission_directive: str,
) -> dict[str, Any]:
    checklist: list[str] = []
    if research_mode != "off":
        checklist.extend(
            [
                "Collect official API docs or primary spec references before final JSON.",
                "Cross-check required params, auth scheme, and response schema from sources.",
                "Record assumptions as explicit constraints/open_questions.",
                "Minimize context payload by keeping only actionable evidence.",
            ]
        )
    return {
        "research_mode": research_mode,
        "mission_directive": mission_directive,
        "json_only_instruction": _JSON_ONLY_INSTRUCTION,
        "evidence_bundle": research_bundle,
        "checklist": checklist,
        "evidence_count": _bundle_evidence_count(research_bundle),
    }


def _normalize_tool_name(raw_name: Any, *, fallback_text: str) -> str:
    name = str(raw_name or "").strip().lower().replace("-", "_")
    name = re.sub(r"[^a-z0-9_]+", "_", name).strip("_")
    if _TOOL_NAME_PATTERN.fullmatch(name):
        return name

    fallback = _fallback_tool_name_from_intent({"text": fallback_text})
    fallback = str(fallback or "").strip().lower().replace("-", "_")
    fallback = re.sub(r"[^a-z0-9_]+", "_", fallback).strip("_")
    if _TOOL_NAME_PATTERN.fullmatch(fallback):
        return fallback

    digest = hashlib.sha1(fallback_text.encode("utf-8"), usedforsecurity=False).hexdigest()[:10]
    return f"generated_tool_{digest}"


def _to_display_name(tool_name: str) -> str:
    return " ".join(part.capitalize() for part in tool_name.split("_") if part) or "Generated Tool"


def _normalize_schema(raw_schema: Any, *, default_required: list[str] | None = None) -> dict[str, Any]:
    schema = _safe_dict(raw_schema)
    if str(schema.get("type") or "").strip().lower() != "object":
        schema = {"type": "object", "properties": {}}

    properties = _safe_dict(schema.get("properties"))
    schema["properties"] = properties

    required_raw = schema.get("required")
    if isinstance(required_raw, list):
        required = [str(item).strip() for item in required_raw if str(item).strip()]
    else:
        required = list(default_required or [])
    schema["required"] = sorted(set(required))
    return schema


def _extract_build_spec(plan_data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(plan_data, dict):
        return {}
    for key in ("build_spec_draft", "build_spec"):
        candidate = _safe_dict(plan_data.get(key))
        if candidate:
            return candidate

    recommended_apply_payload = _safe_dict(plan_data.get("recommended_apply_payload"))
    candidate = _safe_dict(recommended_apply_payload.get("build_spec"))
    if candidate:
        return candidate

    auto_apply = _safe_dict(plan_data.get("auto_apply"))
    candidate = _safe_dict(_safe_dict(auto_apply.get("payload")).get("build_spec"))
    if candidate:
        return candidate

    nested_plan_result = _safe_dict(plan_data.get("plan_result"))
    if nested_plan_result:
        return _extract_build_spec(nested_plan_result)
    return {}


def _extract_env_keys_from_provider(provider: dict[str, Any]) -> list[str]:
    env_keys: set[str] = set()
    pattern = re.compile(r"\$\{env\.([A-Z_][A-Z0-9_]*)\}")

    def _visit(value: Any) -> None:
        if isinstance(value, str):
            env_keys.update(pattern.findall(value))
            return
        if isinstance(value, list):
            for item in value:
                _visit(item)
            return
        if isinstance(value, dict):
            for item in value.values():
                _visit(item)

    _visit(provider)
    return sorted(env_keys)


def _provider_payload_from_build_spec(build_spec: dict[str, Any], provider_type: str) -> dict[str, Any]:
    provider = _safe_dict(build_spec.get("tool_provider"))
    if not provider:
        provider = {"provider_type": provider_type}
    else:
        provider = dict(provider)
        provider.setdefault("provider_type", provider_type)

    provider_type = str(provider.get("provider_type") or provider_type or "native").strip().lower()
    provider["provider_type"] = provider_type

    if provider_type in {"http", "https"}:
        if build_spec.get("method") and not provider.get("method"):
            provider["method"] = str(build_spec.get("method")).upper()
        if build_spec.get("url_template") and not provider.get("url_template"):
            provider["url_template"] = str(build_spec.get("url_template"))
        if build_spec.get("url") and not provider.get("url"):
            provider["url"] = str(build_spec.get("url"))
        for key in ("headers", "query", "query_params", "body_template", "body_preprocessor", "timeout"):
            if key in build_spec and key not in provider:
                provider[key] = build_spec.get(key)
        provider.setdefault("method", "GET")
    elif provider_type == "llm":
        for key in ("model", "system_prompt", "temperature", "max_tokens", "prompt_template"):
            if key in build_spec and key not in provider:
                provider[key] = build_spec.get(key)
    elif provider_type == "cli":
        for key in ("command_name", "param_style", "command_template", "flag_mapping", "output_format"):
            if key in build_spec and key not in provider:
                provider[key] = build_spec.get(key)
    elif provider_type == "graphql":
        for key in ("url", "query", "variables"):
            if key in build_spec and key not in provider:
                provider[key] = build_spec.get(key)
    elif provider_type == "mcp":
        for key in ("server_name", "tool_name", "config"):
            if key in build_spec and key not in provider:
                provider[key] = build_spec.get(key)
    elif provider_type == "native":
        for key in ("handler", "module", "function"):
            if key in build_spec and key not in provider:
                provider[key] = build_spec.get(key)
        python_code = str(build_spec.get("python_code") or "").strip()
        if python_code and "implementation" not in provider:
            provider["implementation"] = {"type": "python", "code": python_code}

    return provider


def _build_manifest(
    *,
    build_spec: dict[str, Any],
    goal: str,
    target_category: str,
    directory_hint: str,
    provider_defaults: dict[str, Any],
) -> dict[str, Any]:
    provider_type = normalize_provider_type(str(build_spec.get("provider_type") or "").strip()) or "native"
    tool_name = _normalize_tool_name(build_spec.get("tool_name"), fallback_text=goal)
    description = str(build_spec.get("description") or "").strip() or f"{tool_name.replace('_', ' ')} tool"

    provider = _provider_payload_from_build_spec(build_spec, provider_type)
    if provider_type == "llm":
        if provider_defaults.get("model") and not provider.get("model"):
            provider["model"] = provider_defaults.get("model")
        if provider_defaults.get("provider") and not provider.get("provider"):
            provider["provider"] = provider_defaults.get("provider")
        if provider_defaults.get("temperature") is not None and provider.get("temperature") is None:
            provider["temperature"] = provider_defaults.get("temperature")

    inputs_schema = _normalize_schema(
        build_spec.get("inputs_schema") or build_spec.get("inputs"),
        default_required=[],
    )
    outputs_schema = _normalize_schema(
        build_spec.get("outputs_schema") or build_spec.get("outputs"),
        default_required=["result"],
    )
    if "result" not in outputs_schema.get("properties", {}):
        outputs_schema["properties"]["result"] = {"type": "object"}

    env_keys = _normalize_env_keys(build_spec.get("env_keys"))
    if not env_keys:
        env_keys = _extract_env_keys_from_provider(provider)

    metadata: dict[str, Any] = {
        "generated_by": "toolsmith_goal_loop",
        "json_only_instruction": _JSON_ONLY_INSTRUCTION,
        "plugin_first": True,
    }
    if directory_hint:
        metadata["directory_hint"] = directory_hint
    if provider_defaults.get("processor_id"):
        metadata["processor_id"] = provider_defaults.get("processor_id")

    manifest: dict[str, Any] = {
        "name": tool_name,
        "display_name": str(build_spec.get("display_name") or "").strip() or _to_display_name(tool_name),
        "description": description,
        "category": target_category,
        "version": str(build_spec.get("version") or "1.0.0"),
        "tool_provider": provider,
        "inputs": inputs_schema,
        "outputs": outputs_schema,
        "metadata": metadata,
    }
    if env_keys:
        manifest["env_keys"] = env_keys
    return manifest


def _validate_manifest(manifest: dict[str, Any]) -> tuple[list[str], list[str]]:
    issues: list[str] = []
    warnings: list[str] = []

    required_root = ("name", "description", "category", "tool_provider", "inputs", "outputs")
    for key in required_root:
        if key not in manifest:
            issues.append(f"missing:{key}")

    name = str(manifest.get("name") or "").strip()
    if not _TOOL_NAME_PATTERN.fullmatch(name):
        issues.append("invalid:name")

    category = str(manifest.get("category") or "").strip()
    if "/" not in category:
        warnings.append("category_should_be_hierarchical")

    provider = _safe_dict(manifest.get("tool_provider"))
    provider_type = str(provider.get("provider_type") or "").strip().lower()
    if provider_type in {"http", "https"}:
        if not str(provider.get("url_template") or provider.get("url") or "").strip():
            issues.append("missing:tool_provider.url_template_or_url")
    elif provider_type == "graphql":
        if not str(provider.get("url") or "").strip():
            issues.append("missing:tool_provider.url")
    elif provider_type == "cli":
        if not str(provider.get("command_name") or "").strip():
            issues.append("missing:tool_provider.command_name")
    elif provider_type == "native":
        has_native_impl = bool(
            str(provider.get("handler") or "").strip()
            or (
                str(provider.get("module") or "").strip()
                and str(provider.get("function") or "").strip()
            )
            or (
                isinstance(provider.get("implementation"), dict)
                and str(provider["implementation"].get("code") or "").strip()
            )
        )
        if not has_native_impl:
            issues.append("missing:tool_provider.native_implementation")

    inputs = _safe_dict(manifest.get("inputs"))
    required_inputs = _safe_list(inputs.get("required"))
    if len(required_inputs) > 3:
        warnings.append("input_budget_exceeded:required_fields>3")

    outputs = _safe_dict(manifest.get("outputs"))
    output_props = _safe_dict(outputs.get("properties"))
    if not output_props:
        issues.append("missing:outputs.properties")

    return issues, warnings


def _apply_basic_fixes(
    *,
    build_spec: dict[str, Any],
    provider_type: str,
    provider_defaults: dict[str, Any],
) -> dict[str, Any]:
    next_spec = dict(build_spec)
    next_spec.setdefault("provider_type", provider_type)
    next_spec.setdefault("inputs_schema", {"type": "object", "properties": {}, "required": []})
    next_spec.setdefault(
        "outputs_schema",
        {"type": "object", "properties": {"result": {"type": "object"}}, "required": ["result"]},
    )
    if provider_type == "llm":
        if not str(next_spec.get("model") or "").strip() and str(provider_defaults.get("model") or "").strip():
            next_spec["model"] = str(provider_defaults.get("model"))
        if next_spec.get("temperature") is None and provider_defaults.get("temperature") is not None:
            next_spec["temperature"] = provider_defaults.get("temperature")
    return next_spec


def _measure_payload_bytes(payload: dict[str, Any]) -> int:
    try:
        return len(_json_dumps(payload).encode("utf-8"))
    except Exception:
        return 0


def _apply_payload_budget(payload: dict[str, Any], response_options: dict[str, Any]) -> dict[str, Any]:
    try:
        max_payload_bytes = int(response_options.get("max_payload_bytes", 0) or 0)
    except (TypeError, ValueError):
        max_payload_bytes = 0
    if max_payload_bytes <= 0:
        return payload

    raw_size = _measure_payload_bytes(payload)
    if raw_size <= max_payload_bytes:
        return payload

    compact_payload = dict(payload)
    compact_payload.pop("iteration_trace", None)
    compact_payload.pop("guide_context", None)
    compact_payload.pop("processor_defaults", None)
    raw_size = _measure_payload_bytes(compact_payload)

    if raw_size > max_payload_bytes:
        compact_payload.pop("utcp_tool_json_text", None)
        compact_payload.pop("tool_args_json_text", None)
        raw_size = _measure_payload_bytes(compact_payload)

    warning = f"payload truncated to satisfy max_payload_bytes={max_payload_bytes}"
    budgeted = attach_contract_meta(
        compact_payload,
        truncated=True,
        limits={
            "max_payload_bytes": max_payload_bytes,
            "actual_payload_bytes": raw_size,
        },
        warnings=[warning],
    )
    contract_meta = budgeted.get(FS_CONTRACT_META_KEY)
    limits = contract_meta.get("limits") if isinstance(contract_meta, dict) else None
    if isinstance(limits, dict):
        for _ in range(2):
            limits["actual_payload_bytes"] = _measure_payload_bytes(budgeted)
    return budgeted


async def _load_processor_defaults(context: dict[str, Any], processor_id: Any) -> dict[str, Any]:
    if not processor_id:
        return {}
    db = context.get("db") if isinstance(context, dict) else None
    if db is None:
        return {"processor_id": str(processor_id), "source": "context_missing_db"}

    try:
        from sqlalchemy import select

        from kait_os_main.db_models.cognitive_architecture import ProcessorUnit
    except Exception as exc:  # pragma: no cover
        return {"processor_id": str(processor_id), "source": f"import_error:{exc}"}

    try:
        stmt = select(ProcessorUnit).where(ProcessorUnit.processor_id == processor_id)
        result = await db.execute(stmt)
        processor = result.scalar_one_or_none()
        if processor is None:
            return {"processor_id": str(processor_id), "source": "not_found"}

        config = processor.config if isinstance(processor.config, dict) else {}
        defaults = {
            "processor_id": str(processor.processor_id),
            "processor_type": str(processor.processor_type or ""),
            "provider": str(config.get("provider") or "").strip() or None,
            "model": str(config.get("model") or "").strip() or None,
            "temperature": config.get("temperature"),
        }
        token_settings = config.get("token_settings")
        if isinstance(token_settings, dict):
            defaults["token_settings"] = dict(token_settings)
        return {key: value for key, value in defaults.items() if value is not None}
    except Exception as exc:
        return {"processor_id": str(processor_id), "source": f"db_error:{exc}"}


def _load_runtime_processor_defaults() -> dict[str, Any]:
    try:
        from kait_os_main.tools.tool_context import get_current_processor

        processor = get_current_processor()
    except Exception:
        processor = None

    if processor is None:
        return {}

    config = getattr(processor, "config", None)
    if not isinstance(config, dict):
        config = {}

    processor_id = getattr(processor, "processor_id", None)
    defaults = {
        "processor_id": _normalize_identifier(processor_id),
        "provider": str(config.get("provider") or "").strip() or None,
        "model": str(config.get("model") or "").strip() or None,
        "temperature": config.get("temperature"),
        "source": "runtime_processor",
    }
    return {key: value for key, value in defaults.items() if value is not None}


def _load_guide_context() -> dict[str, Any]:
    guide_path = Path(__file__).resolve().parents[4] / "utcp" / "UTCP_DEVELOPER_GUIDE.md"
    context: dict[str, Any] = {
        "path": "kait_os_main/utcp/UTCP_DEVELOPER_GUIDE.md",
        "available": False,
    }

    try:
        text = guide_path.read_text(encoding="utf-8")
    except Exception:
        return context

    headings = [line.strip() for line in text.splitlines() if line.startswith("## ")]
    context.update(
        {
            "available": True,
            "sha1": hashlib.sha1(text.encode("utf-8"), usedforsecurity=False).hexdigest(),
            "section_count": len(headings),
            "key_sections": headings[:8],
        }
    )
    return context


def _extract_guide_excerpt(text: str, *, max_chars: int) -> str:
    source = str(text or "")
    if not source.strip():
        return ""

    headings = (
        "## 2. Non-Negotiables",
        "## 3. Minimal Contract Template",
        "## 4. Contract Budget",
        "## 5. UI JSON Quickstart",
        "## 6. Toolsmith Quickstart",
    )
    chunks: list[str] = []
    for heading in headings:
        start = source.find(heading)
        if start < 0:
            continue
        tail = source[start:]
        next_heading = tail.find("\n## ", len(heading))
        if next_heading > 0:
            chunk = tail[:next_heading].strip()
        else:
            chunk = tail.strip()
        if chunk:
            chunks.append(chunk)

    if not chunks:
        excerpt = source.strip()
    else:
        excerpt = "\n\n".join(chunks).strip()

    max_len = max(256, int(max_chars or _DEFAULT_GUIDE_EXCERPT_MAX_CHARS))
    if len(excerpt) <= max_len:
        return excerpt
    return truncate_tool_result_text_for_model_context(excerpt, max_chars=max_len)


def _load_guide_prompt_excerpt(*, max_chars: int = _DEFAULT_GUIDE_EXCERPT_MAX_CHARS) -> str:
    guide_path = Path(__file__).resolve().parents[4] / "utcp" / "UTCP_DEVELOPER_GUIDE.md"
    try:
        text = guide_path.read_text(encoding="utf-8")
    except Exception:
        return ""
    return _extract_guide_excerpt(text, max_chars=max_chars)


@toolsmith_public_handler(default_error_code=TS_INTERNAL_ERROR)
async def toolsmith_goal_loop(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    from .workflow import toolsmith_apply_tool

    context_map = get_context_with_fallback(context)
    options = _extract_options(params)
    response_options_source = dict(params)
    if "response_options" not in response_options_source and "response_options" in options:
        response_options_source["response_options"] = options.get("response_options")

    response_options = _parse_response_options(
        response_options_source,
        defaults={
            "verbosity": "compact",
            "omit_null_fields": True,
            "max_payload_bytes": _DEFAULT_RESPONSE_MAX_PAYLOAD_BYTES,
        },
    )
    raw_response_options = _safe_dict(response_options_source.get("response_options"))
    include_text_fields = _safe_bool(
        _pick_param(
            params,
            options,
            "include_text_fields",
            raw_response_options.get("include_text_fields", _DEFAULT_INCLUDE_TEXT_FIELDS),
        ),
        default=_DEFAULT_INCLUDE_TEXT_FIELDS,
    )

    goal = _normalize_goal(params.get("goal") or params.get("intent"))
    if not goal:
        return {
            "error": "goal is required",
            "error_code": TS_VALIDATION_FAILED,
            "error_detail": {
                "field": "goal",
                "expected": "non-empty string",
                "received": params.get("goal"),
                "hint": "goal 또는 intent에 도구 제작 목표를 명시하세요.",
            },
        }

    max_goal_chars = _parse_positive_int(
        _pick_param(params, options, "max_goal_chars"),
        default=_DEFAULT_MAX_GOAL_CHARS,
        minimum=1,
        maximum=_MAX_GOAL_CHARS,
        field="max_goal_chars",
    )
    goal, goal_truncated = _truncate_text(goal, max_chars=max_goal_chars)

    max_iterations = _parse_positive_int(
        _pick_param(params, options, "max_iterations"),
        default=_DEFAULT_MAX_ITERATIONS,
        minimum=1,
        maximum=_MAX_MAX_ITERATIONS,
        field="max_iterations",
    )
    candidate_limit = _parse_positive_int(
        _pick_param(params, options, "candidate_limit"),
        default=_DEFAULT_CANDIDATE_LIMIT,
        minimum=1,
        maximum=_MAX_CANDIDATE_LIMIT,
        field="candidate_limit",
    )

    requested_action = str(_pick_param(params, options, "action", "auto_apply") or "auto_apply").strip().lower() or "auto_apply"
    if requested_action not in _ALLOWED_GOAL_ACTIONS:
        return {
            "error": "action must be one of draft|auto_apply",
            "error_code": TS_VALIDATION_FAILED,
            "allowed_actions": sorted(_ALLOWED_GOAL_ACTIONS),
        }

    research_mode = _normalize_research_mode(_pick_param(params, options, "research_mode", params.get("research_mode")))
    mission_directive = str(_pick_param(params, options, "mission_directive", params.get("mission_directive")) or "").strip() or _DEFAULT_MISSION_DIRECTIVE
    research_bundle = _normalize_research_bundle(_pick_param(params, options, "research_bundle", params.get("research_bundle")))
    enforce_research_gate = _safe_bool(_pick_param(params, options, "enforce_research_gate", False), default=False)
    planning_backend = "llm"
    explicit_llm_provider = _pick_param(params, options, "llm_provider", None)
    explicit_llm_model = _pick_param(params, options, "llm_model", None)
    explicit_llm_api_key = _pick_param(params, options, "llm_api_key", None)
    llm_plan_max_tokens = _parse_positive_int(
        _pick_param(params, options, "llm_plan_max_tokens", 1600),
        default=1600,
        minimum=256,
        maximum=8192,
        field="llm_plan_max_tokens",
    )
    guide_excerpt_max_chars = _parse_positive_int(
        _pick_param(params, options, "guide_excerpt_max_chars", _DEFAULT_GUIDE_EXCERPT_MAX_CHARS),
        default=_DEFAULT_GUIDE_EXCERPT_MAX_CHARS,
        minimum=256,
        maximum=20000,
        field="guide_excerpt_max_chars",
    )

    preferred_provider_type = normalize_provider_type(str(_pick_param(params, options, "provider_type", "") or "").strip()) or ""
    target_category = str(_pick_param(params, options, "target_category", _DEFAULT_TARGET_CATEGORY) or _DEFAULT_TARGET_CATEGORY).strip() or _DEFAULT_TARGET_CATEGORY
    directory_hint = str(_pick_param(params, options, "directory_hint", "") or "").strip()
    json_only_output = _safe_bool(_pick_param(params, options, "json_only_output", True), default=True)
    include_trace = str(response_options.get("verbosity") or "compact").strip().lower() == "verbose"
    validate_before_finish = _safe_bool(_pick_param(params, options, "validate_before_finish", True), default=True)
    strict_json_contract = _safe_bool(_pick_param(params, options, "strict_json_contract", True), default=True)
    final_output_mode = str(_pick_param(params, options, "final_output_mode", "tool_args_json") or "tool_args_json").strip().lower() or "tool_args_json"
    if final_output_mode not in _ALLOWED_FINAL_OUTPUT_MODES:
        return {
            "error": "final_output_mode must be one of tool_args_json|utcp_manifest",
            "error_code": TS_VALIDATION_FAILED,
            "allowed_final_output_modes": sorted(_ALLOWED_FINAL_OUTPUT_MODES),
        }

    processor_lookup_params = dict(options)
    processor_lookup_params.update(params)
    processor_id, processor_resolution = _resolve_processor_id(processor_lookup_params, context_map)
    use_processor_defaults = _safe_bool(_pick_param(params, options, "use_processor_defaults", True), default=True)
    processor_defaults: dict[str, Any] = {}
    if use_processor_defaults and processor_id:
        processor_defaults = await _load_processor_defaults(context_map, processor_id)
    runtime_defaults = _load_runtime_processor_defaults() if use_processor_defaults else {}
    if runtime_defaults:
        for key, value in runtime_defaults.items():
            if key not in processor_defaults or processor_defaults.get(key) in (None, "", {}):
                processor_defaults[key] = value

    provider_defaults = {
        "processor_id": processor_defaults.get("processor_id"),
        "provider": processor_defaults.get("provider"),
        "model": processor_defaults.get("model"),
        "temperature": processor_defaults.get("temperature"),
    }
    effective_provider_type = preferred_provider_type or normalize_provider_type(
        str(processor_defaults.get("provider_type") or processor_defaults.get("provider") or "").strip()
    )
    if not effective_provider_type:
        effective_provider_type = "http" if "api" in goal.lower() else "native"

    research_guideline = _build_research_guideline(
        research_mode=research_mode,
        research_bundle=research_bundle,
        mission_directive=mission_directive,
    )

    guide_context = _load_guide_context()
    guide_excerpt = _load_guide_prompt_excerpt(max_chars=guide_excerpt_max_chars)
    if not bool(guide_context.get("available")) or not guide_excerpt:
        return {
            "error": "UTCP developer guide context is required for goal loop planning",
            "error_code": TS_VALIDATION_FAILED,
            "error_detail": {
                "field": "UTCP_DEVELOPER_GUIDE.md",
                "expected": "readable guide content excerpt",
                "received": {
                    "guide_available": bool(guide_context.get("available")),
                    "excerpt_length": len(guide_excerpt),
                },
                "hint": "kait_os_main/utcp/UTCP_DEVELOPER_GUIDE.md 파일 접근 가능 여부를 확인하세요.",
            },
            "action": "goal_loop",
        }
    guide_context["prompt_excerpt_chars"] = len(guide_excerpt)
    planning_trace: dict[str, Any] = {
        "backend": planning_backend,
        "planner_source": "llm",
        "llm_attempted": False,
        "llm_success": False,
        "llm_error": None,
        "provider": None,
        "model": None,
        "latency_ms": None,
        "candidate_limit": candidate_limit,
        "attempts": [],
    }
    iteration_trace: list[dict[str, Any]] = []
    recommended_action = "create"
    required_env_keys: list[str] = []
    warnings: list[str] = []
    build_spec: dict[str, Any] = {}
    manifest: dict[str, Any] = {}
    final_issues: list[str] = []
    converged = False
    feedback_clauses: list[str] = []
    validation_result: dict[str, Any] = {
        "requested": validate_before_finish,
        "success": None,
        "error_code": None,
        "error_message": None,
        "result": None,
    }

    external_provider_goal = effective_provider_type in _EXTERNAL_PROVIDER_TYPES
    if external_provider_goal and research_mode != "off" and research_guideline["evidence_count"] == 0:
        warnings.append(
            "external API goal detected but research_bundle evidence is empty. "
            "Provide api_spec_urls/source_urls/key_facts for higher-quality JSON."
        )
        if enforce_research_gate and research_mode == "required":
            return {
                "error": "research evidence is required for external API goals",
                "error_code": TS_VALIDATION_FAILED,
                "error_detail": {
                    "field": "research_bundle",
                    "expected": "api_spec_urls/source_urls/key_facts with at least one entry",
                    "received": research_bundle,
                    "hint": "공식 API 문서 URL, 스펙 링크, 핵심 필수 필드를 먼저 채운 뒤 재시도하세요.",
                },
                "data": {
                    "goal": goal,
                    "research_guideline": research_guideline,
                    "action": "goal_loop",
                },
            }

    provider_for_llm = str(explicit_llm_provider or processor_defaults.get("provider") or "").strip()
    model_for_llm = str(explicit_llm_model or processor_defaults.get("model") or "").strip()
    if not provider_for_llm or not model_for_llm:
        return {
            "error": "llm planning requires provider/model from processor defaults or explicit llm_provider/llm_model",
            "error_code": TS_VALIDATION_FAILED,
            "error_detail": {
                "field": "llm_provider|llm_model",
                "expected": "resolved provider/model",
                "received": {
                    "processor_resolution": processor_resolution,
                    "processor_defaults": {
                        "provider": processor_defaults.get("provider"),
                        "model": processor_defaults.get("model"),
                    },
                    "llm_provider": explicit_llm_provider,
                    "llm_model": explicit_llm_model,
                },
                "hint": "processor_id를 지정하거나 현재 프로세서에 provider/model을 설정하세요.",
            },
        }

    planning_trace["provider"] = provider_for_llm
    planning_trace["model"] = model_for_llm

    for iteration in range(1, max_iterations + 1):
        trace_row: dict[str, Any] = {"iteration": iteration}

        llm_goal = goal
        if feedback_clauses:
            feedback_text = "\n".join(f"- {item}" for item in feedback_clauses[:6])
            llm_goal = (
                f"{goal}\n\nPrevious blockers to fix strictly:\n{feedback_text}\n"
                "Revise build_spec_draft to resolve blockers exactly."
            )

        llm_mission = (
            f"{mission_directive}\n"
            f"Iteration {iteration}/{max_iterations}. "
            "Do not output placeholders for required provider fields."
        )
        llm_ok, llm_plan_data, llm_telemetry = await _plan_with_llm(
            goal=llm_goal,
            provider_type_hint=effective_provider_type,
            research_guideline=research_guideline,
            mission_directive=llm_mission,
            guide_excerpt=guide_excerpt,
            invariants=list(_GOAL_LOOP_INVARIANTS),
            processor_defaults=processor_defaults,
            context_map=context_map,
            resolved_processor_id=processor_id,
            explicit_provider=provider_for_llm,
            explicit_model=model_for_llm,
            explicit_api_key=explicit_llm_api_key,
            max_tokens=llm_plan_max_tokens,
        )

        planning_trace["llm_attempted"] = True
        planning_trace["llm_success"] = planning_trace["llm_success"] or bool(llm_telemetry.get("success"))
        planning_trace["llm_error"] = llm_telemetry.get("error")
        planning_trace["provider"] = llm_telemetry.get("provider") or planning_trace.get("provider")
        planning_trace["model"] = llm_telemetry.get("model") or planning_trace.get("model")
        planning_trace["latency_ms"] = llm_telemetry.get("latency_ms")

        attempt_entry = {
            "iteration": iteration,
            "success": bool(llm_telemetry.get("success")),
            "error": llm_telemetry.get("error"),
            "latency_ms": llm_telemetry.get("latency_ms"),
            "provider": llm_telemetry.get("provider"),
            "model": llm_telemetry.get("model"),
        }
        planning_trace["attempts"].append(attempt_entry)

        trace_row["llm_success"] = bool(llm_telemetry.get("success"))
        trace_row["llm_error"] = llm_telemetry.get("error")
        trace_row["llm_latency_ms"] = llm_telemetry.get("latency_ms")

        if not llm_ok:
            final_issues = ["llm_planning_failed"]
            feedback_clauses = [str(llm_telemetry.get("error") or "llm_planning_failed")]
            trace_row["issue_count"] = len(final_issues)
            trace_row["blocking_issues"] = list(final_issues)
            iteration_trace.append(trace_row)
            continue

        plan_data = llm_plan_data if isinstance(llm_plan_data, dict) else {}
        recommended_action = str(plan_data.get("recommended_action") or "create")
        required_env_keys = [
            str(item).strip()
            for item in _safe_list(plan_data.get("required_env_keys"))
            if str(item).strip()
        ]

        extracted = _extract_build_spec(plan_data)
        if not extracted:
            final_issues = ["missing:build_spec_draft"]
            feedback_clauses = list(final_issues)
            trace_row["issue_count"] = len(final_issues)
            trace_row["blocking_issues"] = list(final_issues)
            iteration_trace.append(trace_row)
            continue

        build_spec = dict(extracted)
        build_spec["provider_type"] = normalize_provider_type(
            str(build_spec.get("provider_type") or effective_provider_type or "native")
        ) or "native"
        normalized_tool_name = _normalize_tool_name(build_spec.get("tool_name"), fallback_text=goal)
        build_spec["tool_name"] = normalized_tool_name
        if not str(build_spec.get("description") or "").strip():
            build_spec["description"] = f"{normalized_tool_name.replace('_', ' ')} tool"
        build_spec = _apply_basic_fixes(
            build_spec=build_spec,
            provider_type=str(build_spec.get("provider_type")),
            provider_defaults=provider_defaults,
        )

        manifest = _build_manifest(
            build_spec=build_spec,
            goal=goal,
            target_category=target_category,
            directory_hint=directory_hint,
            provider_defaults=provider_defaults,
        )
        manifest_issues, manifest_warnings = _validate_manifest(manifest)
        warnings.extend(manifest_warnings)
        final_issues = list(manifest_issues)
        trace_row["issue_count"] = len(final_issues)
        if final_issues:
            feedback_clauses = list(final_issues)
            trace_row["blocking_issues"] = list(final_issues)
            iteration_trace.append(trace_row)
            continue

        if validate_before_finish:
            resolved_apply_mode = recommended_action if recommended_action in {"create", "update", "reuse"} else "create"
            validation_payload: dict[str, Any] = {
                "mode": resolved_apply_mode,
                "build_spec": build_spec,
                "dry_run": True,
                "strict_required": True,
                "skip_env_check": True,
                "response_options": {
                    "verbosity": "compact",
                    "omit_null_fields": True,
                    "max_payload_bytes": _DEFAULT_RESPONSE_MAX_PAYLOAD_BYTES,
                },
            }
            validation_env = await toolsmith_apply_tool(validation_payload, context_map)
            validation_ok, validation_data, validation_error_code, validation_error_message = unwrap_toolsmith_data(
                validation_env
            )
            validation_result.update(
                {
                    "success": validation_ok,
                    "error_code": validation_error_code,
                    "error_message": validation_error_message,
                    "result": validation_data,
                }
            )
            trace_row["validation_success"] = bool(validation_ok)
            if not validation_ok:
                final_issues = ["apply_validation_failed"]
                warnings.append(
                    "tool_args_json dry-run validation failed; the loop will not complete until strict validation passes."
                )
                validation_error_detail = _safe_dict(_safe_dict(validation_data).get("error_detail"))
                feedback_clauses = list(final_issues)
                validation_field = str(validation_error_detail.get("field") or "").strip()
                if validation_field:
                    feedback_clauses.append(f"validation_field:{validation_field}")
                validation_message = str(validation_error_message or "").strip()
                if validation_message:
                    feedback_clauses.append(validation_message)
                trace_row["issue_count"] = len(final_issues)
                trace_row["blocking_issues"] = list(final_issues)
                iteration_trace.append(trace_row)
                continue

        converged = True
        trace_row["blocking_issues"] = []
        iteration_trace.append(trace_row)
        break

    if goal_truncated:
        warnings.append(f"goal exceeded {max_goal_chars} chars; partial goal was used")

    env_keys = _normalize_env_keys(build_spec.get("env_keys"))
    if not env_keys:
        env_keys = _extract_env_keys_from_provider(_safe_dict(manifest.get("tool_provider")))
    if required_env_keys:
        merged_env_keys = list(dict.fromkeys([*env_keys, *required_env_keys]))
        env_keys = _normalize_env_keys(merged_env_keys)
    if env_keys:
        manifest["env_keys"] = env_keys

    resolved_apply_mode = recommended_action if recommended_action in {"create", "update", "reuse"} else "create"
    dry_run_raw = _pick_param(params, options, "dry_run", None)
    if dry_run_raw is None:
        dry_run_default = False if requested_action == "auto_apply" else True
        resolved_dry_run = dry_run_default
    else:
        resolved_dry_run = _safe_bool(dry_run_raw, default=True)
    tool_args_json: dict[str, Any] = {
        "mode": resolved_apply_mode,
        "build_spec": build_spec,
        "dry_run": resolved_dry_run,
        "strict_required": _safe_bool(_pick_param(params, options, "strict_required", True), default=True),
        "bind_to_processor": _safe_bool(_pick_param(params, options, "bind_to_processor", False), default=False),
        "processor_id": processor_id,
        "smoke_test": _safe_bool(_pick_param(params, options, "smoke_test", False), default=False),
    }
    if tool_args_json.get("processor_id") in (None, "", {}):
        tool_args_json.pop("processor_id", None)
    tool_args_json_contract_text = _json_dumps(tool_args_json)
    tool_args_json_text = _json_dumps(tool_args_json, indent=2) if include_text_fields else None

    if strict_json_contract and final_output_mode == "tool_args_json":
        if not isinstance(tool_args_json, dict) or not tool_args_json_contract_text.strip().startswith("{"):
            converged = False
            if "invalid_tool_args_json_contract" not in final_issues:
                final_issues.append("invalid_tool_args_json_contract")
            warnings.append("strict_json_contract enabled but tool_args_json serialization failed.")

    failure_detail: dict[str, Any] | None = None
    if not converged:
        validation_error_detail = _safe_dict(_safe_dict(validation_result.get("result")).get("error_detail"))
        failure_detail = {
            "reason": "not_converged",
            "max_iterations": max_iterations,
            "iterations_used": len(iteration_trace),
            "blocking_issues": list(final_issues),
            "validation_error_code": validation_result.get("error_code"),
            "validation_error_message": validation_result.get("error_message"),
            "validation_error_detail": validation_error_detail or None,
            "planning_trace": planning_trace,
            "fix_hints": _build_fix_hints(
                issues=final_issues,
                validation_error_code=validation_result.get("error_code"),
                validation_error_message=validation_result.get("error_message"),
            ),
        }

    payload: dict[str, Any] = {
        "goal": goal,
        "converged": converged,
        "max_iterations": max_iterations,
        "iterations_used": len(iteration_trace),
        "recommended_action": recommended_action,
        "build_spec": build_spec,
        "utcp_tool_json": manifest if manifest else None,
        "utcp_tool_json_text": _json_dumps(manifest, indent=2) if include_text_fields and manifest else None,
        "tool_args_json": tool_args_json,
        "tool_args_json_text": tool_args_json_text,
        "validation": validation_result,
        "required_env_keys": env_keys,
        "research_guideline": research_guideline,
        "guide_context": guide_context,
        "agent_contract": {
            "json_only_instruction": _JSON_ONLY_INSTRUCTION,
            "invariants": list(_GOAL_LOOP_INVARIANTS),
            "mission_directive": mission_directive,
            "research_guideline": research_guideline,
            "final_output_mode": final_output_mode,
            "strict_json_contract": strict_json_contract,
        },
        "processor_defaults": processor_defaults or None,
        "processor_resolution": processor_resolution,
        "planning_trace": planning_trace,
        "warnings": sorted(set(warnings)),
        "blocking_issues": final_issues if not converged else [],
        "failure_detail": failure_detail,
        "iteration_trace": iteration_trace if include_trace else None,
        "next_steps": [
            "Emit the generated UTCP JSON as-is when no blocking_issues remain.",
            "If env_keys are present, register corresponding user env secrets before activation.",
            "Run toolsmith_apply_tool with dry_run=true first when action=auto_apply.",
        ],
    }

    if requested_action == "auto_apply" and converged:
        apply_payload = dict(tool_args_json)
        apply_payload["response_options"] = {
            "verbosity": "compact",
            "omit_null_fields": True,
            "max_payload_bytes": _DEFAULT_RESPONSE_MAX_PAYLOAD_BYTES,
        }
        auto_apply_env = await toolsmith_apply_tool(apply_payload, context_map)
        auto_apply_ok, auto_apply_data, auto_apply_error_code, auto_apply_error_message = unwrap_toolsmith_data(auto_apply_env)
        payload["auto_apply"] = {
            "requested": True,
            "success": auto_apply_ok,
            "error_code": auto_apply_error_code,
            "error_message": auto_apply_error_message,
            "result": auto_apply_data,
            "payload": apply_payload if _safe_bool(_pick_param(params, options, "include_apply_payload", False), default=False) else None,
        }
    elif requested_action == "auto_apply":
        payload["auto_apply"] = {
            "requested": True,
            "success": False,
            "error_code": TS_VALIDATION_FAILED,
            "error_message": "auto_apply requested but manifest did not converge",
        }

    auto_apply_summary = payload.get("auto_apply")
    if json_only_output:
        if final_output_mode == "tool_args_json":
            payload = {
                "converged": converged,
                "tool_args_json": payload.get("tool_args_json"),
                "validation": payload.get("validation"),
                "blocking_issues": payload.get("blocking_issues"),
                "failure_detail": payload.get("failure_detail"),
                "planning_trace": payload.get("planning_trace"),
                "research_guideline": payload.get("agent_contract", {}).get("research_guideline"),
                "processor_resolution": payload.get("processor_resolution"),
                "action": "goal_loop",
            }
            if include_text_fields:
                payload["tool_args_json_text"] = _json_dumps(payload.get("tool_args_json"), indent=2)
        else:
            payload = {
                "goal": goal,
                "converged": converged,
                "utcp_tool_json": payload.get("utcp_tool_json"),
                "required_env_keys": payload.get("required_env_keys"),
                "blocking_issues": payload.get("blocking_issues"),
                "failure_detail": payload.get("failure_detail"),
                "planning_trace": payload.get("planning_trace"),
                "research_guideline": payload.get("agent_contract", {}).get("research_guideline"),
                "processor_resolution": payload.get("processor_resolution"),
                "action": "goal_loop",
            }
            if include_text_fields and payload.get("utcp_tool_json"):
                payload["utcp_tool_json_text"] = _json_dumps(payload.get("utcp_tool_json"), indent=2)
        if requested_action == "auto_apply":
            payload["auto_apply"] = auto_apply_summary
    elif not include_text_fields:
        payload.pop("utcp_tool_json_text", None)
        payload.pop("tool_args_json_text", None)

    if bool(response_options.get("omit_null_fields")):
        pruned = _prune_nulls(payload)
        if isinstance(pruned, dict):
            payload = pruned

    payload = _apply_payload_budget(payload, response_options)
    if not converged:
        first_blocker = next((str(item).strip() for item in final_issues if str(item).strip()), "unknown_blocker")
        base_error = f"goal loop did not converge: {first_blocker}"
        if isinstance(failure_detail, dict):
            hints = failure_detail.get("fix_hints")
            if isinstance(hints, list) and hints:
                base_error = f"{base_error} | hint: {hints[0]}"
        return {
            "error": base_error,
            "error_code": TS_VALIDATION_FAILED,
            "error_detail": failure_detail,
            **payload,
        }
    return payload


__all__ = ["toolsmith_goal_loop"]
