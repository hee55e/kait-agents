"""LLM node config normalization and validation helpers."""

from __future__ import annotations

import copy
import logging
from typing import Any

from pydantic import ValidationError

from kait_os_main.core.common.utils.expression_resolver import ExpressionResolver

logger = logging.getLogger(__name__)

_PROMPT_ALIASES: dict[str, list[str]] = {
    "user_prompt": ["user_prompt", "userPrompt"],
    "input_template": ["input_template", "inputTemplate"],
    "system_prompt": ["system_prompt", "systemPrompt"],
}

_INT_FIELDS = (
    "max_tokens",
    "max_iterations",
    "thinking_budget_tokens",
    "context_window",
    "input_token_limit",
    "max_input_tokens",
)
_FLOAT_FIELDS = ("temperature", "top_p")


def _get_prompt_value(container: Any, key: str) -> str | None:
    if not isinstance(container, dict):
        return None
    aliases = _PROMPT_ALIASES.get(key, [key])
    for alias in aliases:
        value = container.get(alias)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _merge_missing(target: dict[str, Any], source: Any) -> None:
    if not isinstance(source, dict):
        return
    for key, value in source.items():
        if value is None:
            continue
        if key not in target:
            target[key] = value
            continue
        existing = target.get(key)
        if existing is None:
            target[key] = value
            continue
        if isinstance(existing, str) and not existing.strip():
            target[key] = value


def _extract_base_llm_config(node_data: dict[str, Any]) -> dict[str, Any]:
    llm_config = node_data.get("llm_config") or node_data.get("llmConfig") or {}
    if llm_config:
        return llm_config

    config = node_data.get("config") or {}
    model = node_data.get("model") or node_data.get("model_name") or config.get("model") or config.get("model_name")
    provider = node_data.get("provider") or config.get("provider")

    if model or provider:
        return {**config, "model": model, "provider": provider}
    if config:
        return config
    return {}


def _merge_prompt_fields(node_data: dict[str, Any], llm_config: dict[str, Any]) -> None:
    node_config = node_data.get("config") if isinstance(node_data.get("config"), dict) else {}
    node_data_inner = node_data.get("data", {}) if isinstance(node_data.get("data"), dict) else {}
    data_config = node_data_inner.get("config") if isinstance(node_data_inner.get("config"), dict) else {}

    for prompt_key in _PROMPT_ALIASES:
        if llm_config.get(prompt_key):
            continue
        for container in (node_data, node_config, node_data_inner, data_config):
            value = _get_prompt_value(container, prompt_key)
            if value:
                llm_config[prompt_key] = value
                break


def _merge_non_prompt_fields(node_data: dict[str, Any], llm_config: dict[str, Any]) -> None:
    node_config = node_data.get("config") if isinstance(node_data.get("config"), dict) else {}
    _merge_missing(llm_config, node_config)

    node_data_inner = node_data.get("data", {})
    if isinstance(node_data_inner, dict):
        data_config = node_data_inner.get("config") if isinstance(node_data_inner.get("config"), dict) else {}
        _merge_missing(llm_config, data_config)


def _infer_provider_from_model(model: str) -> str | None:
    model_lower = model.lower()
    if "gpt" in model_lower or "o1" in model_lower:
        return "openai"
    if "claude" in model_lower:
        return "anthropic"
    if "gemini" in model_lower:
        return "google"
    return None


def _validate_with_schema(llm_config: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    from kait_os_main.core.orchestration.graph.nodes.validation import format_validation_errors
    from kait_os_main.schemas.node_configs import LLMNodeConfig

    try:
        validated = LLMNodeConfig(**llm_config)
    except ValidationError as e:
        return None, f"LLM 노드 설정 오류: {format_validation_errors(e)}"

    if not validated.model and not validated.provider:
        return None, "LLM 노드에 model 또는 provider가 필요합니다"

    if validated.model and not validated.provider:
        inferred = _infer_provider_from_model(validated.model)
        if not inferred:
            return None, f"model '{validated.model}'에 대한 provider를 자동 추론할 수 없습니다. provider를 명시해주세요."
        llm_config["provider"] = inferred

    llm_config.update(validated.model_dump(exclude_none=True))
    return llm_config, None


def validate_llm_node_config(node_data: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Normalize and validate raw llm node configuration."""
    llm_config = _extract_base_llm_config(node_data)
    if not llm_config:
        return None, "LLM 노드에 llm_config 또는 model+provider가 필요합니다"

    _merge_non_prompt_fields(node_data, llm_config)
    _merge_prompt_fields(node_data, llm_config)

    logger.debug(
        "[LLMNode] CONFIG TRACE - node_data.keys=%s, llm_config.keys=%s",
        list(node_data.keys()),
        list(llm_config.keys()),
    )
    return _validate_with_schema(llm_config)


def _coerce_numeric_fields(llm_config: dict[str, Any]) -> None:
    for key in _INT_FIELDS:
        value = llm_config.get(key)
        if isinstance(value, str) and value.isdigit():
            llm_config[key] = int(value)

    for key in _FLOAT_FIELDS:
        value = llm_config.get(key)
        if isinstance(value, str):
            try:
                llm_config[key] = float(value)
            except ValueError:
                continue


def resolve_llm_config_expressions(
    llm_config: dict[str, Any],
    resolver_context: dict[str, Any],
) -> dict[str, Any]:
    """Resolve non-prompt expressions and cast numeric fields."""
    resolved = copy.deepcopy(llm_config)
    resolved = ExpressionResolver.resolve(resolved, resolver_context)

    # Prompts are resolved later by prompt template substitution.
    for key in _PROMPT_ALIASES:
        if key in llm_config:
            resolved[key] = llm_config[key]

    _coerce_numeric_fields(resolved)
    return resolved

