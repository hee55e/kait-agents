"""Device outbox local persistence helpers.

This service durably queues outbound envelopes. It does not send over any
transport and does not execute remote work.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.device_mesh import DeviceIdentity as DeviceIdentityModel
from kait_os_main.db_models.device_mesh import DeviceOutbox as DeviceOutboxModel
from kait_os_main.schemas.device_mesh import DeviceTaskEnvelope


def _utc_now() -> datetime:
    return datetime.now(UTC)


class DeviceOutboxService:
    """Local DB owner for durable outbound envelope queue rows."""

    async def get_by_envelope_id(self, db: AsyncSession, envelope_id: str) -> DeviceOutboxModel | None:
        result = await db.execute(select(DeviceOutboxModel).where(DeviceOutboxModel.envelope_id == envelope_id))
        return result.scalar_one_or_none()

    async def get_by_idempotency_key(self, db: AsyncSession, idempotency_key: str) -> DeviceOutboxModel | None:
        result = await db.execute(
            select(DeviceOutboxModel).where(DeviceOutboxModel.idempotency_key == idempotency_key)
        )
        return result.scalar_one_or_none()

    async def enqueue(self, db: AsyncSession, envelope: DeviceTaskEnvelope) -> DeviceOutboxModel:
        await self._assert_identity_exists(db, envelope.from_device_id)
        existing = await self.get_by_idempotency_key(db, envelope.idempotency_key)
        if existing is not None:
            return existing
        row = DeviceOutboxModel(
            envelope_id=envelope.envelope_id,
            idempotency_key=envelope.idempotency_key,
            kind=envelope.kind.value,
            from_device_id=envelope.from_device_id,
            to_device_id=envelope.to_device_id,
            capability=envelope.capability,
            priority=envelope.priority.value,
            envelope=envelope.model_dump(mode="json"),
            status="queued",
            retry_count=0,
            max_retries=5,
            expires_at=envelope.expires_at,
        )
        db.add(row)
        await db.flush()
        return row

    async def list_queued(self, db: AsyncSession, *, limit: int = 100) -> list[DeviceOutboxModel]:
        result = await db.execute(
            select(DeviceOutboxModel)
            .where(DeviceOutboxModel.status == "queued")
            .order_by(DeviceOutboxModel.created_at.asc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def mark_sent(self, db: AsyncSession, envelope_id: str, *, sent_at: datetime | None = None) -> DeviceOutboxModel:
        row = await self._require_row(db, envelope_id)
        row.status = "sent"
        row.sent_at = sent_at or _utc_now()
        await db.flush()
        return row

    async def mark_acked(self, db: AsyncSession, envelope_id: str, *, acked_at: datetime | None = None) -> DeviceOutboxModel:
        row = await self._require_row(db, envelope_id)
        row.status = "acked"
        row.acked_at = acked_at or _utc_now()
        await db.flush()
        return row

    async def mark_completed(
        self,
        db: AsyncSession,
        envelope_id: str,
        *,
        completed_at: datetime | None = None,
    ) -> DeviceOutboxModel:
        row = await self._require_row(db, envelope_id)
        row.status = "completed"
        row.completed_at = completed_at or _utc_now()
        await db.flush()
        return row

    async def mark_failed(
        self,
        db: AsyncSession,
        envelope_id: str,
        *,
        error_code: str,
        error_message: str,
        next_retry_at: datetime | None = None,
    ) -> DeviceOutboxModel:
        row = await self._require_row(db, envelope_id)
        row.status = "failed"
        row.retry_count = int(row.retry_count or 0) + 1
        row.next_retry_at = next_retry_at
        row.last_error_code = error_code
        row.last_error_message = error_message
        await db.flush()
        return row

    async def _require_row(self, db: AsyncSession, envelope_id: str) -> DeviceOutboxModel:
        row = await self.get_by_envelope_id(db, envelope_id)
        if row is None:
            raise ValueError(f"device outbox envelope not found: {envelope_id}")
        return row

    @staticmethod
    async def _assert_identity_exists(db: AsyncSession, device_id: str) -> None:
        result = await db.execute(
            select(DeviceIdentityModel.device_id).where(DeviceIdentityModel.device_id == device_id).limit(1)
        )
        if result.scalar_one_or_none() is None:
            raise ValueError(f"device identity not found: {device_id}")
