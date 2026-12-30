"""
Processor Configuration Models - Type-Safe Config Validation.

공개 Facade 모듈입니다.
기존 import 경로(`kait_os_main.core.execution.processor_configs`)를 유지하면서
구현은 `processor_configs_parts` 하위 모듈로 분리했습니다.
"""

from __future__ import annotations

from .processor_configs_parts.builders.factory import parse_processor_config, validate_processor_config
from .processor_configs_parts.contracts.config_models import (
    BaseProcessorConfig,
    ChainProcessorConfig,
    LLMProcessorConfig,
    LLMProviderConfig,
    UTCPProcessorConfig,
)
from .processor_configs_parts.contracts.system_one import SystemOneProcessorConfig
from .processor_configs_parts.contracts.claude_harness import ClaudeHarnessProcessorConfig
from .processor_configs_parts.contracts.codex_harness import CodexHarnessProcessorConfig
from kait_os_main.core.skills.contracts import ProcessorSkillProfile
from .processor_configs_parts.contracts.runtime_models import (
    ExecutionContextData,
    GraphNodeData,
    HITLConfig,
    MergeConfig,
    ProcessorInputData,
    ProcessorResultData,
    ProcessorRuntimeContext,
    SSEEventData,
)
from .processor_configs_parts.converters.conversion import (
    ensure_node_data,
    ensure_processor_context,
    ensure_processor_input,
    ensure_processor_result,
)
from .processor_configs_parts.types.type_aliases import (
    NodeDataType,
    ProcessorContextType,
    ProcessorInputType,
    ProcessorResultType,
)

__all__ = [
    "BaseProcessorConfig",
    "LLMProviderConfig",
    "LLMProcessorConfig",
    "UTCPProcessorConfig",
    "ChainProcessorConfig",
    "SystemOneProcessorConfig",
    "ClaudeHarnessProcessorConfig",
    "CodexHarnessProcessorConfig",
    "ProcessorSkillProfile",
    "MergeConfig",
    "HITLConfig",
    "ExecutionContextData",
    "ProcessorInputData",
    "ProcessorRuntimeContext",
    "ProcessorResultData",
    "GraphNodeData",
    "SSEEventData",
    "ProcessorInputType",
    "ProcessorContextType",
    "ProcessorResultType",
    "NodeDataType",
    "ensure_processor_input",
    "ensure_processor_context",
    "ensure_processor_result",
    "ensure_node_data",
    "parse_processor_config",
    "validate_processor_config",
]
