"""SQLAlchemy-backed checkpoint store."""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.utils.json_utils import safe_json_dumps

from .protocols import CheckpointStore

logger = logging.getLogger(__name__)


def _json_safe(value: Any) -> Any:
    try:
        return json.loads(safe_json_dumps(value))
    except Exception:
        return json.loads(safe_json_dumps(str(value)))


def _coerce_uuid(value: str | UUID | None) -> UUID | None:
    if value is None:
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except Exception:
        return None


def _record_to_dict(record: Any) -> dict[str, Any]:
    """CheckpointRecord → dict 변환 (단일 진실 소스)."""
    return {
        "checkpoint_id": record.checkpoint_id,
        "namespace": record.namespace,
        "session_id": str(record.session_id) if record.session_id else None,
        "ai_instance_id": str(record.ai_instance_id) if record.ai_instance_id else None,
        "user_id": str(record.user_id) if record.user_id else None,
        "state": record.payload or {},
        "metadata": record.metadata_,
        "created_at": record.created_at,
    }


class SQLAlchemyCheckpointStore(CheckpointStore):
    def __init__(self, db: AsyncSession | None = None):
        self._db = db

    @asynccontextmanager
    async def _session_scope(self):
        """DB 세션 획득/해제를 중앙 관리하는 컨텍스트 매니저.

        외부 주입 세션이 있으면 그대로 사용하고,
        없으면 새 세션을 생성하여 사용 후 반드시 닫는다.
        """
        if self._db is not None:
            yield self._db
            return

        from kait_os_main.db_models.database import AsyncSessionLocal

        db = AsyncSessionLocal()
        try:
            yield db
        finally:
            try:
                await db.close()
            except Exception as close_exc:
                logger.debug("[CheckpointStore] Session close warning: %s", close_exc)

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
        from kait_os_main.db_models.checkpoint_record import CheckpointRecord

        async with self._session_scope() as db:
            owns_transaction = self._db is None
            try:
                checkpoint_key = str(checkpoint_id)
                result = await db.execute(
                    select(CheckpointRecord).where(
                        CheckpointRecord.checkpoint_id == checkpoint_key,
                        CheckpointRecord.namespace == namespace,
                    )
                )
                record = result.scalar_one_or_none()
                if record is None:
                    record = CheckpointRecord(
                        checkpoint_id=checkpoint_key,
                        namespace=namespace,
                    )
                    db.add(record)
                record.session_id = _coerce_uuid(session_id)
                record.ai_instance_id = _coerce_uuid(ai_instance_id)
                record.user_id = _coerce_uuid(user_id)
                record.payload = _json_safe(state)
                record.metadata_ = _json_safe(metadata) if metadata is not None else None
                record.created_at = datetime.now(UTC)
                await db.flush()
                if owns_transaction:
                    await db.commit()
            except Exception as exc:
                if owns_transaction:
                    await db.rollback()
                logger.warning("[CheckpointStore] DB save failed: %s", exc)
                raise

    async def load(self, checkpoint_id: str, *, namespace: str) -> dict[str, Any] | None:
        from kait_os_main.db_models.checkpoint_record import CheckpointRecord

        async with self._session_scope() as db:
            result = await db.execute(
                select(CheckpointRecord).where(
                    CheckpointRecord.checkpoint_id == str(checkpoint_id),
                    CheckpointRecord.namespace == namespace,
                )
            )
            record = result.scalar_one_or_none()
            if not record:
                return None
            return _record_to_dict(record)

    async def delete(self, checkpoint_id: str, *, namespace: str) -> bool:
        from kait_os_main.db_models.checkpoint_record import CheckpointRecord

        async with self._session_scope() as db:
            owns_transaction = self._db is None
            try:
                result = await db.execute(
                    delete(CheckpointRecord).where(
                        CheckpointRecord.checkpoint_id == str(checkpoint_id),
                        CheckpointRecord.namespace == namespace,
                    )
                )
                await db.flush()
                if owns_transaction:
                    await db.commit()
                return result.rowcount > 0
            except Exception as exc:
                if owns_transaction:
                    await db.rollback()
                logger.warning("[CheckpointStore] DB delete failed: %s", exc)
                return False

    async def list_by_session(
        self,
        session_id: str,
        *,
        namespace: str,
        user_id: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        from kait_os_main.db_models.checkpoint_record import CheckpointRecord

        async with self._session_scope() as db:
            query = select(CheckpointRecord).where(
                CheckpointRecord.namespace == namespace,
                CheckpointRecord.session_id == _coerce_uuid(session_id),
            )
            if user_id:
                query = query.where(CheckpointRecord.user_id == _coerce_uuid(user_id))
            query = query.order_by(CheckpointRecord.created_at.desc())
            if limit is not None:
                query = query.limit(limit)
            result = await db.execute(query)
            records = result.scalars().all()
            return [_record_to_dict(r) for r in records]

    async def get_latest(
        self,
        session_id: str,
        *,
        namespace: str,
        user_id: str | None = None,
    ) -> dict[str, Any] | None:
        records = await self.list_by_session(
            session_id,
            namespace=namespace,
            user_id=user_id,
            limit=1,
        )
        return records[0] if records else None

    async def cleanup_expired(self, *, namespace: str, max_age_seconds: int = 86400) -> int:
        from kait_os_main.db_models.checkpoint_record import CheckpointRecord

        async with self._session_scope() as db:
            owns_transaction = self._db is None
            try:
                cutoff = datetime.now(UTC) - timedelta(seconds=max_age_seconds)
                result = await db.execute(
                    delete(CheckpointRecord).where(
                        CheckpointRecord.namespace == namespace,
                        CheckpointRecord.created_at < cutoff,
                    )
                )
                await db.flush()
                if owns_transaction:
                    await db.commit()
                return result.rowcount or 0
            except Exception as exc:
                if owns_transaction:
                    await db.rollback()
                logger.warning("[CheckpointStore] DB cleanup failed: %s", exc)
                return 0
