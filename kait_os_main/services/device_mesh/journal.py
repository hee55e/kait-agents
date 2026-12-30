"""Device mesh local event journal helpers.

This service appends local device-mesh facts only. It does not publish transport
signals and does not rewrite completed rows.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.device_mesh import DeviceEventJournal as DeviceEventJournalModel
from kait_os_main.db_models.device_mesh import DeviceIdentity as DeviceIdentityModel


def _utc_now() -> datetime:
    return datetime.now(UTC)


class DeviceJournalService:
    """Local append-only owner for device mesh facts."""

    async def get_by_idempotency_key(
        self,
        db: AsyncSession,
        idempotency_key: str,
    ) -> DeviceEventJournalModel | None:
        result = await db.execute(
            select(DeviceEventJournalModel).where(DeviceEventJournalModel.idempotency_key == idempotency_key)
        )
        return result.scalar_one_or_none()

    async def append_event(
        self,
        db: AsyncSession,
        *,
        local_device_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
        remote_device_id: str | None = None,
        envelope_id: str | None = None,
        idempotency_key: str | None = None,
        occurred_at: datetime | None = None,
    ) -> DeviceEventJournalModel:
        await self._assert_identity_exists(db, local_device_id)
        if idempotency_key:
            existing = await self.get_by_idempotency_key(db, idempotency_key)
            if existing is not None:
                return existing
        row = DeviceEventJournalModel(
            local_device_id=local_device_id,
            remote_device_id=remote_device_id,
            envelope_id=envelope_id,
            event_type=event_type,
            payload=dict(payload or {}),
            idempotency_key=idempotency_key,
            occurred_at=occurred_at or _utc_now(),
        )
        db.add(row)
        await db.flush()
        return row

    async def list_after_seq(
        self,
        db: AsyncSession,
        *,
        local_device_id: str,
        after_seq: int = 0,
        limit: int = 100,
    ) -> list[DeviceEventJournalModel]:
        result = await db.execute(
            select(DeviceEventJournalModel)
            .where(
                DeviceEventJournalModel.local_device_id == local_device_id,
                DeviceEventJournalModel.seq > after_seq,
            )
            .order_by(DeviceEventJournalModel.seq.asc())
            .limit(limit)
        )
        return list(result.scalars().all())

    @staticmethod
    async def _assert_identity_exists(db: AsyncSession, device_id: str) -> None:
        result = await db.execute(
            select(DeviceIdentityModel.device_id).where(DeviceIdentityModel.device_id == device_id).limit(1)
        )
        if result.scalar_one_or_none() is None:
            raise ValueError(f"device identity not found: {device_id}")
