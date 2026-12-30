"""
Note Node Executor.

This node type is primarily for visual documentation in the graph.
Functionally, it acts as a pass-through node:
- It accepts input.
- It performs no operation.
- It returns the same input as output.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from kait_os_main.core.common.enums import NodeType

from ..base import NodeExecutor

if TYPE_CHECKING:
    from ...execution_context import ExecutionContext

logger = logging.getLogger(__name__)


class NoteNodeExecutor(NodeExecutor):
    """
    Executor for Note/Memo nodes.

    Acts as a pass-through: input -> [Note] -> output (=input).
    Executes immediately with no side effects.
    """

    HANDLED_TYPES = {NodeType.NOTE}

    def should_handle(self, node_data: dict[str, Any]) -> bool:
        """Type check handled by registry O(1) lookup."""
        return node_data.get("type") == NodeType.NOTE.value

    async def execute(
        self,
        node_id: str,
        node_data: dict[str, Any],
        ctx: ExecutionContext,
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        """
        Execute note node (Pass-through).

        It doesn't yield any specific events, effectively doing nothing.
        The GraphExecutor will capture `ctx.current_input` as the output,
        preserving the data flow.
        """
        # Optional: Log if needed, or emit a visual event if "visiting" needs to be shown.
        # Currently, simply returning keeps it invisible/instant in terms of side-effects.
        logger.debug(f"[NoteNode] Pass-through for node '{node_id}'")
        yield  # Yield nothing to make it an async generator
