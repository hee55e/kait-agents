"""Lightweight package facade for legacy ``kait_os_main.core.common`` exports."""

from __future__ import annotations

from importlib import import_module
from typing import Any

__all__ = [
    "RegistryBase",
    # Node contracts
    "NodeDataBase",
    "LLMNodeData",
    "ToolNodeData",
    "ProcessorNodeData",
    "NodeData",
    # Processor contracts
    "ProcessorConfigBase",
    "LLMProcessorConfig",
    "ProcessorConfig",
    # Execution contracts
    "ExecutionLogEntry",
    "ProcessorMetadata",
    "ToolExecutionResult",
    # Edge contracts
    "EdgeDataBase",
    "EdgeData",
    # Expression resolver
    "ExpressionResolverContext",
    # Output segment
    "OutputSegmentDict",
]

_LAZY_EXPORT_MODULES = {
    "RegistryBase": ".registry_base",
    "NodeDataBase": ".typed_contracts",
    "LLMNodeData": ".typed_contracts",
    "ToolNodeData": ".typed_contracts",
    "ProcessorNodeData": ".typed_contracts",
    "NodeData": ".typed_contracts",
    "ProcessorConfigBase": ".typed_contracts",
    "LLMProcessorConfig": ".typed_contracts",
    "ProcessorConfig": ".typed_contracts",
    "ExecutionLogEntry": ".typed_contracts",
    "ProcessorMetadata": ".typed_contracts",
    "ToolExecutionResult": ".typed_contracts",
    "EdgeDataBase": ".typed_contracts",
    "EdgeData": ".typed_contracts",
    "ExpressionResolverContext": ".typed_contracts",
    "OutputSegmentDict": ".typed_contracts",
}


def __getattr__(name: str) -> Any:
    module_name = _LAZY_EXPORT_MODULES.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    module = import_module(module_name, __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
