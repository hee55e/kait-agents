"""Toolsmith user-tool creation/update lifecycle."""

from __future__ import annotations

import ast
import json
import logging
import re
import shlex
import shutil
import sys
from typing import Any
from uuid import UUID

from kait_os_main.config.tool_metadata import get_allowed_provider_types

from .apply_contract import normalize_provider_type
from .contracts import (
    TS_DB_UNAVAILABLE,
    TS_INTERNAL_ERROR,
    TS_NO_OP,
    TS_TOOL_ALREADY_EXISTS,
    TS_TOOL_NOT_FOUND,
    TS_VALIDATION_FAILED,
    toolsmith_noop_envelope,
    toolsmith_public_handler,
)
from .shared_context import get_context_with_fallback
from .tool_decorator import extract_tool_decorator_spec
from .tool_manager_policy import enforce_tool_manager_action_policy

logger = logging.getLogger(__name__)

_ENV_PATTERN = re.compile(r"\$\{env\.([A-Z_][A-Z0-9_]*)\}")
_TEMPLATE_PATTERN = re.compile(r"\$\{([^}]+)\}|\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_VALID_METHODS = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"}
_DANGEROUS_CALLS = {"eval", "exec", "compile", "__import__"}
_BLOCKED_IMPORT_MODULES = {"subprocess", "socket", "ctypes", "multiprocessing", "resource"}
_NATIVE_VALIDATION_OPEN = "open"
_NATIVE_VALIDATION_BALANCED = "balanced"
_NATIVE_VALIDATION_STRICT = "strict"
_NATIVE_VALIDATION_MODES = {
    _NATIVE_VALIDATION_OPEN,
    _NATIVE_VALIDATION_BALANCED,
    _NATIVE_VALIDATION_STRICT,
}
_DEFINITION_PATCH_KEYS = {
    "provider_type",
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
    "model",
    "system_prompt",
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
}

_COMMON_TOOL_PARAM_KEYS = {
    "tool_name",
    "name",
    "description",
    "provider_type",
    "category",
    "inputs_schema",
    "outputs_schema",
    "env_keys",
    "required_env_keys",
    "tool_provider",
    "provider_config",
    "display_name",
    "version",
    "metadata",
    "icon_url",
    "tags",
    "is_active",
    "native_validation_profile",
}


def _sync_request_manual_snapshot(definition: dict[str, Any]) -> None:
    if not isinstance(definition, dict):
        return
    if not str(definition.get("name", "")).strip():
        return
    try:
        from kait_os_main.tools.tool_registry import set_request_custom_tools

        set_request_custom_tools([definition])
    except Exception as exc:
        logger.warning("[Toolsmith] Request manual snapshot sync warning: %s", exc)


def _normalize_tags(value: Any) -> list[str]:
    tags: list[str] = []
    if isinstance(value, list):
        for item in value:
            if not isinstance(item, str):
                continue
            token = item.strip()
            if token:
                tags.append(token)
    elif isinstance(value, str):
        text = value.strip()
        if text:
            tags = [token.strip() for token in text.split(",") if token.strip()]

    deduped: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        if tag in seen:
            continue
        seen.add(tag)
        deduped.append(tag)
    return deduped


def _extract_env_patterns(value: Any, env_keys: set[str]) -> None:
    if isinstance(value, str):
        for match in _ENV_PATTERN.findall(value):
            env_keys.add(match)
        return

    if isinstance(value, dict):
        for item in value.values():
            _extract_env_patterns(item, env_keys)
        return

    if isinstance(value, list):
        for item in value:
            _extract_env_patterns(item, env_keys)


def _extract_template_input_keys(value: Any, input_keys: set[str]) -> None:
    if isinstance(value, str):
        for raw_a, raw_b in _TEMPLATE_PATTERN.findall(value):
            token = (raw_a or raw_b or "").strip()
            if not token:
                continue
            if token.startswith("env."):
                continue
            if token.startswith("inputs."):
                token = token.split(".", 1)[1]
            if "." in token:
                token = token.split(".", 1)[0]
            input_keys.add(token)
        return

    if isinstance(value, dict):
        for item in value.values():
            _extract_template_input_keys(item, input_keys)
        return

    if isinstance(value, list):
        for item in value:
            _extract_template_input_keys(item, input_keys)


def _normalize_schema(schema_value: Any, *, field_name: str) -> dict[str, Any]:
    schema = schema_value
    if schema is None:
        return {"type": "object", "properties": {}}

    if isinstance(schema, str):
        text = schema.strip()
        if not text:
            return {"type": "object", "properties": {}}
        try:
            schema = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{field_name} must be valid JSON object string") from exc

    if not isinstance(schema, dict):
        raise ValueError(
            f"{field_name} must be an object. "
            f"example: {{\"type\":\"object\",\"properties\":{{\"a\":{{\"type\":\"number\"}}}},\"required\":[\"a\"]}}"
        )

    if schema.get("type") != "object":
        raise ValueError(
            f"{field_name}.type must be 'object'. "
            f"example: {{\"type\":\"object\",\"properties\":{{\"a\":{{\"type\":\"number\"}},\"b\":{{\"type\":\"number\"}}}},\"required\":[\"a\",\"b\"]}}"
        )

    properties = schema.get("properties")
    if properties is None:
        schema["properties"] = {}
    elif not isinstance(properties, dict):
        raise ValueError(
            f"{field_name}.properties must be an object. "
            f"example: {{\"type\":\"object\",\"properties\":{{\"query\":{{\"type\":\"string\"}}}}}}"
        )

    required = schema.get("required")
    if required is not None and not isinstance(required, list):
        raise ValueError(f"{field_name}.required must be an array")

    return schema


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


