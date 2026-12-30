"""Core StateEmitter implementation."""

from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.common.events import EventType, ExecutionEvent

from ..contracts import SSECallback, StateEventChannelPort

logger = logging.getLogger(__name__)


class StateEmitter:
    """Emit realtime state-sync events through SSE callback or global channel."""

    def __init__(
        self,
        sse_callback: SSECallback | None = None,
        global_channel: StateEventChannelPort | None = None,
        user_id: str | None = None,
        execution_id: str | None = None,
    ):
        self._sse_callback = sse_callback
        self._global_channel = global_channel
        self._user_id = user_id
        self._execution_id = execution_id

    @property
    def is_active(self) -> bool:
        """Return True when at least one delivery path is available."""
        return self._sse_callback is not None or (self._global_channel is not None and self._user_id is not None)

    async def emit(self, event: ExecutionEvent) -> None:
        """Emit ExecutionEvent via SSE callback or user-scoped global channel."""
        if self._sse_callback:
            await self._sse_callback(event.to_sse())
            return
        if self._global_channel and self._user_id:
            await self._global_channel.publish(self._user_id, event)
            return
        logger.debug("StateEmitter not active, skipping event: %s", event.event_type)

    async def emit_state_update(
        self,
        target: str,
        action: str,
        resource_id: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        event = self._build_event(
            event_type=EventType.STATE_UPDATE,
            data={
                "target": target,
                "action": action,
                **({"resource_id": resource_id} if resource_id else {}),
                **(data or {}),
            },
        )
        await self.emit(event)

    async def emit_file_event(self, action: str, path: str, data: dict[str, Any] | None = None) -> None:
        await self._emit_mapped_action_event(
            action=action,
            type_map={
                "created": EventType.FILE_CREATED,
                "updated": EventType.FILE_UPDATED,
                "deleted": EventType.FILE_DELETED,
            },
            default_type=EventType.FILE_UPDATED,
            payload={"path": path, **(data or {})},
        )

    async def emit_directory_event(self, action: str, path: str, data: dict[str, Any] | None = None) -> None:
        await self._emit_mapped_action_event(
            action=action,
            type_map={
                "created": EventType.DIRECTORY_CREATED,
                "deleted": EventType.DIRECTORY_DELETED,
            },
            default_type=EventType.DIRECTORY_CREATED,
            payload={"path": path, **(data or {})},
        )

    async def emit_asset_event(self, action: str, asset_id: str, data: dict[str, Any] | None = None) -> None:
        await self._emit_mapped_action_event(
            action=action,
            type_map={
                "created": EventType.ASSET_CREATED,
                "updated": EventType.ASSET_UPDATED,
                "deleted": EventType.ASSET_DELETED,
                "image_saved": EventType.IMAGE_SAVED,
                "media_generated": EventType.MEDIA_GENERATED,
            },
            default_type=EventType.ASSET_CREATED,
            payload={"asset_id": asset_id, **(data or {})},
        )

    async def emit_tool_event(self, action: str, tool_name: str, data: dict[str, Any] | None = None) -> None:
        await self._emit_mapped_action_event(
            action=action,
            type_map={
                "created": EventType.TOOL_CREATED,
                "updated": EventType.TOOL_UPDATED,
                "deleted": EventType.TOOL_DELETED,
            },
            default_type=EventType.TOOL_CREATED,
            payload={"tool_name": tool_name, **(data or {})},
        )

    async def emit_processor_event(
        self,
        action: str,
        processor_id: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        await self._emit_mapped_action_event(
            action=action,
            type_map={
                "created": EventType.PROCESSOR_CREATED,
                "updated": EventType.PROCESSOR_UPDATED,
                "deleted": EventType.PROCESSOR_DELETED,
            },
            default_type=EventType.PROCESSOR_CREATED,
            payload={"processor_id": processor_id, **(data or {})},
        )

    async def emit_ai_instance_event(
        self,
        action: str,
        ai_instance_id: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        await self._emit_mapped_action_event(
            action=action,
            type_map={
                "created": EventType.AI_INSTANCE_CREATED,
                "updated": EventType.AI_INSTANCE_UPDATED,
                "deleted": EventType.AI_INSTANCE_DELETED,
            },
            default_type=EventType.AI_INSTANCE_CREATED,
            payload={"ai_instance_id": ai_instance_id, **(data or {})},
        )

    async def emit_connector_event(
        self,
        action: str,
        connector_id: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        await self._emit_mapped_action_event(
            action=action,
            type_map={
                "connected": EventType.CONNECTOR_CONNECTED,
                "disconnected": EventType.CONNECTOR_DISCONNECTED,
                "updated": EventType.CONNECTOR_UPDATED,
            },
            default_type=EventType.CONNECTOR_UPDATED,
            payload={
                "connector_id": connector_id,
                "resource_id": connector_id,
                **(data or {}),
            },
        )

    async def emit_corpus_event(
        self,
        action: str,
        resource_type: str,
        resource_id: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        type_map = self._corpus_type_map(resource_type)
        event = self._build_event(
            event_type=type_map.get(action, EventType.CORPUS_NODE_CREATED),
            data={
                "resource_type": resource_type,
                "resource_id": resource_id,
                "action": action,
                **(data or {}),
            },
        )
        await self.emit(event)

    async def emit_bulk_state_update(
        self,
        target: str,
        action: str,
        items: list[dict[str, Any]],
        preview_count: int = 10,
    ) -> None:
        event = self._build_event(
            event_type=EventType.STATE_UPDATE,
            data={
                "target": target,
                "action": action,
                "batch": True,
                "count": len(items),
                "items": items[:preview_count],
                "has_more": len(items) > preview_count,
            },
        )
        await self.emit(event)

    @staticmethod
    def _corpus_type_map(resource_type: str) -> dict[str, EventType]:
        if resource_type == "node":
            return {
                "created": EventType.CORPUS_NODE_CREATED,
                "updated": EventType.CORPUS_NODE_UPDATED,
                "deleted": EventType.CORPUS_NODE_DELETED,
            }
        return {
            "created": EventType.CORPUS_EDGE_CREATED,
            "deleted": EventType.CORPUS_EDGE_DELETED,
        }

    async def _emit_mapped_action_event(
        self,
        *,
        action: str,
        type_map: dict[str, EventType],
        default_type: EventType,
        payload: dict[str, Any],
    ) -> None:
        event = self._build_event(
            event_type=type_map.get(action, default_type),
            data={"action": action, **payload},
        )
        await self.emit(event)

    def _build_event(self, *, event_type: EventType, data: dict[str, Any]) -> ExecutionEvent:
        return ExecutionEvent(
            event_type=event_type,
            data=data,
            execution_id=self._execution_id,
        )
