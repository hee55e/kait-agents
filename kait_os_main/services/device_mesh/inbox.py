"""Device inbox local persistence helpers.

This service records inbound envelopes and processing projections. It does not
invoke target capabilities or route work.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.device_mesh import DeviceInbox as DeviceInboxModel
from kait_os_main.schemas.device_mesh import DeviceTaskEnvelope


def _utc_now() -> datetime:
    return datetime.now(UTC)


class DeviceInboxService:
    """Local DB owner for durable inbound envelope queue rows."""

    async def get_by_envelope_id(self, db: AsyncSession, envelope_id: str) -> DeviceInboxModel | None:
        result = await db.execute(select(DeviceInboxModel).where(DeviceInboxModel.envelope_id == envelope_id))
        return result.scalar_one_or_none()

    async def get_by_idempotency_key(self, db: AsyncSession, idempotency_key: str) -> DeviceInboxModel | None:
        result = await db.execute(select(DeviceInboxModel).where(DeviceInboxModel.idempotency_key == idempotency_key))
        return result.scalar_one_or_none()

    async def record_inbound(self, db: AsyncSession, envelope: DeviceTaskEnvelope) -> DeviceInboxModel:
        existing = await self.get_by_idempotency_key(db, envelope.idempotency_key)
        if existing is not None:
            return existing
        row = DeviceInboxModel(
            envelope_id=envelope.envelope_id,
            idempotency_key=envelope.idempotency_key,
            kind=envelope.kind.value,
            from_device_id=envelope.from_device_id,
            to_device_id=envelope.to_device_id,
            capability=envelope.capability,
            envelope=envelope.model_dump(mode="json"),
            received_at=_utc_now(),
            processed=False,
            rejected=False,
        )
        db.add(row)
        await db.flush()
        return row

    async def list_unprocessed(self, db: AsyncSession, *, limit: int = 100) -> list[DeviceInboxModel]:
        result = await db.execute(
            select(DeviceInboxModel)
            .where(DeviceInboxModel.processed.is_(False), DeviceInboxModel.rejected.is_(False))
            .order_by(DeviceInboxModel.received_at.asc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def mark_processed(
        self,
        db: AsyncSession,
        envelope_id: str,
        *,
        processed_at: datetime | None = None,
    ) -> DeviceInboxModel:
        row = await self._require_row(db, envelope_id)
        row.processed = True
        row.processed_at = processed_at or _utc_now()
        await db.flush()
        return row

    async def mark_rejected(
        self,
        db: AsyncSession,
        envelope_id: str,
        *,
        rejection_code: str,
        rejection_message: str,
    ) -> DeviceInboxModel:
        row = await self._require_row(db, envelope_id)
        row.rejected = True
        row.rejection_code = rejection_code
        row.rejection_message = rejection_message
        await db.flush()
        return row

    async def _require_row(self, db: AsyncSession, envelope_id: str) -> DeviceInboxModel:
        row = await self.get_by_envelope_id(db, envelope_id)
        if row is None:
            raise ValueError(f"device inbox envelope not found: {envelope_id}")
        return row
