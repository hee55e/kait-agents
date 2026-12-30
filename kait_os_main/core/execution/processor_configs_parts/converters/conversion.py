"""
Conversion helpers between deprecated dicts and typed models.
"""

from __future__ import annotations

from ..contracts.runtime_models import GraphNodeData, ProcessorInputData, ProcessorResultData, ProcessorRuntimeContext
from ..types.type_aliases import NodeDataType, ProcessorContextType, ProcessorInputType, ProcessorResultType


def ensure_processor_input(data: ProcessorInputType) -> ProcessorInputData:
    """Convert dict to ProcessorInputData if needed."""
    if isinstance(data, ProcessorInputData):
        return data
    return ProcessorInputData.from_dict(data)


def ensure_processor_context(data: ProcessorContextType) -> ProcessorRuntimeContext:
    """Convert dict to ProcessorRuntimeContext if needed."""
    if isinstance(data, ProcessorRuntimeContext):
        return data
    return ProcessorRuntimeContext.from_dict(data)


def ensure_processor_result(data: ProcessorResultType) -> ProcessorResultData:
    """Convert dict to ProcessorResultData if needed."""
    if isinstance(data, ProcessorResultData):
        return data
    if isinstance(data, dict):
        return ProcessorResultData(
            output=data.get("output"),
            metadata=data.get("metadata"),
            error=data.get("error"),
        )
    return ProcessorResultData(output=data)


def ensure_node_data(data: NodeDataType) -> GraphNodeData:
    """Convert dict to GraphNodeData if needed."""
    if isinstance(data, GraphNodeData):
        return data
    return GraphNodeData(**data)
