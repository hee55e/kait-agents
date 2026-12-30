"""
Type aliases for gradual migration (Dict -> Pydantic).
"""

from __future__ import annotations

from typing import Any, Union

from ..contracts.runtime_models import GraphNodeData, ProcessorInputData, ProcessorResultData, ProcessorRuntimeContext

# Use these for gradual migration from Dict[str, Any]
ProcessorInputType = Union[ProcessorInputData, dict[str, Any]]
ProcessorContextType = Union[ProcessorRuntimeContext, dict[str, Any]]
ProcessorResultType = Union[ProcessorResultData, dict[str, Any]]
NodeDataType = Union[GraphNodeData, dict[str, Any]]