def _extract_provider_overrides(params: dict[str, Any]) -> dict[str, Any]:
    overrides: dict[str, Any] = {}

    tool_provider = _safe_dict(params.get("tool_provider"))
    if tool_provider:
        overrides.update(tool_provider)

    provider_config = _safe_dict(params.get("provider_config"))
    if provider_config:
        overrides.update(provider_config)

    for key, value in params.items():
        if key in _COMMON_TOOL_PARAM_KEYS:
            continue
        if key.startswith("_"):
            continue
        overrides[key] = value

    return overrides


def _build_provider_payload(
    *,
    provider_type: str,
    params: dict[str, Any],
    base_provider: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if isinstance(base_provider, dict):
        payload.update(base_provider)
    payload.update(_extract_provider_overrides(params))
    payload["provider_type"] = provider_type
    return payload


def _normalize_provider_type_or_error(provider_type_raw: Any) -> tuple[str | None, str | None]:
    raw = str(provider_type_raw or "").strip().lower() or "native"
    provider_type = normalize_provider_type(raw) or raw

    allowed_types = {str(item).strip().lower() for item in get_allowed_provider_types(include_dynamic=True)}
    if provider_type not in allowed_types:
        allowed_preview = ", ".join(sorted(list(allowed_types))[:30])
        return None, f"Unknown provider_type: {provider_type}. Allowed types include: {allowed_preview}"
    return provider_type, None


def _resolve_native_validation_profile(raw_profile: Any, *, default: str = _NATIVE_VALIDATION_OPEN) -> str:
    profile = str(raw_profile or "").strip().lower()
    if not profile:
        return default
    if profile not in _NATIVE_VALIDATION_MODES:
        allowed = ", ".join(sorted(_NATIVE_VALIDATION_MODES))
        raise ValueError(f"native_validation_profile must be one of: {allowed}")
    return profile


def _hydrate_native_params_from_decorator(params: dict[str, Any]) -> dict[str, Any]:
    hydrated = dict(params)
    python_code = str(hydrated.get("python_code", "") or "")
    if not python_code.strip():
        return hydrated

    decorator_spec = extract_tool_decorator_spec(python_code)
    if not isinstance(decorator_spec, dict):
        return hydrated

    if not str(hydrated.get("tool_name", "")).strip() and decorator_spec.get("tool_name"):
        hydrated["tool_name"] = str(decorator_spec.get("tool_name", "")).strip()

    if not str(hydrated.get("description", "")).strip() and decorator_spec.get("description"):
        hydrated["description"] = str(decorator_spec.get("description", "")).strip()

    if "inputs_schema" not in hydrated and isinstance(decorator_spec.get("inputs_schema"), dict):
        hydrated["inputs_schema"] = decorator_spec["inputs_schema"]

    if "outputs_schema" not in hydrated and isinstance(decorator_spec.get("outputs_schema"), dict):
        hydrated["outputs_schema"] = decorator_spec["outputs_schema"]

    merged_env_keys: list[str] = []
    existing_env = hydrated.get("env_keys")
    if isinstance(existing_env, list):
        merged_env_keys.extend(str(item).strip().upper() for item in existing_env if str(item).strip())
    merged_env_keys.extend(str(item).strip().upper() for item in decorator_spec.get("env_keys", []) if str(item).strip())
    if merged_env_keys:
        deduped: list[str] = []
        seen: set[str] = set()
        for key in merged_env_keys:
            if key in seen:
                continue
            seen.add(key)
            deduped.append(key)
        hydrated["env_keys"] = deduped

    decorated_provider_type = normalize_provider_type(decorator_spec.get("provider_type")) or "native"
    if not str(hydrated.get("provider_type", "")).strip():
        hydrated["provider_type"] = decorated_provider_type

    # Convert decorated function to executable execute(params) format.
    compiled = str(decorator_spec.get("compiled_python_code", "")).strip()
    if compiled:
        hydrated["python_code"] = compiled

    return hydrated


def _validate_native_python_code(
    python_code: str,
    *,
    validation_profile: str = _NATIVE_VALIDATION_OPEN,
) -> None:
    if not python_code.strip():
        raise ValueError("python_code is required for native provider")

    try:
        tree = ast.parse(python_code)
    except SyntaxError as exc:
        raise ValueError(f"python_code syntax error: {exc.msg}") from exc

    execute_fn: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "execute":
            execute_fn = node
            break

    if execute_fn is None:
        raise ValueError("python_code must define execute(params) function")

    if len(execute_fn.args.args) < 1:
        raise ValueError("execute function must accept at least one argument")

    if validation_profile == _NATIVE_VALIDATION_OPEN:
        return

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            func_name = node.func.id
            if func_name in _DANGEROUS_CALLS:
                raise ValueError(f"python_code uses blocked call '{func_name}'")
            if validation_profile == _NATIVE_VALIDATION_STRICT and func_name == "open":
                raise ValueError("python_code uses blocked filesystem call 'open'")

        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if validation_profile == _NATIVE_VALIDATION_STRICT:
                raise ValueError("python_code import statements are not allowed in strict profile")

            if validation_profile == _NATIVE_VALIDATION_BALANCED:
                imported_module_names: set[str] = set()
                if isinstance(node, ast.Import):
                    imported_module_names = {alias.name.split(".", 1)[0] for alias in node.names if alias.name}
                else:
                    module_name = (node.module or "").split(".", 1)[0]
                    if module_name:
                        imported_module_names = {module_name}

                blocked = sorted(name for name in imported_module_names if name in _BLOCKED_IMPORT_MODULES)
                if blocked:
                    raise ValueError(f"python_code imports blocked module(s): {', '.join(blocked)}")


def _compile_native_python_code(
    python_code: str,
    *,
    validation_profile: str,
) -> str:
    resolved_code = str(python_code or "")
    decorator_spec = extract_tool_decorator_spec(resolved_code)
    if isinstance(decorator_spec, dict) and decorator_spec.get("compiled_python_code"):
        resolved_code = str(decorator_spec.get("compiled_python_code"))
    _validate_native_python_code(
        resolved_code,
        validation_profile=validation_profile,
    )
    return resolved_code


def _validate_http_provider(
    *,
    provider_config: dict[str, Any],
    inputs_schema: dict[str, Any],
) -> dict[str, Any]:
    url_template = str(provider_config.get("url_template", "")).strip()
    if not url_template:
        raise ValueError("url_template is required for http provider")

    method = str(provider_config.get("method", "GET")).strip().upper() or "GET"
    if method not in _VALID_METHODS:
        raise ValueError(f"Unsupported HTTP method: {method}")

    timeout_value = provider_config.get("timeout", 30)
    try:
        timeout = int(timeout_value)
    except Exception as exc:
        raise ValueError("timeout must be an integer") from exc
    if timeout <= 0:
        raise ValueError("timeout must be greater than 0")

    query = provider_config.get("query")
    legacy_query_params = provider_config.get("query_params")
    if query is None and legacy_query_params is not None:
        query = legacy_query_params
    elif query is not None and legacy_query_params is not None and query != legacy_query_params:
        raise ValueError("query and query_params cannot differ; use a single query field")
    if query is not None and not isinstance(query, dict):
        raise ValueError("query must be an object")

    declared_inputs = set((inputs_schema.get("properties") or {}).keys())
    referenced_inputs: set[str] = set()
    _extract_template_input_keys(provider_config, referenced_inputs)
    unknown_inputs = sorted(token for token in referenced_inputs if token and token not in declared_inputs)
    if unknown_inputs:
        raise ValueError(f"http template references undeclared input fields: {', '.join(unknown_inputs)}")

    validated = dict(provider_config)
    validated["method"] = method
    validated["timeout"] = timeout
    if query is not None:
        validated["query"] = query
    validated.pop("query_params", None)
    return validated


def _validate_llm_provider(provider_config: dict[str, Any]) -> dict[str, Any]:
    model = str(provider_config.get("model", "")).strip()
    if not model:
        raise ValueError("model is required for llm provider")

    system_prompt = str(provider_config.get("system_prompt", "")).strip()
    if len(system_prompt) < 5:
        raise ValueError("system_prompt must be at least 5 characters for llm provider")

    temperature = provider_config.get("temperature", 0.7)
    try:
        temperature = float(temperature)
    except Exception as exc:
        raise ValueError("temperature must be a number") from exc

    if temperature < 0 or temperature > 2:
        raise ValueError("temperature must be between 0 and 2")

    validated = dict(provider_config)
    validated["model"] = model
    validated["system_prompt"] = system_prompt
    validated["temperature"] = temperature
    return validated


def _extract_cli_command_binary(command_name: str) -> str:
    raw = str(command_name or "").strip()
    if not raw:
        return ""
    try:
        parts = shlex.split(raw, posix=sys.platform != "win32")
    except ValueError:
        parts = raw.split()
    if not parts:
        return ""
    return str(parts[0]).strip()


def _resolve_cli_command_path(command_binary: str) -> str | None:
    binary = str(command_binary or "").strip()
    if not binary:
        return None

    resolved = shutil.which(binary)
    if resolved:
        return resolved

    probe_cmd = ["where", binary] if sys.platform == "win32" else ["which", binary]
    try:
        import subprocess

        completed = subprocess.run(
            probe_cmd,
            capture_output=True,
            check=False,
            timeout=3,
            text=True,
        )
    except Exception:
        return None
    if completed.returncode != 0:
        return None
    for line in str(completed.stdout or "").splitlines():
        candidate = line.strip()
        if candidate:
            return candidate
    return None


def _build_cli_install_guide(command_binary: str) -> str:
    binary = str(command_binary or "").strip() or "your-command"
    if sys.platform == "win32":
        return (
            f"1) `where {binary}`로 설치 여부를 확인하세요. "
            f"2) 없으면 `winget search {binary}` 후 `winget install <패키지명>` 또는 `choco install {binary}`로 설치하세요. "
            "3) 새 셸을 열어 PATH를 갱신한 뒤 다시 시도하세요."
        )
    return (
        f"1) `which {binary}`로 설치 여부를 확인하세요. "
        f"2) 없으면 OS 패키지 매니저로 설치하세요(예: `brew install {binary}`, `apt install {binary}`). "
        "3) PATH 반영 후 다시 시도하세요."
    )


def _validate_cli_command_availability(provider_config: dict[str, Any]) -> tuple[bool, str, str]:
    command_name = str(provider_config.get("command_name", "")).strip()
    command_binary = _extract_cli_command_binary(command_name)
    if not command_binary:
        install_guide = _build_cli_install_guide(command_binary)
        return False, "command_name is required for cli provider", install_guide

    if _resolve_cli_command_path(command_binary):
        return True, "", ""

    install_guide = _build_cli_install_guide(command_binary)
    error_message = f"CLI command '{command_binary}' is not available in PATH. Install guide: {install_guide}"
    return False, error_message, install_guide


def _normalize_env_keys(
    *,
    declared_env_keys: Any,
    provider_config: dict[str, Any],
    inputs_schema: dict[str, Any],
    outputs_schema: dict[str, Any] | None,
) -> list[str]:
    env_keys: set[str] = set()
    if isinstance(declared_env_keys, list):
        for item in declared_env_keys:
            if not isinstance(item, str):
                continue
            key = item.strip().upper()
            if key:
                env_keys.add(key)

    _extract_env_patterns(provider_config, env_keys)
    _extract_env_patterns(inputs_schema, env_keys)
    _extract_env_patterns(outputs_schema or {}, env_keys)
    return sorted(env_keys)


def _build_utcp_definition(
    *,
    tool_name: str,
    description: str,
    display_name: str | None,
    category: str | None,
    version: str | None,
    inputs_schema: dict[str, Any],
    provider_type: str,
    provider_config: dict[str, Any],
    outputs_schema: dict[str, Any] | None = None,
    env_keys: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    icon_url: str | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    resolved_display_name = str(display_name or "").strip() or tool_name
    resolved_category = str(category or "").strip() or "generated"
    resolved_version = str(version or "").strip() or "1.0.0"
    utcp = {
        "name": tool_name,
        "display_name": resolved_display_name,
        "description": description,
        "category": resolved_category,
        "version": resolved_version,
        "inputs": inputs_schema,
        "outputs": outputs_schema or {"type": "object", "properties": {"result": {"type": "object"}}},
    }
    if env_keys:
        utcp["env_keys"] = env_keys
    if isinstance(metadata, dict) and metadata:
        utcp["metadata"] = metadata
    if str(icon_url or "").strip():
        utcp["icon_url"] = str(icon_url).strip()
    normalized_tags = _normalize_tags(tags)
    if normalized_tags:
        utcp["tags"] = normalized_tags

    if provider_type == "native":
        if str(provider_config.get("python_code", "")).strip():
            utcp["tool_provider"] = {
                "provider_type": "native",
                "implementation": {
                    "type": "python",
                    "code": provider_config["python_code"],
                },
            }
            return utcp

        native_provider = {"provider_type": "native"}
        for key in ("handler", "module", "function", "implementation", "config"):
            if provider_config.get(key) is not None:
                native_provider[key] = provider_config.get(key)

        if len(native_provider) <= 1:
            raise ValueError("native provider requires python_code or one of handler/module+function/implementation")

        utcp["tool_provider"] = native_provider
        return utcp

    if provider_type == "http":
        method = provider_config["method"]
        utcp["tool_provider"] = {
            "provider_type": "http",
            "url_template": provider_config["url_template"],
            "method": method,
            "http_method": method,
            "timeout": provider_config.get("timeout", 30),
        }
        if provider_config.get("headers"):
            utcp["tool_provider"]["headers"] = provider_config["headers"]
        if provider_config.get("body_template") is not None:
            utcp["tool_provider"]["body_template"] = provider_config["body_template"]
        if provider_config.get("query") is not None:
            utcp["tool_provider"]["query"] = provider_config["query"]
        if provider_config.get("body_preprocessor") is not None:
            utcp["tool_provider"]["body_preprocessor"] = provider_config["body_preprocessor"]
        if provider_config.get("async_operation") is not None:
            utcp["tool_provider"]["async_operation"] = provider_config["async_operation"]
        if provider_config.get("post_processor") is not None:
            utcp["post_processor"] = provider_config["post_processor"]
        return utcp

    if provider_type == "llm":
        utcp["tool_provider"] = {
            "provider_type": "llm",
            "model": provider_config["model"],
            "system_prompt": provider_config["system_prompt"],
            "temperature": provider_config["temperature"],
        }
        if provider_config.get("max_tokens") is not None:
            utcp["tool_provider"]["max_tokens"] = provider_config["max_tokens"]
        return utcp

    generic_provider = {"provider_type": provider_type}
    for key, value in provider_config.items():
        if key == "provider_type":
            continue
        generic_provider[key] = value
    utcp["tool_provider"] = generic_provider
    return utcp


def _extract_existing_provider_fields(definition: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    provider = definition.get("tool_provider", {}) if isinstance(definition, dict) else {}
    if not isinstance(provider, dict):
        provider = {}
    provider_type = normalize_provider_type(str(provider.get("provider_type", "native")).strip().lower()) or "native"
    return provider_type, provider


def _extract_native_code(provider: dict[str, Any]) -> str:
    implementation = provider.get("implementation", {})
    if isinstance(implementation, dict):
        return str(implementation.get("code", "") or "")
    return ""


def _merge_provider_config_for_update(
    *,
    provider_type: str,
    params: dict[str, Any],
    provider: dict[str, Any],
    inputs_schema: dict[str, Any],
    definition: dict[str, Any],
    native_validation_profile: str = _NATIVE_VALIDATION_OPEN,
) -> dict[str, Any]:
    if provider_type == "native":
        python_code = str(params.get("python_code", "")) if "python_code" in params else _extract_native_code(provider)
        if python_code.strip():
            compiled_code = _compile_native_python_code(
                python_code,
                validation_profile=native_validation_profile,
            )
            return {"python_code": compiled_code}

        merged_provider = _build_provider_payload(
            provider_type="native",
            params=params,
            base_provider=provider,
        )
        merged_provider.pop("provider_type", None)
        if not merged_provider:
            raise ValueError("native provider requires python_code or one of handler/module+function/implementation")
        return merged_provider

    if provider_type == "http":
        provider_config = _validate_http_provider(
            provider_config={
                "url_template": params.get("url_template", provider.get("url_template") or provider.get("url")),
                "method": params.get("method", provider.get("method") or provider.get("http_method") or "GET"),
                "headers": params.get("headers", provider.get("headers", {})),
                "body_template": params.get("body_template", provider.get("body_template")),
                "query": params.get("query", params.get("query_params", provider.get("query", provider.get("query_params")))),
                "timeout": params.get("timeout", provider.get("timeout", 30)),
                "post_processor": params.get("post_processor", definition.get("post_processor")),
                "body_preprocessor": params.get("body_preprocessor", provider.get("body_preprocessor")),
                "async_operation": params.get("async_operation", provider.get("async_operation")),
            },
            inputs_schema=inputs_schema,
        )
        return provider_config

    if provider_type == "llm":
        provider_config = _validate_llm_provider(
            {
                "model": params.get("model", provider.get("model")),
                "system_prompt": params.get("system_prompt", provider.get("system_prompt")),
                "temperature": params.get("temperature", provider.get("temperature", 0.7)),
                "max_tokens": params.get("max_tokens", provider.get("max_tokens")),
            }
        )
        return provider_config

    merged_provider = _build_provider_payload(
        provider_type=provider_type,
        params=params,
        base_provider=provider,
    )
    merged_provider.pop("provider_type", None)
    return merged_provider


@toolsmith_public_handler(default_error_code=TS_INTERNAL_ERROR)
async def create_user_tool(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    params = dict(params or {})
    if normalize_provider_type(params.get("provider_type")) in {"native", "python"} or not str(
        params.get("provider_type", "")
    ).strip():
        params = _hydrate_native_params_from_decorator(params)

    tool_name = str(params.get("tool_name", "")).strip()
    description = str(params.get("description", "")).strip()
    provider_type, provider_error = _normalize_provider_type_or_error(params.get("provider_type", "native"))
    category = str(params.get("category", "generated")).strip() or "generated"
    display_name = str(params.get("display_name", "")).strip() or tool_name

    if not tool_name:
        return {"error": "tool_name is required", "error_code": TS_VALIDATION_FAILED}
    if not description:
        return {"error": "description is required", "error_code": TS_VALIDATION_FAILED}
    if provider_error or not provider_type:
        return {"error": provider_error or "provider_type is required", "error_code": TS_VALIDATION_FAILED}
    try:
        native_validation_profile = _resolve_native_validation_profile(params.get("native_validation_profile"))
    except ValueError as exc:
        return {"error": str(exc), "error_code": TS_VALIDATION_FAILED}

    try:
        inputs_schema = _normalize_schema(params.get("inputs_schema"), field_name="inputs_schema")
        outputs_schema = _normalize_schema(params.get("outputs_schema"), field_name="outputs_schema") if "outputs_schema" in params else None
    except ValueError as exc:
        return {"error": str(exc), "error_code": TS_VALIDATION_FAILED}

    provider_config: dict[str, Any]
    try:
        if provider_type == "native":
            python_code = str(params.get("python_code", ""))
            if python_code.strip():
                compiled_code = _compile_native_python_code(
                    python_code,
                    validation_profile=native_validation_profile,
                )
                provider_config = {"python_code": compiled_code}
            else:
                native_payload = _build_provider_payload(provider_type="native", params=params)
                native_payload.pop("provider_type", None)
                if not native_payload:
                    raise ValueError(
                        "native provider requires python_code or one of handler/module+function/implementation/tool_provider"
                    )
                provider_config = native_payload
        elif provider_type == "http":
            provider_config = _validate_http_provider(
                provider_config={
                    "url_template": params.get("url_template"),
                    "method": params.get("method", "GET"),
                    "headers": params.get("headers", {}),
                    "body_template": params.get("body_template"),
                    "query": params.get("query", params.get("query_params")),
                    "timeout": params.get("timeout", 30),
                    "post_processor": params.get("post_processor"),
                    "body_preprocessor": params.get("body_preprocessor"),
                    "async_operation": params.get("async_operation"),
                },
                inputs_schema=inputs_schema,
            )
        elif provider_type == "llm":
            provider_config = _validate_llm_provider(
                {
                    "model": params.get("model", "gpt-4o-mini"),
                    "system_prompt": params.get("system_prompt"),
                    "temperature": params.get("temperature", 0.7),
                    "max_tokens": params.get("max_tokens"),
                }
            )
        else:
            generic_payload = _build_provider_payload(provider_type=provider_type, params=params)
            generic_payload.pop("provider_type", None)
            provider_config = generic_payload
    except ValueError as exc:
        return {"error": str(exc), "error_code": TS_VALIDATION_FAILED}

    env_keys = _normalize_env_keys(
        declared_env_keys=params.get("env_keys"),
        provider_config=provider_config,
        inputs_schema=inputs_schema,
        outputs_schema=outputs_schema,
    )

    context = get_context_with_fallback(context)
    db = context.get("db")
    user_id = context.get("user_id")

    if not db:
        return {"error": "Database session not available", "error_code": TS_DB_UNAVAILABLE}
    if not user_id:
        return {"error": "user_id not available in context", "error_code": TS_VALIDATION_FAILED}

    if isinstance(user_id, str):
        try:
            user_id = UUID(user_id)
        except ValueError:
            return {"error": f"Invalid user_id format: {user_id}", "error_code": TS_VALIDATION_FAILED}

    if provider_type == "cli":
        cli_ok, cli_error, install_guide = _validate_cli_command_availability(provider_config)
        if not cli_ok:
            return {
                "error": cli_error,
                "error_code": TS_VALIDATION_FAILED,
                "install_guide": install_guide,
            }

    try:
        utcp_definition = _build_utcp_definition(
            tool_name=tool_name,
            description=description,
            display_name=display_name,
            category=category,
            version=str(params.get("version", "")).strip() or "1.0.0",
            inputs_schema=inputs_schema,
            provider_type=provider_type,
            provider_config=provider_config,
            outputs_schema=outputs_schema,
            env_keys=env_keys,
            metadata=_safe_dict(params.get("metadata")),
            icon_url=str(params.get("icon_url", "")).strip() or None,
            tags=_normalize_tags(params.get("tags")),
        )

        from kait_os_main.crud.user import create_user_tool as crud_create_tool
        from kait_os_main.crud.user import get_user_tool_by_name
        from kait_os_main.schemas.user_tools import UserToolCreate

        existing = await get_user_tool_by_name(db, user_id, tool_name)
        if existing:
            return {
                "error": f"Tool '{tool_name}' already exists",
                "error_code": TS_TOOL_ALREADY_EXISTS,
                "tool_name": tool_name,
                "tool_id": str(existing.tool_id),
            }

        tool_data = UserToolCreate(
            name=tool_name,
            display_name=display_name,
            description=description,
            category=category,
            definition=utcp_definition,
            tags=["generated", f"provider:{provider_type}"],
        )

        new_tool = await crud_create_tool(db, user_id, tool_data)
        created_tool_id = str(new_tool.tool_id)
        await db.commit()
        _sync_request_manual_snapshot(utcp_definition)

        try:
            from kait_os_main.tools.lazy_tool_registry import lazy_registry

            lazy_registry.reload_all()
        except Exception as reload_error:
            logger.warning(f"[Toolsmith] Registry reload warning: {reload_error}")

        return {
            "tool_name": tool_name,
            "display_name": display_name,
            "tool_id": created_tool_id,
            "provider_type": provider_type,
            "required_env_keys": env_keys,
            "message": f"Tool '{tool_name}' created successfully",
        }

    except ValueError as exc:
        return {"error": str(exc), "error_code": TS_VALIDATION_FAILED}
    except Exception as exc:
        logger.error(f"[Toolsmith] Failed to create tool: {exc}", exc_info=True)
        return {"error": "Failed to create tool due to internal error", "error_code": TS_INTERNAL_ERROR}


@toolsmith_public_handler(default_error_code=TS_INTERNAL_ERROR)
async def delete_user_tool(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    params = dict(params or {})
    context = get_context_with_fallback(context)
    _config, policy_error = await enforce_tool_manager_action_policy(
        action="delete",
        params=params,
        context=context,
        tool_name="delete_user_tool",
    )
    if policy_error is not None:
        return policy_error

    tool_name = str(params.get("tool_name", "")).strip()
    tool_id = params.get("tool_id")

    if bool(tool_name) == bool(tool_id):
        return {
            "error": "exactly one of tool_name or tool_id is required",
            "error_code": TS_VALIDATION_FAILED,
            "error_detail": {
                "field": "tool_name|tool_id",
                "expected": "exactly one non-empty string",
                "received": {"tool_name": tool_name or None, "tool_id": str(tool_id) if tool_id else None},
                "hint": "Provide tool_name or tool_id, not both.",
            },
        }

    db = context.get("db")
    user_id = context.get("user_id")

    if not db:
        return {"error": "Database session not available", "error_code": TS_DB_UNAVAILABLE}
    if not user_id:
        return {"error": "user_id not available in context", "error_code": TS_VALIDATION_FAILED}

    if isinstance(user_id, str):
        try:
            user_id = UUID(user_id)
        except ValueError:
            return {"error": f"Invalid user_id format: {user_id}", "error_code": TS_VALIDATION_FAILED}

    try:
        from kait_os_main.crud.user import delete_user_tool as crud_delete
        from kait_os_main.crud.user import get_user_tool, get_user_tool_by_name

        target_tool = None
        if tool_name:
            target_tool = await get_user_tool_by_name(db, user_id, tool_name)
        elif tool_id:
            resolved_tool_id = tool_id
            if isinstance(resolved_tool_id, str):
                resolved_tool_id = UUID(resolved_tool_id)
            target_tool = await get_user_tool(db, user_id, resolved_tool_id)

        if not target_tool:
            return {"error": f"Tool '{tool_name or tool_id}' not found", "error_code": TS_TOOL_NOT_FOUND}

        deleted_tool_name = str(target_tool.name)
        deleted_tool_id = target_tool.tool_id
        deleted = await crud_delete(db, user_id, deleted_tool_id)
        if not deleted:
            return {"error": "Failed to delete tool", "error_code": TS_INTERNAL_ERROR}

        await db.commit()
        return {"tool_name": deleted_tool_name, "message": f"Tool '{deleted_tool_name}' deleted successfully"}
    except ValueError as exc:
        return {"error": str(exc), "error_code": TS_VALIDATION_FAILED}
    except Exception as exc:
        logger.error(f"[Toolsmith] Failed to delete user tool: {exc}", exc_info=True)
        return {"error": "Failed to delete tool due to internal error", "error_code": TS_INTERNAL_ERROR}


@toolsmith_public_handler(default_error_code=TS_INTERNAL_ERROR)
async def update_user_tool(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    tool_name = str(params.get("tool_name", "")).strip()
    if not tool_name:
        return {"error": "tool_name is required", "error_code": TS_VALIDATION_FAILED}
    try:
        native_validation_profile = _resolve_native_validation_profile(params.get("native_validation_profile"))
    except ValueError as exc:
        return {"error": str(exc), "error_code": TS_VALIDATION_FAILED}

    context = get_context_with_fallback(context)
    db = context.get("db")
    user_id = context.get("user_id")

    if not db:
        return {"error": "Database session not available", "error_code": TS_DB_UNAVAILABLE}
    if not user_id:
        return {"error": "user_id not available in context", "error_code": TS_VALIDATION_FAILED}

    if isinstance(user_id, str):
        try:
            user_id = UUID(user_id)
        except ValueError:
            return {"error": f"Invalid user_id format: {user_id}", "error_code": TS_VALIDATION_FAILED}

    try:
        from kait_os_main.crud.user import get_user_tool_by_name
        from kait_os_main.crud.user import update_user_tool as crud_update
        from kait_os_main.schemas.user_tools import UserToolUpdate

        tool = await get_user_tool_by_name(db, user_id, tool_name)
        if not tool:
            return {"error": f"Tool '{tool_name}' not found", "error_code": TS_TOOL_NOT_FOUND}

        update_data: dict[str, Any] = {}
        if "description" in params:
            update_data["description"] = params["description"]
        if "is_active" in params:
            update_data["is_active"] = bool(params["is_active"])

        definition = dict(tool.definition or {})
        resolved_display_name = str(
            params.get(
                "display_name",
                definition.get("display_name") or getattr(tool, "display_name", None) or tool_name,
            )
        ).strip() or tool_name
        if "display_name" in params or (
            any(key in params for key in _DEFINITION_PATCH_KEYS)
            and str(getattr(tool, "display_name", "") or "").strip() != resolved_display_name
        ):
            update_data["display_name"] = resolved_display_name

        should_patch_definition = any(key in params for key in _DEFINITION_PATCH_KEYS) or bool(
            _extract_provider_overrides(params)
        )

        if should_patch_definition:
            base_inputs_schema = definition.get("inputs")
            base_outputs_schema = definition.get("outputs")
            try:
                inputs_schema = (
                    _normalize_schema(params.get("inputs_schema"), field_name="inputs_schema")
                    if "inputs_schema" in params
                    else _normalize_schema(base_inputs_schema, field_name="inputs_schema")
                )
                outputs_schema = (
                    _normalize_schema(params.get("outputs_schema"), field_name="outputs_schema")
                    if "outputs_schema" in params
                    else _normalize_schema(base_outputs_schema, field_name="outputs_schema")
                )
            except ValueError as exc:
                return {"error": str(exc), "error_code": TS_VALIDATION_FAILED}

            current_provider_type, provider = _extract_existing_provider_fields(definition)
            provider_type, provider_error = _normalize_provider_type_or_error(params.get("provider_type", current_provider_type))
            if provider_error or not provider_type:
                return {"error": provider_error or "provider_type is required", "error_code": TS_VALIDATION_FAILED}
            try:
                provider_config = _merge_provider_config_for_update(
                    provider_type=provider_type,
                    params=params,
                    provider=provider,
                    inputs_schema=inputs_schema,
                    definition=definition,
                    native_validation_profile=native_validation_profile,
                )
            except ValueError as exc:
                return {"error": str(exc), "error_code": TS_VALIDATION_FAILED}

            if provider_type == "cli":
                cli_ok, cli_error, install_guide = _validate_cli_command_availability(provider_config)
                if not cli_ok:
                    return {
                        "error": cli_error,
                        "error_code": TS_VALIDATION_FAILED,
                        "install_guide": install_guide,
                    }

            env_keys_source = params.get("env_keys") if "env_keys" in params else definition.get("env_keys")
            env_keys = _normalize_env_keys(
                declared_env_keys=env_keys_source,
                provider_config=provider_config,
                inputs_schema=inputs_schema,
                outputs_schema=outputs_schema,
            )

            description_for_definition = str(
                params.get("description", tool.description or definition.get("description") or tool_name)
            ).strip()
            if not description_for_definition:
                description_for_definition = tool_name

            rebuilt_definition = _build_utcp_definition(
                tool_name=tool_name,
                description=description_for_definition,
                display_name=resolved_display_name,
                category=str(params.get("category", definition.get("category") or tool.category or "generated")).strip()
                or "generated",
                version=str(params.get("version", definition.get("version") or "1.0.0")).strip() or "1.0.0",
                inputs_schema=inputs_schema,
                provider_type=provider_type,
                provider_config=provider_config,
                outputs_schema=outputs_schema,
                env_keys=env_keys,
                metadata=_safe_dict(params.get("metadata")) if "metadata" in params else _safe_dict(definition.get("metadata")),
                icon_url=str(params.get("icon_url", definition.get("icon_url") or "")).strip() or None,
                tags=_normalize_tags(params.get("tags")) if "tags" in params else _normalize_tags(definition.get("tags")),
            )
            for key in ("display_name", "version", "metadata", "examples", "icon_url", "tags"):
                if key in definition and key not in rebuilt_definition:
                    rebuilt_definition[key] = definition[key]

            if rebuilt_definition != (tool.definition or {}):
                update_data["definition"] = rebuilt_definition

        if not update_data:
            return toolsmith_noop_envelope(
                message="No changes to apply",
                data={
                    "tool_name": tool_name,
                    "result_code": TS_NO_OP,
                },
            )

        updated_tool = await crud_update(db, user_id, tool.tool_id, UserToolUpdate(**update_data))
        if not updated_tool:
            return {"error": "Failed to update tool", "error_code": TS_INTERNAL_ERROR}

        await db.commit()
        if isinstance(update_data.get("definition"), dict):
            _sync_request_manual_snapshot(update_data["definition"])
            try:
                from kait_os_main.tools.lazy_tool_registry import lazy_registry

                lazy_registry.reload_all()
            except Exception as reload_error:
                logger.warning(f"[Toolsmith] Registry reload warning: {reload_error}")
        return {
            "tool_name": tool_name,
            "display_name": resolved_display_name,
            "message": f"Tool '{tool_name}' updated successfully",
        }
    except ValueError as exc:
        return {"error": str(exc), "error_code": TS_VALIDATION_FAILED}
    except Exception as exc:
        logger.error(f"[Toolsmith] Failed to update user tool: {exc}", exc_info=True)
        return {"error": "Failed to update tool due to internal error", "error_code": TS_INTERNAL_ERROR}


__all__ = ["create_user_tool", "delete_user_tool", "update_user_tool"]
