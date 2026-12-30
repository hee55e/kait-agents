"""
Checkpoint Store Protocols

Checkpoint는 스냅샷/재개 계약의 단일 진실 소스입니다.
도메인(graph/recursion 등)은 namespace로 구분합니다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable


@dataclass
class CheckpointRecord:
    checkpoint_id: str
    namespace: str
    session_id: str | None
    ai_instance_id: str | None
    user_id: str | None
    state: dict[str, Any]
    metadata: dict[str, Any] | None
    created_at: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "namespace": self.namespace,
            "session_id": self.session_id,
            "ai_instance_id": self.ai_instance_id,
            "user_id": self.user_id,
            "state": self.state,
            "metadata": self.metadata,
            "created_at": self.created_at,
        }


@runtime_checkable
class CheckpointStore(Protocol):
    """
    스냅샷/재개 체크포인트 저장소 계약.
    모든 구현체는 namespace를 통해 도메인 격리를 제공해야 합니다.
    """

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
        ...

    async def load(self, checkpoint_id: str, *, namespace: str) -> dict[str, Any] | None:
        ...

    async def delete(self, checkpoint_id: str, *, namespace: str) -> bool:
        ...

    async def list_by_session(
        self,
        session_id: str,
        *,
        namespace: str,
        user_id: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        ...

    async def get_latest(
        self,
        session_id: str,
        *,
        namespace: str,
        user_id: str | None = None,
    ) -> dict[str, Any] | None:
        ...

    async def cleanup_expired(self, *, namespace: str, max_age_seconds: int = 86400) -> int:
        ...
