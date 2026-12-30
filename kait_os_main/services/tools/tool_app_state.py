from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from kait_os_main.core.interfaces.storage import StorageInterface
from kait_os_main.core.storage.router import StorageRouter
from kait_os_main.services.system.storage_factory import get_storage_router

_STATE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class ToolAppStateService:
    MAX_STATE_BYTES = 256 * 1024

    def __init__(self, storage: StorageInterface) -> None:
        self._storage = storage

    def _validate_user_id(self, user_id: str) -> str:
        try:
            uuid.UUID(user_id)
        except ValueError as exc:
            raise ValueError(f"Invalid user_id format: {user_id}") from exc
        return user_id

    def _validate_segment(self, value: str, *, field_name: str) -> str:
        text = str(value or "").strip()
        if not text:
            raise ValueError(f"{field_name} is required")
        if not _STATE_SEGMENT_RE.match(text):
            raise ValueError(f"{field_name} contains unsupported characters")
        return text

    def _resolve_state_key(
        self,
        *,
        user_id: str,
        tool_name: str,
        key: str,
        namespace: str | None,
    ) -> str:
        resolved_user = self._validate_user_id(user_id)
        resolved_tool = self._validate_segment(tool_name, field_name="tool_name")
        resolved_key = self._validate_segment(key, field_name="key")
        resolved_namespace = (
            self._validate_segment(namespace, field_name="namespace")
            if namespace is not None
            else "default"
        )
        return f"{resolved_user}/tool_app_state/{resolved_tool}/{resolved_namespace}/{resolved_key}.json"

    async def get_state(
        self,
        *,
        user_id: str,
        tool_name: str,
        key: str,
        namespace: str | None = None,
    ) -> dict[str, Any]:
        storage_key = self._resolve_state_key(
            user_id=user_id,
            tool_name=tool_name,
            key=key,
            namespace=namespace,
        )
        if not await self._storage.exists(storage_key):
            return {"found": False, "value": None, "updated_at": None}

        payload_bytes = await self._storage.read_bytes(storage_key)
        raw = json.loads(payload_bytes.decode("utf-8"))
        if isinstance(raw, dict):
            return {
                "found": True,
                "value": raw.get("value"),
                "updated_at": raw.get("updated_at"),
            }
        return {"found": True, "value": raw, "updated_at": None}

    async def set_state(
        self,
        *,
        user_id: str,
        tool_name: str,
        key: str,
        value: Any,
        namespace: str | None = None,
    ) -> dict[str, Any]:
        storage_key = self._resolve_state_key(
            user_id=user_id,
            tool_name=tool_name,
            key=key,
            namespace=namespace,
        )
        envelope = {
            "value": value,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        encoded = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        if len(encoded) > self.MAX_STATE_BYTES:
            raise ValueError(
                f"State payload too large: {len(encoded)} bytes (max {self.MAX_STATE_BYTES} bytes)"
            )
        await self._storage.write_bytes(storage_key, encoded)
        return {"saved": True, "updated_at": envelope["updated_at"]}

    async def delete_state(
        self,
        *,
        user_id: str,
        tool_name: str,
        key: str,
        namespace: str | None = None,
    ) -> dict[str, Any]:
        storage_key = self._resolve_state_key(
            user_id=user_id,
            tool_name=tool_name,
            key=key,
            namespace=namespace,
        )
        if not await self._storage.exists(storage_key):
            return {"deleted": False}
        await self._storage.delete(storage_key)
        return {"deleted": True}


def build_tool_app_state_service(
    storage: StorageInterface | None = None,
    *,
    router: StorageRouter | None = None,
) -> ToolAppStateService:
    if storage is None:
        router = router or get_storage_router()
        storage = router.get_storage("user")
    return ToolAppStateService(storage=storage)


tool_app_state_service = build_tool_app_state_service()
