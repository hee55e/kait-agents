"""In-memory checkpoint store (singleton)."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Optional

from .protocols import CheckpointRecord, CheckpointStore


class InMemoryCheckpointStore(CheckpointStore):
    """
    메모리 기반 체크포인트 저장소 (싱글톤)

    테스트 및 로컬 개발용.
    """

    _instance: Optional["InMemoryCheckpointStore"] = None

    def __init__(self):
        self._store: dict[str, dict[str, dict[str, Any]]] = {}
        self._session_index: dict[str, dict[str, list[str]]] = {}

    @classmethod
    def get_instance(cls) -> "InMemoryCheckpointStore":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        if cls._instance is not None:
            cls._instance.clear()
        cls._instance = None

    def _ensure_namespace(self, namespace: str) -> None:
        if namespace not in self._store:
            self._store[namespace] = {}
        if namespace not in self._session_index:
            self._session_index[namespace] = {}

    async def save(
        self,
        checkpoint_id: str,
        session_id: str | None,
        ai_instance_id: str | None,
        state: dict[str, Any],
        *,
        namespace: str,
        user_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self._ensure_namespace(namespace)
        record = CheckpointRecord(
            checkpoint_id=checkpoint_id,
            namespace=namespace,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=user_id,
            state=state,
            metadata=metadata,
            created_at=datetime.now(),
        )
        record_dict = record.to_dict()
        record_dict["created_at_ts"] = time.time()

        self._store[namespace][checkpoint_id] = record_dict

        if session_id:
            session_index = self._session_index[namespace]
            if session_id not in session_index:
                session_index[session_id] = []
            if checkpoint_id not in session_index[session_id]:
                session_index[session_id].append(checkpoint_id)

    async def load(self, checkpoint_id: str, *, namespace: str) -> dict[str, Any] | None:
        self._ensure_namespace(namespace)
        return self._store[namespace].get(checkpoint_id)

    async def delete(self, checkpoint_id: str, *, namespace: str) -> bool:
        self._ensure_namespace(namespace)
        if checkpoint_id not in self._store[namespace]:
            return False

        record = self._store[namespace].pop(checkpoint_id)
        session_id = record.get("session_id")
        if session_id and session_id in self._session_index[namespace]:
            ids = self._session_index[namespace][session_id]
            if checkpoint_id in ids:
                ids.remove(checkpoint_id)
            if not ids:
                del self._session_index[namespace][session_id]
        return True

    async def list_by_session(
        self,
        session_id: str,
        *,
        namespace: str,
        user_id: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        self._ensure_namespace(namespace)
        ids = list(self._session_index[namespace].get(session_id, []))
        records = []
        for checkpoint_id in ids:
            record = self._store[namespace].get(checkpoint_id)
            if not record:
                continue
            if user_id and record.get("user_id") and record.get("user_id") != user_id:
                continue
            records.append(record)

        records.sort(key=lambda r: r.get("created_at_ts", 0), reverse=True)
        if limit is not None:
            records = records[:limit]
        return records

    async def get_latest(
        self,
        session_id: str,
        *,
        namespace: str,
        user_id: str | None = None,
    ) -> dict[str, Any] | None:
        records = await self.list_by_session(session_id, namespace=namespace, user_id=user_id, limit=1)
        return records[0] if records else None

    async def cleanup_expired(self, *, namespace: str, max_age_seconds: int = 86400) -> int:
        self._ensure_namespace(namespace)
        now = time.time()
        expired_ids: list[str] = []
        for checkpoint_id, record in self._store[namespace].items():
            created_ts = record.get("created_at_ts", 0)
            if now - created_ts > max_age_seconds:
                expired_ids.append(checkpoint_id)

        deleted = 0
        for checkpoint_id in expired_ids:
            if await self.delete(checkpoint_id, namespace=namespace):
                deleted += 1
        return deleted

    def clear(self) -> None:
        self._store.clear()
        self._session_index.clear()
