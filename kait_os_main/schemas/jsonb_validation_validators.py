"""JSONB validation helpers and schema migration."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.enums import ProcessorType
from kait_os_main.core.execution.processor_type_normalizer import (
    ProcessorTypeNormalizationError,
    normalize_processor_type,
)
from kait_os_main.schemas.jsonb_validation_models_pipeline import CognitivePipelineSchema
from kait_os_main.schemas.jsonb_validation_models_processors import (
    APIProcessorConfig,
    LLMProcessorConfig,
    PerceptionConfigSchema,
    ProcessorConfigBase,
    ToolProcessorConfig,
)
from kait_os_main.schemas.jsonb_validation_models_utcp import ContextFilterConfigSchema, UTCPToolDefinitionSchema


def validate_processor_config(config_dict: dict[str, Any], processor_type: str | ProcessorType) -> ProcessorConfigBase:
    """ProcessorUnit.config 검증"""
    try:
        ptype = normalize_processor_type(processor_type)
    except ProcessorTypeNormalizationError as exc:
        raise ValueError(str(exc)) from exc

    if ptype == ProcessorType.SYSTEM_ONE.value:
        from kait_os_main.core.execution.processor_configs import SystemOneProcessorConfig

        return SystemOneProcessorConfig(**config_dict)
    if ptype == ProcessorType.CLAUDE_HARNESS.value:
        from kait_os_main.core.execution.processor_configs import ClaudeHarnessProcessorConfig

        return ClaudeHarnessProcessorConfig(**config_dict)
    if ptype == ProcessorType.CODEX_HARNESS.value:
        from kait_os_main.core.execution.processor_configs import CodexHarnessProcessorConfig

        return CodexHarnessProcessorConfig(**config_dict)
    if ptype == ProcessorType.LLM.value:
        if "llm_provider" in config_dict and isinstance(config_dict["llm_provider"], dict):
            nested = config_dict.pop("llm_provider")
            config_dict.update(nested)

        if "provider" not in config_dict and "model" in config_dict:
            model = config_dict["model"]
            if "gpt" in model or "o1" in model:
                config_dict["provider"] = "openai"
            elif "claude" in model:
                config_dict["provider"] = "anthropic"
            elif "gemini" in model:
                config_dict["provider"] = "google"
            else:
                config_dict["provider"] = "custom"

        return LLMProcessorConfig(**config_dict)
    if ptype == ProcessorType.UTCP.value:
        if config_dict.get("tool_name"):
            return ToolProcessorConfig(**config_dict)
        if config_dict.get("url"):
            return APIProcessorConfig(**config_dict)
        return ProcessorConfigBase(**config_dict)
    return ProcessorConfigBase(**config_dict)


def validate_cognitive_pipeline(pipeline_dict: dict[str, Any]) -> CognitivePipelineSchema:
    """AIInstance.cognitive_pipeline 검증"""
    return CognitivePipelineSchema(**pipeline_dict)


def validate_utcp_tool(definition_dict: dict[str, Any]) -> UTCPToolDefinitionSchema:
    """UserTool.definition 검증"""
    return UTCPToolDefinitionSchema(**definition_dict)


def validate_perception_config(config_dict: dict[str, Any]) -> PerceptionConfigSchema:
    """ProcessorUnit.perception_config 검증"""
    return PerceptionConfigSchema(**config_dict)


def validate_context_filter_config(config_dict: dict[str, Any]) -> ContextFilterConfigSchema:
    """ContextFilter.config 검증"""
    return ContextFilterConfigSchema(**config_dict)


class SchemaVersionMigrator:
    """스키마 버전 마이그레이션"""

    @staticmethod
    def migrate_processor_config(config_dict: dict[str, Any], from_version: str, to_version: str) -> dict[str, Any]:
        if from_version == "1.0" and to_version == "1.1":
            config_dict["schema_version"] = "1.1"
            if "new_field" not in config_dict:
                config_dict["new_field"] = "default_value"

        return config_dict

    @staticmethod
    def migrate_cognitive_pipeline(pipeline_dict: dict[str, Any], from_version: str, to_version: str) -> dict[str, Any]:
        if from_version == "1.0" and to_version == "1.1":
            pipeline_dict["schema_version"] = "1.1"

        return pipeline_dict


__all__ = [
    "validate_processor_config",
    "validate_cognitive_pipeline",
    "validate_utcp_tool",
    "validate_perception_config",
    "validate_context_filter_config",
    "SchemaVersionMigrator",
]
