"""StateEmitter mixin helpers for handlers and services."""

from __future__ import annotations

from typing import Any

from ..contracts import SSECallback, StateEventChannelPort
from ..core import StateEmitter


class StateEmitterMixin:
    """Convenience mixin that delegates event methods to an internal emitter."""

    _state_emitter: StateEmitter | None = None

    def init_emitter(
        self,
        sse_callback: SSECallback | None = None,
        global_channel: StateEventChannelPort | None = None,
        user_id: str | None = None,
        execution_id: str | None = None,
    ) -> None:
        self._state_emitter = StateEmitter(
            sse_callback=sse_callback,
            global_channel=global_channel,
            user_id=user_id,
            execution_id=execution_id,
        )

    def init_emitter_from_context(self, context: Any) -> None:
        if context is None:
            self._state_emitter = StateEmitter()
            return

        self._state_emitter = StateEmitter(
            sse_callback=getattr(context, "sse_callback", None),
            global_channel=getattr(context, "global_channel", None),
            user_id=getattr(context, "user_id", None),
            execution_id=getattr(context, "execution_id", None),
        )

    @property
    def emitter(self) -> StateEmitter:
        if self._state_emitter is None:
            self._state_emitter = StateEmitter()
        return self._state_emitter

    async def emit_file_event(self, action: str, path: str, data: dict[str, Any] | None = None) -> None:
        await self.emitter.emit_file_event(action, path, data)

    async def emit_directory_event(self, action: str, path: str, data: dict[str, Any] | None = None) -> None:
        await self.emitter.emit_directory_event(action, path, data)

    async def emit_asset_event(self, action: str, asset_id: str, data: dict[str, Any] | None = None) -> None:
        await self.emitter.emit_asset_event(action, asset_id, data)

    async def emit_tool_event(self, action: str, tool_name: str, data: dict[str, Any] | None = None) -> None:
        await self.emitter.emit_tool_event(action, tool_name, data)

    async def emit_connector_event(self, action: str, connector_id: str, data: dict[str, Any] | None = None) -> None:
        await self.emitter.emit_connector_event(action, connector_id, data)

    async def emit_state_update(
        self,
        target: str,
        action: str,
        resource_id: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        await self.emitter.emit_state_update(target, action, resource_id, data)
