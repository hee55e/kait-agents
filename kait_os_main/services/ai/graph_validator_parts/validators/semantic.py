"""Semantic graph validator."""

from __future__ import annotations

import logging
import re
from typing import Any
from uuid import UUID

from ..contracts.types import ValidationIssue, ValidationResult, ValidationSeverity

logger = logging.getLogger(__name__)


class SemanticValidator:
    """그래프 의미적 유효성 검증."""

    VALID_PROVIDERS = {"openai", "anthropic", "google", "vertex", "custom"}
    EXPR_PATTERN = re.compile(r"\$\{([^}]+)\}")
    VALID_EXPR_PREFIXES = {"input", "user_input", "nodes", "env"}

    def __init__(self, db=None):
        self.db = db

    async def validate(self, pipeline: dict) -> ValidationResult:
        """전체 의미적 검증."""
        issues: list[ValidationIssue] = []

        if self.db:
            issues.extend(await self._validate_tools(pipeline))
        if self.db:
            issues.extend(await self._validate_processors(pipeline))

        issues.extend(self._validate_expressions(pipeline))
        issues.extend(self._validate_llm_configs(pipeline))

        is_valid = not any(i.severity == ValidationSeverity.ERROR for i in issues)
        return ValidationResult(is_valid=is_valid, issues=issues)

    async def _validate_tools(self, pipeline: dict) -> list[ValidationIssue]:
        """도구 존재 여부 검증."""
        issues: list[ValidationIssue] = []
        nodes = pipeline.get("nodes", {})

        used_tools: set[str] = set()
        for node_data in nodes.values():
            if node_data.get("type") == "tool_node":
                tool_name = node_data.get("tool_name")
                if tool_name:
                    used_tools.add(tool_name)

        if not used_tools:
            return issues

        try:
            from kait_os_main.tools.tool_registry import get_all_tool_names

            available_tools = await get_all_tool_names(self.db)
            for tool_name in used_tools:
                if tool_name not in available_tools:
                    issues.append(
                        ValidationIssue(
                            severity=ValidationSeverity.ERROR,
                            code="TOOL_NOT_FOUND",
                            message=f"Tool '{tool_name}' not found in registry",
                            suggestion=f"Available tools include: {list(available_tools)[:5]}...",
                        )
                    )
        except ImportError:
            logger.warning("[SemanticValidator] tool_registry not available")
        except Exception as exc:
            logger.warning("[SemanticValidator] Tool validation failed: %s", exc)

        return issues

    async def _validate_processors(self, pipeline: dict) -> list[ValidationIssue]:
        """프로세서 존재 여부 검증."""
        issues: list[ValidationIssue] = []
        nodes = pipeline.get("nodes", {})

        for node_id, node_data in nodes.items():
            if node_data.get("type") != "processor":
                continue
            processor_id = node_data.get("processor_id")
            if not processor_id:
                continue

            try:
                from kait_os_main.crud.ai import crud_cognitive_architecture

                processor = await crud_cognitive_architecture.get_processor_unit(self.db, UUID(processor_id))
                if not processor:
                    issues.append(
                        ValidationIssue(
                            severity=ValidationSeverity.ERROR,
                            code="PROCESSOR_NOT_FOUND",
                            message=f"ProcessorUnit '{processor_id}' not found",
                            location=node_id,
                        )
                    )
            except Exception as exc:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.WARNING,
                        code="PROCESSOR_VALIDATION_FAILED",
                        message=f"Could not validate processor '{processor_id}': {exc}",
                        location=node_id,
                    )
                )

        return issues

    def _validate_expressions(self, pipeline: dict) -> list[ValidationIssue]:
        """${...} 표현식 유효성 검증."""
        issues: list[ValidationIssue] = []

        def check_expressions(obj: Any, path: str = "") -> None:
            if isinstance(obj, str):
                for match in self.EXPR_PATTERN.finditer(obj):
                    expr = match.group(1)
                    parts = expr.split(".")
                    if parts[0] not in self.VALID_EXPR_PREFIXES:
                        issues.append(
                            ValidationIssue(
                                severity=ValidationSeverity.WARNING,
                                code="INVALID_EXPRESSION_PREFIX",
                                message=f"Expression '${{{expr}}}' has unknown prefix '{parts[0]}'",
                                location=path,
                                suggestion=f"Valid prefixes: {self.VALID_EXPR_PREFIXES}",
                            )
                        )
            elif isinstance(obj, dict):
                for key, value in obj.items():
                    new_path = f"{path}.{key}" if path else key
                    check_expressions(value, new_path)
            elif isinstance(obj, list):
                for index, item in enumerate(obj):
                    check_expressions(item, f"{path}[{index}]")

        check_expressions(pipeline)
        return issues

    def _validate_llm_configs(self, pipeline: dict) -> list[ValidationIssue]:
        """LLM 설정 유효성 검증."""
        issues: list[ValidationIssue] = []
        nodes = pipeline.get("nodes", {})

        for node_id, node_data in nodes.items():
            if node_data.get("type") != "llm_node":
                continue
            config = node_data.get("llm_config", {})
            provider = config.get("provider")

            if provider and provider not in self.VALID_PROVIDERS:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.WARNING,
                        code="UNKNOWN_PROVIDER",
                        message=f"LLM provider '{provider}' is not a known provider",
                        location=node_id,
                        suggestion=f"Known providers: {self.VALID_PROVIDERS}",
                    )
                )

            temperature = config.get("temperature")
            if temperature is None:
                continue
            try:
                temp_val = float(temperature)
                if temp_val < 0 or temp_val > 2:
                    issues.append(
                        ValidationIssue(
                            severity=ValidationSeverity.WARNING,
                            code="INVALID_TEMPERATURE",
                            message=f"Temperature {temp_val} is outside typical range [0, 2]",
                            location=node_id,
                        )
                    )
            except (ValueError, TypeError):
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="INVALID_TEMPERATURE_TYPE",
                        message="Temperature must be a number",
                        location=node_id,
                    )
                )

        return issues


__all__ = ["SemanticValidator"]
