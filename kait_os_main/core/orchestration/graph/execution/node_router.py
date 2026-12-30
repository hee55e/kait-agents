"""Node routing helpers."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..execution_context import ExecutionContext


class NodeRouter:
    """Simple wrapper around the node registry."""

    def __init__(self, node_registry: Any) -> None:
        self._registry = node_registry

    def can_handle(self, node_data: dict) -> bool:
        """Return True if a registered executor can handle the node."""
        return self._registry.can_handle(node_data)

    async def execute_node(
        self,
        *,
        node_id: str,
        node_data: dict,
        ctx: ExecutionContext,
        step: int,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        async for event in self._registry.execute_node(
            node_id=node_id,
            node_data=node_data,
            ctx=ctx,
            step=step,
            **kwargs,
        ):
            yield event
