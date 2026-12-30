"""
Factory functions for processor config parsing/validation.
"""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.enums import ProcessorType
from kait_os_main.core.execution.processor_type_normalizer import normalize_processor_type

from ..contracts.config_models import (
    BaseProcessorConfig,
    ChainProcessorConfig,
    LLMProcessorConfig,
    UTCPProcessorConfig,
)

from ..contracts.system_one import SystemOneProcessorConfig
from ..contracts.claude_harness import ClaudeHarnessProcessorConfig
from ..contracts.codex_harness import CodexHarnessProcessorConfig

PROCESSOR_CONFIG_CLASSES: dict[str, type[BaseProcessorConfig]] = {
    ProcessorType.LLM.value: LLMProcessorConfig,
    ProcessorType.UTCP.value: UTCPProcessorConfig,
    ProcessorType.CHAIN.value: ChainProcessorConfig,
    ProcessorType.SYSTEM_ONE.value: SystemOneProcessorConfig,
    ProcessorType.CLAUDE_HARNESS.value: ClaudeHarnessProcessorConfig,
    ProcessorType.CODEX_HARNESS.value: CodexHarnessProcessorConfig,
}


def parse_processor_config(processor_type: str | ProcessorType, config: dict[str, Any]) -> BaseProcessorConfig:
    """
    processor_type에 따라 적절한 Config 모델로 파싱.

    DSL 준비: ProcessorType Enum과 문자열 모두 허용

    Args:
        processor_type: 프로세서 타입 (Enum 또는 문자열)
        config: raw config dict

    Returns:
        해당 타입의 Pydantic 모델 인스턴스
    """
    ptype = normalize_processor_type(processor_type)
    config_class = PROCESSOR_CONFIG_CLASSES.get(ptype)
    if config_class is None:
        raise ValueError(f"Unknown processor_type: {ptype or '<empty>'}")
    return config_class(**config)


def validate_processor_config(processor_type: str | ProcessorType, config: dict[str, Any]) -> tuple[bool, str | None]:
    """
    프로세서 설정 유효성 검증.

    DSL 준비: ProcessorType Enum과 문자열 모두 허용

    Args:
        processor_type: 프로세서 타입 (Enum 또는 문자열)
        config: 검증할 설정

    Returns:
        (is_valid, error_message) 튜플
    """
    try:
        parse_processor_config(processor_type, config)
        return True, None
    except Exception as exc:
        return False, str(exc)
