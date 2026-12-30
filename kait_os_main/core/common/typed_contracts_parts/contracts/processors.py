from __future__ import annotations

from typing import Any, NotRequired, TypedDict, Union


class ProcessorConfigBase(TypedDict, total=False):
    """Base processor configuration - common fields for all processor types."""

    name: str  # Processor name
    processor_type: str  # llm, utcp, chain, plugin-defined
    description: str


class PromptVariablesConfig(TypedDict, total=False):
    enabled: bool
    disabled: list[str]


class LLMProcessorConfig(ProcessorConfigBase):
    """LLM processor configuration."""

    model: str  # gpt-4, claude-3, etc.
    temperature: NotRequired[float]
    max_tokens: NotRequired[int]
    system_prompt: NotRequired[str]
    prompt_variables: NotRequired[PromptVariablesConfig]

    # Tool configuration
    tools: NotRequired[list[str]]
    allowed_tools: NotRequired[list[str]]  # Legacy alias (prefer tools)
    enable_tool_recursion: NotRequired[bool]
    max_iterations: NotRequired[int]

    # Context configuration
    perception_pipeline: NotRequired[list[str]]  # Context filter UUIDs
    perception_config: NotRequired[dict[str, Any]]

    # Structured output
    structured_output: NotRequired[dict[str, Any]]
    response_format: NotRequired[str]


class UTCPProcessorConfig(ProcessorConfigBase):
    """UTCP (Tool) processor configuration."""

    tool_name: NotRequired[str]  # UTCP tool to execute
    tool_args: NotRequired[dict[str, Any]]  # Static arguments
    timeout: NotRequired[int]


class ChainProcessorConfig(ProcessorConfigBase):
    """Chain processor configuration."""

    chain_type: NotRequired[str]  # sequential, parallel
    processors: NotRequired[list[str]]  # Processor IDs in chain


ProcessorConfig = Union[
    LLMProcessorConfig,
    UTCPProcessorConfig,
    ChainProcessorConfig,
    ProcessorConfigBase,
]


__all__ = [
    "ProcessorConfigBase",
    "LLMProcessorConfig",
    "UTCPProcessorConfig",
    "ChainProcessorConfig",
    "ProcessorConfig",
]
