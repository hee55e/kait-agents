"""Shared helpers for toolsmith workflow plan/apply."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from kait_os_main.core.common.tool_result_presentation import prune_null_values
from kait_os_main.utils.text_truncation import truncate_text_middle

from .apply_contract import (
    UPDATE_PATCH_FIELDS,
    normalize_provider_type,
    resolve_provider_profile,
)
from .contracts import ToolsmithValidationError, unwrap_toolsmith_data
from .tool_decorator import extract_tool_decorator_spec

_MODE_SET = {"create", "update", "reuse"}
_STOPWORDS = {
    "a",
    "an",
    "the",
    "for",
    "to",
    "and",
    "or",
    "with",
    "tool",
    "create",
    "make",
    "build",
    "please",
}
_DEFAULT_PLAN_CANDIDATE_LIMIT = 10
_MAX_PLAN_CANDIDATE_LIMIT = 30
_DEFAULT_MAX_INTENT_CHARS = 2000
_MAX_INTENT_CHARS = 10000
_DEFAULT_INTENT_CONFIDENCE_THRESHOLD = 0.45
_DEFAULT_RESPONSE_VERBOSITY = "compact"
_ALLOWED_RESPONSE_VERBOSITY = {"compact", "verbose"}
_DEFAULT_COMPACT_MAX_PAYLOAD_BYTES = 2048
_MIN_RESPONSE_MAX_PAYLOAD_BYTES = 1024

_MODE_HINT_KEYWORDS = {
    "create": ("create", "new tool", "make tool", "build tool", "생성", "만들", "새 도구", "신규"),
    "update": ("update", "modify", "change", "patch", "revise", "수정", "변경", "업데이트", "갱신"),
    "reuse": ("reuse", "existing", "already have", "기존 도구", "재사용", "이미 있는"),
}

_PROVIDER_HINT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("cli", ("cli", "command line", "command-line", "shell command", "터미널 명령", "커맨드")),
    ("terminal", ("terminal", "pty", "interactive shell", "persistent shell", "터미널 세션")),
    ("grpc", ("grpc", "gprc", "rpc service")),
    ("graphql", ("graphql", "graph ql")),
    ("websocket", ("websocket", "ws://", "wss://", "실시간 소켓")),
    ("http_stream", ("http stream", "streaming response", "스트리밍 응답")),
    ("sse", ("server-sent events", "sse", "event stream")),
    ("tcp", ("tcp", "socket")),
    ("udp", ("udp",)),
    ("webrtc", ("webrtc", "rtc")),
    ("mcp", ("mcp", "model context protocol")),
    ("subagent", ("subagent", "sub-agent", "에이전트 위임")),
    ("computer_use", ("computer use", "browser automation", "웹 자동화")),
    ("direct", ("direct provider", "direct runtime")),
    ("http", ("api", "http", "rest", "endpoint", "webhook", "web search", "search api", "웹검색", "검색 api", "검색")),
    ("llm", ("summarize", "translate", "llm", "prompt", "reasoning", "요약", "번역")),
)

_FILESYSTEM_SEARCH_TOKENS = (
    "filesystem",
    "file search",
    "code search",
    "grep",
    "glob",
    "ripgrep",
    "rg ",
    "search_files",
    "파일 검색",
    "코드 검색",
    "파일시스템",
    "파일 시스템",
    "그렙",
    "글롭",
)

_TOOL_NAME_STOPWORDS = {
    "tool",
    "tools",
    "create",
    "make",
    "build",
    "update",
    "modify",
    "change",
    "reuse",
    "new",
    "named",
    "name",
    "called",
    "api",
    "http",
    "https",
    "llm",
    "native",
    "python",
    "cli",
    "wrapper",
    "wrapping",
    "wrap",
}

_INPUT_FIELD_STOPWORDS = {
    "input",
    "inputs",
    "field",
    "fields",
    "param",
    "params",
    "and",
    "or",
    "only",
    "just",
    "만",
    "입력",
}

_TOOL_NAME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:tool\s*name|name)\s*(?:is|=|:)\s*[\"'`]?([a-zA-Z][a-zA-Z0-9_-]{1,63})", re.IGNORECASE),
    re.compile(r"(?:named|called)\s+[\"'`]?([a-zA-Z][a-zA-Z0-9_-]{1,63})", re.IGNORECASE),
    re.compile(r"(?:도구명|툴명|이름)\s*(?:은|는|:|=)\s*[\"'`]?([a-zA-Z][a-zA-Z0-9_-]{1,63})"),
    re.compile(r"([a-zA-Z][a-zA-Z0-9_-]{1,63})\s*(?:tool|도구)", re.IGNORECASE),
)


_URL_PATTERN = re.compile(r"https?://[^\s\]})>,;]+", re.IGNORECASE)
_HTTP_METHOD_PATTERN = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE)\b", re.IGNORECASE)
_ENV_TEMPLATE_PATTERN = re.compile(r"\$\{env\.([A-Za-z0-9_]+)\}")
_ENV_KEY_NAME_PATTERN = re.compile(r"\b([A-Z][A-Z0-9_]*(?:API_KEY|ACCESS_TOKEN|AUTH_TOKEN|TOKEN|SECRET))\b")
_BEARER_ENV_PATTERN = re.compile(r"Bearer\s+(\$\{env\.[A-Za-z0-9_]+\})", re.IGNORECASE)


def _enrich_http_intent_from_text(intent_payload: dict[str, Any]) -> dict[str, Any]:
    """Extract only explicit HTTP facts from free-form intent text.

    This intentionally avoids guessing request bodies. If the URL is still absent,
    the plan layer must ask for clarification instead of emitting an apply-ready
    empty-URL/GET draft.
    """
    enriched = dict(intent_payload)
    text = str(enriched.get("text") or "")
    if not text:
        return enriched

    if not str(enriched.get("url_template") or enriched.get("url") or "").strip():
        url_match = _URL_PATTERN.search(text)
        if url_match:
            enriched["url_template"] = url_match.group(0).rstrip(".")

    if not str(enriched.get("method") or "").strip():
        method_match = _HTTP_METHOD_PATTERN.search(text)
        if method_match:
            enriched["method"] = method_match.group(1).upper()

    env_keys = [str(item).strip() for item in _safe_list(enriched.get("env_keys")) if str(item).strip()]
    for env_key in [*_ENV_TEMPLATE_PATTERN.findall(text), *_ENV_KEY_NAME_PATTERN.findall(text)]:
        if env_key not in env_keys:
            env_keys.append(env_key)
    if env_keys:
        enriched["env_keys"] = env_keys

    if not isinstance(enriched.get("headers"), dict):
        bearer_match = _BEARER_ENV_PATTERN.search(text)
        if bearer_match:
            enriched["headers"] = {"Authorization": f"Bearer {bearer_match.group(1)}"}
        elif re.search(r"\b(Bearer|Authorization)\b", text, re.IGNORECASE) and len(env_keys) == 1:
            enriched["headers"] = {"Authorization": f"Bearer ${{env.{env_keys[0]}}}"}

    return enriched


def _safe_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("{") and text.endswith("}"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                return {}
    return {}


def _safe_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return list(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("[") and text.endswith("]"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    return list(parsed)
            except Exception:
                return []
        # comma-separated fallback
        return [item.strip() for item in text.split(",") if item.strip()]
    return []


def _parse_positive_int(
    value: Any,
    *,
    default: int,
    minimum: int,
    maximum: int,
    field: str = "value",
) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolsmithValidationError(
            f"{field} must be an integer between {minimum} and {maximum}",
            field=field,
            expected=f"integer {minimum}..{maximum}",
            received=value,
            minimum=minimum,
            maximum=maximum,
        )
    if value < minimum or value > maximum:
        raise ToolsmithValidationError(
            f"{field} must be between {minimum} and {maximum}",
            field=field,
            expected=f"integer {minimum}..{maximum}",
            received=value,
            minimum=minimum,
            maximum=maximum,
        )
    return value


def _parse_probability(value: Any, *, default: float, field: str = "value") -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ToolsmithValidationError(
            f"{field} must be a number between 0 and 1",
            field=field,
            expected="number 0..1",
            received=value,
            minimum=0,
            maximum=1,
        )
    parsed = float(value)
    if parsed < 0.0 or parsed > 1.0:
        raise ToolsmithValidationError(
            f"{field} must be between 0 and 1",
            field=field,
            expected="number 0..1",
            received=value,
            minimum=0,
            maximum=1,
        )
    return parsed


def _parse_response_option_bool(value: Any, *, field: str, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ToolsmithValidationError(
            f"{field} must be a boolean",
            field=field,
            expected="boolean",
            received=value,
        )
    return value


def _parse_response_options(
    params: dict[str, Any] | None,
    *,
    defaults: dict[str, Any] | None = None,
) -> dict[str, Any]:
    merged_defaults = {
        "verbosity": _DEFAULT_RESPONSE_VERBOSITY,
        "include_provider_profiles": False,
        "include_input_contract": False,
        "include_utcp_guide": False,
        "include_apply_contract": False,
        "include_plan_payload": False,
        "include_apply_payload": False,
        "omit_null_fields": False,
        "max_payload_bytes": 0,
    }
    if isinstance(defaults, dict):
        merged_defaults.update(defaults)

    raw_params = params if isinstance(params, dict) else {}
    raw_response_options = raw_params.get("response_options")
    if raw_response_options is None:
        raw_options: dict[str, Any] = {}
    elif isinstance(raw_response_options, dict):
        raw_options = dict(raw_response_options)
    else:
        raise ToolsmithValidationError(
            "response_options must be an object",
            field="response_options",
            expected="object",
            received=raw_response_options,
        )
    normalized = dict(merged_defaults)

    raw_verbosity = raw_options.get("verbosity")
    if raw_verbosity is None:
        verbosity = str(normalized["verbosity"]).strip().lower()
    elif isinstance(raw_verbosity, str):
        verbosity = raw_verbosity.strip().lower()
    else:
        raise ToolsmithValidationError(
            "response_options.verbosity must be one of compact|verbose",
            field="response_options.verbosity",
            expected="compact|verbose",
            received=raw_verbosity,
        )
    if verbosity not in _ALLOWED_RESPONSE_VERBOSITY:
        raise ToolsmithValidationError(
            "response_options.verbosity must be one of compact|verbose",
            field="response_options.verbosity",
            expected="compact|verbose",
            received=raw_verbosity,
        )
    normalized["verbosity"] = verbosity

    bool_keys = (
        "include_provider_profiles",
        "include_input_contract",
        "include_utcp_guide",
        "include_apply_contract",
        "include_plan_payload",
        "include_apply_payload",
        "omit_null_fields",
    )
    for key in bool_keys:
        if key in raw_options:
            normalized[key] = _parse_response_option_bool(
                raw_options.get(key),
                field=f"response_options.{key}",
                default=bool(normalized.get(key)),
            )
        elif key in raw_params:
            normalized[key] = _parse_response_option_bool(
                raw_params.get(key),
                field=key,
                default=bool(normalized.get(key)),
            )
        else:
            normalized[key] = _parse_response_option_bool(
                normalized.get(key),
                field=key,
                default=False,
            )

    if verbosity == "verbose":
        for key in bool_keys:
            if key not in raw_options and key not in raw_params:
                normalized[key] = True
    elif "omit_null_fields" not in raw_options and "omit_null_fields" not in raw_params:
        # compact 기본 정책: null 필드 제거로 컨텍스트 토큰 낭비를 줄인다.
        normalized["omit_null_fields"] = True

    raw_max_payload_bytes = None
    if "max_payload_bytes" in raw_options:
        raw_max_payload_bytes = raw_options.get("max_payload_bytes")
        max_payload_field = "response_options.max_payload_bytes"
    elif "max_payload_bytes" in raw_params:
        raw_max_payload_bytes = raw_params.get("max_payload_bytes")
        max_payload_field = "max_payload_bytes"
    elif "max_payload_bytes" in merged_defaults:
        raw_max_payload_bytes = merged_defaults.get("max_payload_bytes")
        max_payload_field = "max_payload_bytes"
    else:
        max_payload_field = "max_payload_bytes"

    normalized["max_payload_bytes"] = _parse_positive_int(
        raw_max_payload_bytes,
        default=0,
        minimum=0,
        maximum=1_000_000,
        field=max_payload_field,
    )
    if 0 < int(normalized.get("max_payload_bytes", 0)) < _MIN_RESPONSE_MAX_PAYLOAD_BYTES:
        raise ToolsmithValidationError(
            f"{max_payload_field} must be 0 or at least {_MIN_RESPONSE_MAX_PAYLOAD_BYTES}",
            field=max_payload_field,
            expected=f"0 or integer {_MIN_RESPONSE_MAX_PAYLOAD_BYTES}..1000000",
            received=normalized.get("max_payload_bytes"),
            minimum=_MIN_RESPONSE_MAX_PAYLOAD_BYTES,
            maximum=1_000_000,
        )

    return normalized


def _is_blank(value: Any) -> bool:
    return value in ("", None, [], {})


def _extract_autofilled_fields(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    fields: list[str] = []
    for key, value in after.items():
        if _is_blank(value):
            continue
        if key not in before or _is_blank(before.get(key)):
            fields.append(key)
    return sorted(set(fields))


def _extract_inline_build_spec(params: dict[str, Any]) -> dict[str, Any]:
    inline_keys = {
        "tool_name",
        "name",
        "description",
        "provider_type",
        "provider",
        "inputs_schema",
        "inputs",
        "outputs_schema",
        "outputs",
        "python_code",
        "code",
        "url_template",
        "url",
        "endpoint",
        "method",
        "headers",
        "body_template",
        "query_params",
        "timeout",
        "post_processor",
        "model",
        "system_prompt",
        "temperature",
        "max_tokens",
        "native_validation_profile",
        "env_keys",
        "required_env_keys",
        "category",
        "tool_provider",
        "provider_config",
        "command_name",
        "param_style",
        "command_template",
        "flag_mapping",
        "output_format",
        "working_dir",
        "env_vars",
        "handler",
        "module",
        "function",
        "implementation",
        "server_name",
        "config",
        "query",
        "variables",
        "host",
        "port",
        "service",
        "signaling_url",
        "direct_type",
        "operation_field",
        "operation",
    }
    extracted = {key: params[key] for key in inline_keys if key in params}
    if "tool_name" not in extracted and extracted.get("name"):
        extracted["tool_name"] = extracted.get("name")
    return extracted


def _normalize_env_keys(value: Any) -> list[str]:
    keys = []
    for item in _safe_list(value):
        if not isinstance(item, str):
            continue
        key = item.strip().upper()
        if key:
            keys.append(key)
    # order-preserving dedupe
    seen: set[str] = set()
    normalized: list[str] = []
    for key in keys:
        if key in seen:
            continue
        seen.add(key)
        normalized.append(key)
    return normalized


def _normalize_build_spec(build_spec: dict[str, Any]) -> dict[str, Any]:
    if not build_spec:
        return {}

    spec = dict(build_spec)
    alias_map = {
        "name": "tool_name",
        "provider": "provider_type",
        "inputs": "inputs_schema",
        "outputs": "outputs_schema",
        "code": "python_code",
        "url": "url_template",
        "endpoint": "url_template",
        "query_params": "query",
        "required_env_keys": "env_keys",
    }
    for alias_key, canonical_key in alias_map.items():
        if canonical_key not in spec and alias_key in spec:
            spec[canonical_key] = spec.get(alias_key)

    inputs_schema = _safe_dict(spec.get("inputs_schema"))
    if inputs_schema:
        spec["inputs_schema"] = inputs_schema

    outputs_schema = _safe_dict(spec.get("outputs_schema"))
    if outputs_schema:
        spec["outputs_schema"] = outputs_schema

    tool_name = str(spec.get("tool_name", "")).strip()
    if tool_name:
        spec["tool_name"] = tool_name

    description = str(spec.get("description", "")).strip()
    if description:
        spec["description"] = description

    python_code = str(spec.get("python_code", "") or "")
    if python_code.strip():
        decorator_spec = extract_tool_decorator_spec(python_code)
        if isinstance(decorator_spec, dict):
            compiled_python_code = str(decorator_spec.get("compiled_python_code", "")).strip()
            if compiled_python_code:
                spec["python_code"] = compiled_python_code

            if not str(spec.get("tool_name", "")).strip() and decorator_spec.get("tool_name"):
                spec["tool_name"] = str(decorator_spec.get("tool_name", "")).strip()

            if not str(spec.get("description", "")).strip() and decorator_spec.get("description"):
                spec["description"] = str(decorator_spec.get("description", "")).strip()

            if not isinstance(spec.get("inputs_schema"), dict) and isinstance(decorator_spec.get("inputs_schema"), dict):
                spec["inputs_schema"] = decorator_spec["inputs_schema"]

            if not isinstance(spec.get("outputs_schema"), dict) and isinstance(decorator_spec.get("outputs_schema"), dict):
                spec["outputs_schema"] = decorator_spec["outputs_schema"]

            merged_env = _normalize_env_keys([*(spec.get("env_keys") or []), *(decorator_spec.get("env_keys") or [])])
            if merged_env:
                spec["env_keys"] = merged_env

            provider_from_decorator = normalize_provider_type(decorator_spec.get("provider_type"))
            if provider_from_decorator and not str(spec.get("provider_type", "")).strip():
                spec["provider_type"] = provider_from_decorator

    provider_type = str(spec.get("provider_type", "")).strip().lower()
    if not provider_type:
        if str(spec.get("url_template", "")).strip():
            provider_type = "http"
        elif str(spec.get("model", "")).strip() or str(spec.get("system_prompt", "")).strip():
            provider_type = "llm"
        else:
            provider_type = "native"
    spec["provider_type"] = normalize_provider_type(provider_type) or provider_type

    method = str(spec.get("method", "")).strip()
    if method:
        spec["method"] = method.upper()

    if "query" in spec:
        spec.pop("query_params", None)

    native_validation_profile = str(spec.get("native_validation_profile", "") or "").strip().lower()
    if native_validation_profile:
        if native_validation_profile not in {"open", "balanced", "strict"}:
            native_validation_profile = "open"
        spec["native_validation_profile"] = native_validation_profile

    spec["env_keys"] = _normalize_env_keys(spec.get("env_keys"))
    return spec


def _autofill_create_build_spec(build_spec: dict[str, Any]) -> dict[str, Any]:
    if not build_spec:
        return {}

    spec = dict(build_spec)
    tool_name = str(spec.get("tool_name", "")).strip()
    if not tool_name:
        return spec

    provider_type = normalize_provider_type(str(spec.get("provider_type", "native")).strip().lower()) or "native"
    spec["provider_type"] = provider_type

    if not str(spec.get("description", "")).strip():
        readable = tool_name.replace("_", " ").strip()
        spec["description"] = f"{readable} tool"

    if not isinstance(spec.get("inputs_schema"), dict):
        spec["inputs_schema"] = {"type": "object", "properties": {}}
    if not isinstance(spec.get("outputs_schema"), dict):
        spec["outputs_schema"] = {"type": "object", "properties": {"result": {"type": "object"}}}

    if provider_type == "native" and not str(spec.get("python_code", "")).strip():
        spec["python_code"] = "def execute(params):\n    return {'result': params}\n"
    elif provider_type == "http":
        if not str(spec.get("method", "")).strip():
            spec["method"] = "GET"
    elif provider_type == "llm":
        if not str(spec.get("model", "")).strip():
            spec["model"] = "gpt-4o-mini"
        if not str(spec.get("system_prompt", "")).strip():
            spec["system_prompt"] = "You are a reliable tool executor."
        if spec.get("temperature") is None:
            spec["temperature"] = 0.3

    return spec


def _normalize_intent(intent: Any) -> dict[str, Any]:
    if isinstance(intent, dict):
        normalized = dict(intent)
        normalized.setdefault("text", str(intent.get("text") or intent.get("description") or ""))
        return normalized
    return {"text": str(intent or "").strip()}


def _truncate_text(value: Any, *, max_chars: int) -> tuple[str, bool]:
    text = str(value or "").strip()
    if len(text) <= max_chars:
        return text, False
    return truncate_text_middle(text, max_chars=max_chars).rstrip(), True


def _extract_mode_hint(intent_payload: dict[str, Any]) -> str:
    for key in ("mode", "action", "recommended_action"):
        value = str(intent_payload.get(key, "")).strip().lower()
        if value in _MODE_SET:
            return value

    text = str(intent_payload.get("text", "")).lower()
    if not text:
        return ""

    for mode in ("update", "reuse", "create"):
        if any(token in text for token in _MODE_HINT_KEYWORDS[mode]):
            return mode
    return ""


def _normalize_category_hint(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if not normalized:
        return ""
    normalized = normalized.replace(".", "/")
    if normalized in {"fs", "file", "files"}:
        return "filesystem"
    return normalized


def _is_workspace_manager_category(value: str | None) -> bool:
    normalized = _normalize_category_hint(value)
    if not normalized:
        return False
    return normalized == "workspace_manager" or normalized.endswith("/workspace_manager")


def _is_filesystem_search_intent(intent_payload: dict[str, Any], intent_text: str) -> bool:
    category_hint = _normalize_category_hint(
        intent_payload.get("category_hint") or intent_payload.get("category")
    )
    if category_hint == "filesystem" or _is_workspace_manager_category(category_hint):
        return True
    lowered = str(intent_text or "").lower()
    return any(token in lowered for token in _FILESYSTEM_SEARCH_TOKENS)


def _normalize_candidate_tool_name(value: Any) -> str:
    raw = str(value or "").strip().strip("\"'`")
    if not raw:
        return ""
    normalized = raw.replace("-", "_")
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{1,63}", normalized):
        return ""
    if normalized.lower() in _TOOL_NAME_STOPWORDS:
        return ""
    return normalized


def _extract_candidate_name(intent_payload: dict[str, Any]) -> str:
    for key in ("tool_name", "name"):
        value = _normalize_candidate_tool_name(intent_payload.get(key))
        if value:
            return value

    text = str(intent_payload.get("text", "")).strip()
    if not text:
        return ""

    lowered = text.lower()
    if _is_sum_intent(lowered):
        return "sum_numbers"

    for pattern in _TOOL_NAME_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        candidate = _normalize_candidate_tool_name(match.group(1))
        if candidate:
            return candidate

    for token in re.findall(r"\b[a-zA-Z][a-zA-Z0-9_]{2,63}\b", text):
        if "_" not in token:
            continue
        candidate = _normalize_candidate_tool_name(token)
        if candidate:
            return candidate

    return ""


def _fallback_tool_name_from_intent(intent_payload: dict[str, Any]) -> str:
    text = str(intent_payload.get("text", "")).strip().lower()
    if _is_sum_intent(text):
        return "sum_numbers"

    explicit_hint = _normalize_candidate_tool_name(intent_payload.get("tool_name") or intent_payload.get("name"))
    if explicit_hint:
        return explicit_hint

    tokens = [token for token in re.findall(r"[a-z0-9_]+", text) if len(token) >= 2]
    filtered = [token for token in tokens if token not in _STOPWORDS and token not in _TOOL_NAME_STOPWORDS]
    if filtered:
        candidate = _normalize_candidate_tool_name("_".join(filtered[:4]))
        if candidate:
            return candidate

    if text:
        digest = hashlib.sha1(text.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
        return f"generated_tool_{digest}"
    return "generated_tool"


def _infer_provider_type(intent_payload: dict[str, Any]) -> str:
    provider = normalize_provider_type(str(intent_payload.get("provider_type", "")).strip().lower())
    if provider:
        return provider

    text = str(intent_payload.get("text", "")).lower()
    if _is_sum_intent(text):
        return "native"
    for provider_type, tokens in _PROVIDER_HINT_KEYWORDS:
        if any(token in text for token in tokens):
            return normalize_provider_type(provider_type) or provider_type
    return "native"


def _is_sum_intent(text: str) -> bool:
    lowered = str(text or "").lower()
    if not lowered:
        return False
    if re.search(r"\b(sum|sum_numbers|add|add_numbers|addition)\b", lowered):
        return True
    if any(token in lowered for token in ("합", "합계", "덧셈", "더하기", "합산")):
        return True
    return False


def _estimate_intent_resolution_confidence(
    *,
    intent_payload: dict[str, Any],
    intent_text: str,
    extracted_tool_name: str,
    inferred_tool_name: str,
    provider_type: str,
    explicit_provider_type: str,
    candidate_tools: list[dict[str, Any]],
) -> dict[str, Any]:
    score = 0.15
    reasons: list[str] = ["base"]

    normalized_intent = str(intent_text or "").strip()
    category_hint = _normalize_category_hint(intent_payload.get("category_hint") or intent_payload.get("category"))
    normalized_provider = normalize_provider_type(provider_type) or str(provider_type or "").strip().lower()
    normalized_explicit_provider = normalize_provider_type(explicit_provider_type) or str(explicit_provider_type or "").strip().lower()
    if _extract_mode_hint(intent_payload):
        score += 0.15
        reasons.append("intent_mode_hint")

    if extracted_tool_name:
        score += 0.35
        reasons.append("explicit_tool_name")
    elif inferred_tool_name.startswith("generated_tool_"):
        score -= 0.10
        reasons.append("hashed_fallback_tool_name")
    elif inferred_tool_name:
        score += 0.08
        reasons.append("heuristic_tool_name")

    if normalized_explicit_provider:
        score += 0.25
        reasons.append("explicit_provider_type")
    elif normalized_provider and normalized_provider != "native":
        score += 0.20
        reasons.append("inferred_provider_type")

    if category_hint:
        score += 0.12
        reasons.append("category_hint")

    if candidate_tools:
        score += 0.12
        reasons.append("candidate_tools_found")

    if len(normalized_intent) >= 20:
        score += 0.08
        reasons.append("intent_length>=20")

    if _is_sum_intent(normalized_intent):
        score += 0.15
        reasons.append("sum_intent_signature")

    clamped = max(0.0, min(1.0, score))
    return {
        "score": round(clamped, 3),
        "reasons": reasons,
    }


def _sum_native_defaults(tool_name: str) -> dict[str, Any]:
    resolved_name = tool_name or "sum_numbers"
    return {
        "tool_name": resolved_name,
        "description": "두 숫자 입력(a, b)을 더해 합계를 반환합니다.",
        "provider_type": "native",
        "inputs_schema": {
            "type": "object",
            "properties": {
                "a": {"type": "number", "description": "첫 번째 숫자"},
                "b": {"type": "number", "description": "두 번째 숫자"},
            },
            "required": ["a", "b"],
        },
        "outputs_schema": {
            "type": "object",
            "properties": {
                "sum": {"type": "number", "description": "a+b 결과"},
            },
            "required": ["sum"],
        },
        "env_keys": [],
        "python_code": (
            "def execute(params):\n"
            "    a = float(params.get('a', 0))\n"
            "    b = float(params.get('b', 0))\n"
            "    return {'sum': a + b}\n"
        ),
    }


def _tokenize_text(value: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9_]+", str(value or "").lower())
    return [token for token in tokens if len(token) >= 2 and token not in _STOPWORDS]


def _filter_candidate_tools(candidate_tools: list[dict[str, Any]], *, intent_text: str, query: str) -> list[dict[str, Any]]:
    if not candidate_tools:
        return []

    if _is_sum_intent(intent_text):
        # 계산/변환 계열 intent에서는 무관한 검색 도구 추천을 기본 차단
        return []

    keywords = set(_tokenize_text(intent_text) + _tokenize_text(query))
    if not keywords:
        return candidate_tools

    filtered: list[dict[str, Any]] = []
    for item in candidate_tools:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).lower()
        description = str(item.get("description", "")).lower()
        score = 0
        discovered_by = item.get("discovered_by")
        discovered_query = discovered_by.get("query") if isinstance(discovered_by, dict) else None
        effective_query = str(query or discovered_query or "").strip().lower()

        if effective_query and effective_query == name:
            score += 3
        if any(keyword in name for keyword in keywords):
            score += 2
        if any(keyword in description for keyword in keywords):
            score += 1
        if item.get("match_type") in {"exact_name", "prefix", "name"}:
            score += 1
        if score >= 2:
            filtered.append(item)
    return filtered


def _build_spec_draft(intent_payload: dict[str, Any], provider_type: str, tool_name: str) -> dict[str, Any]:
    if _is_sum_intent(str(intent_payload.get("text", ""))):
        return _sum_native_defaults(tool_name)

    inputs_schema = intent_payload.get("inputs_schema")
    if not isinstance(inputs_schema, dict):
        inputs_schema = {"type": "object", "properties": {}}
    input_properties = inputs_schema.get("properties") if isinstance(inputs_schema.get("properties"), dict) else {}
    if not input_properties:
        inferred_fields = _infer_input_fields_from_intent_text(str(intent_payload.get("text", "")))
        if inferred_fields:
            inputs_schema = {
                "type": "object",
                "properties": {name: {"type": "string"} for name in inferred_fields},
                "required": inferred_fields,
            }

    outputs_schema = intent_payload.get("outputs_schema")
    if not isinstance(outputs_schema, dict):
        outputs_schema = {"type": "object", "properties": {"result": {"type": "object"}}}

    normalized_provider = normalize_provider_type(provider_type) or provider_type or "native"
    draft = {
        "tool_name": tool_name,
        "description": str(intent_payload.get("description") or intent_payload.get("text") or "").strip(),
        "provider_type": normalized_provider,
        "inputs_schema": inputs_schema,
        "outputs_schema": outputs_schema,
        "env_keys": intent_payload.get("env_keys", []),
    }

    if normalized_provider == "native":
        draft["python_code"] = str(
            intent_payload.get("python_code")
            or "def execute(params):\n    return {'result': params}\n"
        )
    elif normalized_provider == "http":
        intent_payload = _enrich_http_intent_from_text(intent_payload)
        draft["env_keys"] = intent_payload.get("env_keys", [])
        draft["url_template"] = str(intent_payload.get("url_template") or intent_payload.get("url") or "")
        explicit_method = str(intent_payload.get("method") or "").strip()
        if explicit_method:
            draft["method"] = explicit_method.upper()
        headers = intent_payload.get("headers")
        if isinstance(headers, dict) and headers:
            draft["headers"] = headers

        body_template = intent_payload.get("body_template")
        if body_template is not None:
            draft["body_template"] = body_template

        query_payload = intent_payload.get("query")
        if not isinstance(query_payload, dict):
            legacy_query = intent_payload.get("query_params")
            if isinstance(legacy_query, dict):
                query_payload = legacy_query
        if isinstance(query_payload, dict) and query_payload:
            draft["query"] = query_payload
        else:
            properties = inputs_schema.get("properties") if isinstance(inputs_schema, dict) else {}
            if isinstance(properties, dict):
                if "query" in properties:
                    draft["query"] = {"q": "${inputs.query}"}
                elif "q" in properties:
                    draft["query"] = {"q": "${inputs.q}"}
    elif normalized_provider == "llm":
        draft["model"] = str(intent_payload.get("model") or "gpt-4o-mini")
        draft["system_prompt"] = str(intent_payload.get("system_prompt") or "You are a reliable tool executor.")
        draft["temperature"] = intent_payload.get("temperature", 0.3)
    elif normalized_provider == "cli":
        draft["command_name"] = str(intent_payload.get("command_name") or "").strip()
        draft["param_style"] = str(intent_payload.get("param_style") or "named")
    else:
        draft["tool_provider"] = {"provider_type": normalized_provider}
        profile = resolve_provider_profile(normalized_provider)
        if isinstance(profile, dict):
            required_fields = profile.get("required_fields", [])
            if isinstance(required_fields, list):
                for field_name in required_fields:
                    field_key = str(field_name).strip()
                    if not field_key or field_key in draft:
                        continue
                    draft[field_key] = intent_payload.get(field_key, "")

    return draft


def _build_plan_search_targets(
    intent_payload: dict[str, Any],
    *,
    intent_text: str,
    tool_name: str,
    candidate_limit: int,
) -> list[dict[str, Any]]:
    if _is_sum_intent(intent_text):
        return []

    query_hint = str(intent_payload.get("query", "")).strip()
    category_hint = _normalize_category_hint(
        intent_payload.get("category_hint") or intent_payload.get("category")
    )
    keyword_query = " ".join(_tokenize_text(intent_text)[:3]).strip()
    primary_query = (query_hint or tool_name or keyword_query).strip()

    targets: list[dict[str, Any]] = []
    if primary_query:
        targets.append({"scope": "all", "query": primary_query, "limit": candidate_limit})

    if category_hint:
        payload: dict[str, Any] = {"scope": "all", "category": category_hint, "limit": candidate_limit}
        if primary_query:
            payload["query"] = primary_query
        targets.append(payload)

    if _is_filesystem_search_intent(intent_payload, intent_text):
        for query in ("grep", "glob", "search_files"):
            targets.append(
                {
                    "scope": "all",
                    "category": "filesystem",
                    "query": query,
                    "limit": candidate_limit,
                }
            )

    deduped: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for target in targets:
        key = (
            str(target.get("scope", "")),
            str(target.get("category", "")),
            str(target.get("query", "")),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(target)
    return deduped


def _candidate_rank(item: dict[str, Any]) -> int:
    match_type = str(item.get("match_type", "")).strip().lower()
    if match_type == "exact_name":
        return 0
    if match_type == "prefix":
        return 1
    if match_type == "name":
        return 2
    if match_type == "description":
        return 3
    return 4


async def _collect_candidate_tools(
    *,
    list_tools_func,
    context: dict[str, Any] | None,
    search_targets: list[dict[str, Any]],
    intent_text: str,
    candidate_limit: int,
) -> tuple[list[dict[str, Any]], list[str]]:
    merged_by_name: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []

    for payload in search_targets:
        search_payload = dict(payload)
        if not str(search_payload.get("query", "")).strip():
            search_payload.pop("query", None)

        search_env = await list_tools_func(search_payload, context)
        ok, data, _error_code, error_message = unwrap_toolsmith_data(search_env)
        if not ok or not isinstance(data, dict):
            if error_message:
                category = str(search_payload.get("category", "") or "all")
                query = str(search_payload.get("query", "") or "*")
                warnings.append(f"search_failed[{category}:{query}]")
            continue

        for raw_item in data.get("tools", []):
            if not isinstance(raw_item, dict):
                continue
            name = str(raw_item.get("name", "")).strip()
            if not name:
                continue

            item = dict(raw_item)
            item.setdefault("source", "system")
            item["discovered_by"] = {
                "query": search_payload.get("query"),
                "category": search_payload.get("category"),
            }
            item["_rank"] = _candidate_rank(item)

            prev = merged_by_name.get(name)
            if prev is None or int(item["_rank"]) < int(prev.get("_rank", 999)):
                merged_by_name[name] = item

    ranked = sorted(merged_by_name.values(), key=lambda row: (int(row.get("_rank", 999)), str(row.get("name", ""))))
    stripped = [{k: v for k, v in row.items() if k != "_rank"} for row in ranked]
    filtered = _filter_candidate_tools(stripped, intent_text=intent_text, query="")
    return filtered[:candidate_limit], warnings


def _assess_reuse_confidence(
    candidate_tools: list[dict[str, Any]],
    *,
    tool_name: str,
) -> dict[str, Any]:
    if not candidate_tools or not isinstance(candidate_tools[0], dict):
        return {
            "passes": False,
            "score": 0,
            "threshold": 4,
            "top_candidate_name": None,
            "top_match_type": None,
            "reasons": ["no_candidates"],
        }

    top = candidate_tools[0]
    top_name = str(top.get("name", "")).strip()
    top_match_type = str(top.get("match_type", "")).strip().lower()
    discovered_by = top.get("discovered_by")
    discovered_query = str(discovered_by.get("query", "")).strip().lower() if isinstance(discovered_by, dict) else ""
    discovered_category = str(discovered_by.get("category", "")).strip().lower() if isinstance(discovered_by, dict) else ""

    score = 0
    reasons: list[str] = []

    match_type_score = {
        "exact_name": 4,
        "prefix": 3,
        "name": 2,
        "description": 1,
    }
    score += int(match_type_score.get(top_match_type, 0))
    if top_match_type:
        reasons.append(f"match_type:{top_match_type}")

    source = str(top.get("source", "")).strip().lower()
    if source == "user":
        score += 1
        reasons.append("source:user")

    top_category = str(top.get("category", "")).strip().lower()
    if top_category and discovered_category and top_category == discovered_category:
        score += 2
        reasons.append("category_match")

    top_name_lower = top_name.lower()
    if discovered_query and discovered_query == top_name_lower:
        score += 1
        reasons.append("query_equals_name")

    threshold = 4
    normalized_tool_name = str(tool_name or "").strip().lower()
    if normalized_tool_name:
        threshold = 5
        if top_name_lower == normalized_tool_name:
            score += 4
            reasons.append("tool_name_exact")
        elif top_name_lower.startswith(normalized_tool_name) or normalized_tool_name.startswith(top_name_lower):
            score += 2
            reasons.append("tool_name_prefix")
        elif normalized_tool_name in top_name_lower:
            score += 1
            reasons.append("tool_name_contains")
        else:
            score -= 3
            reasons.append("tool_name_mismatch")

    return {
        "passes": score >= threshold,
        "score": score,
        "threshold": threshold,
        "top_candidate_name": top_name or None,
        "top_match_type": top_match_type or None,
        "reasons": reasons,
    }


def _collect_build_spec_validation_diagnostics(
    mode: str,
    build_spec: dict[str, Any],
    *,
    strict_create: bool = False,
    strict_update: bool = False,
) -> dict[str, Any]:
    missing: list[str] = []
    unsatisfied_any_of_groups: list[list[str]] = []
    if not build_spec:
        return {
            "missing_fields": ["build_spec"],
            "required_any_of_groups": [],
        }

    tool_name = str(build_spec.get("tool_name", "")).strip()
    if not tool_name:
        missing.append("build_spec.tool_name")

    if mode == "create":
        provider_type = normalize_provider_type(str(build_spec.get("provider_type", "")).strip().lower()) or str(
            build_spec.get("provider_type", "")
        ).strip().lower()
        if strict_create:
            if not str(build_spec.get("description", "")).strip():
                missing.append("build_spec.description")
            if not provider_type:
                missing.append("build_spec.provider_type")

            profile = resolve_provider_profile(provider_type) if provider_type else None
            if isinstance(profile, dict):
                required_fields = profile.get("required_fields", [])
                if isinstance(required_fields, list):
                    for field_name in required_fields:
                        field_key = str(field_name).strip()
                        if not field_key:
                            continue
                        if _is_blank(build_spec.get(field_key)):
                            missing.append(f"build_spec.{field_key}")

                required_any_of = profile.get("required_any_of", [])
                if isinstance(required_any_of, list) and required_any_of:
                    satisfied = False
                    for group in required_any_of:
                        if not isinstance(group, list) or not group:
                            continue
                        if all(not _is_blank(build_spec.get(str(field).strip())) for field in group if str(field).strip()):
                            satisfied = True
                            break
                    if not satisfied:
                        for group in required_any_of:
                            if not isinstance(group, list):
                                continue
                            normalized_group = [str(field).strip() for field in group if str(field).strip()]
                            if normalized_group:
                                unsatisfied_any_of_groups.append(normalized_group)
                        for group in required_any_of:
                            if not isinstance(group, list):
                                continue
                            for field in group:
                                field_key = str(field).strip()
                                if field_key and _is_blank(build_spec.get(field_key)):
                                    missing.append(f"build_spec.{field_key}")
    elif mode == "update" and strict_update:
        has_patch_field = any(not _is_blank(build_spec.get(field)) for field in UPDATE_PATCH_FIELDS) or bool(
            _safe_dict(build_spec.get("tool_provider")) or _safe_dict(build_spec.get("provider_config"))
        )
        if not has_patch_field:
            missing.append("build_spec.<at_least_one_patch_field>")

    # order-preserving dedupe
    seen: set[str] = set()
    deduped: list[str] = []
    for field in missing:
        if field in seen:
            continue
        seen.add(field)
        deduped.append(field)
    return {
        "missing_fields": deduped,
        "required_any_of_groups": unsatisfied_any_of_groups,
    }


def _trace(step: str, status: str, **extra: Any) -> dict[str, Any]:
    payload = {"step": step, "status": status}
    payload.update(extra)
    return payload


def _prune_nulls(value: Any) -> Any:
    return prune_null_values(value)


def _infer_input_fields_from_intent_text(text: str) -> list[str]:
    lowered = str(text or "").strip().lower()
    if not lowered:
        return []

    patterns: tuple[re.Pattern[str], ...] = (
        re.compile(r"\binputs?\b\s*[:=]\s*([^\n.;]+)", re.IGNORECASE),
        re.compile(r"입력(?:은|는)?\s*[:=]?\s*([^\n.;]+)"),
    )

    candidates: list[str] = []
    for pattern in patterns:
        for match in pattern.finditer(lowered):
            raw_segment = str(match.group(1) or "").strip()
            if not raw_segment:
                continue
            segment = re.split(r"(?:\bonly\b|만\b|으로\b)", raw_segment, maxsplit=1)[0]
            for token in re.findall(r"[a-z][a-z0-9_]{0,63}", segment):
                field_name = token.strip().lower()
                if not field_name or field_name in _INPUT_FIELD_STOPWORDS:
                    continue
                candidates.append(field_name)

    deduped: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        deduped.append(candidate)
        if len(deduped) >= 12:
            break
    return deduped
