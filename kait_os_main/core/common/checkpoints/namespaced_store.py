"""Namespace-bound checkpoint store wrapper."""

from __future__ import annotations

from typing import Any

from .lifecycle import close_checkpoint_store
from .protocols import CheckpointStore


class NamespacedCheckpointStore:
    def __init__(self, store: CheckpointStore, namespace: str):
        self._store = store
        self._namespace = namespace

    @property
    def namespace(self) -> str:
        return self._namespace

    async def save(
        self,
        checkpoint_id: str,
        session_id: str | None,
        ai_instance_id: str | None,
        state: dict[str, Any],
        *,
        user_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        await self._store.save(
            checkpoint_id,
            session_id,
            ai_instance_id,
            state,
            namespace=self._namespace,
            user_id=user_id,
            metadata=metadata,
        )

    async def load(self, checkpoint_id: str) -> dict[str, Any] | None:
        return await self._store.load(checkpoint_id, namespace=self._namespace)

    async def delete(self, checkpoint_id: str) -> bool:
        return await self._store.delete(checkpoint_id, namespace=self._namespace)

    async def list_by_session(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        return await self._store.list_by_session(
            session_id,
            namespace=self._namespace,
            user_id=user_id,
            limit=limit,
        )

    async def get_latest(self, session_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        return await self._store.get_latest(session_id, namespace=self._namespace, user_id=user_id)

    async def cleanup_expired(self, max_age_seconds: int = 86400) -> int:
        return await self._store.cleanup_expired(namespace=self._namespace, max_age_seconds=max_age_seconds)

    async def aclose(self) -> None:
        """Close the wrapped store when it owns explicit async resources."""
        await close_checkpoint_store(self._store)
