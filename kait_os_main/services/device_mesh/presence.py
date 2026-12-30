"""Device presence local projection helpers.

This service owns the latest local presence projection only. It does not maintain
network connections or subscribe to transport-level events.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.device_mesh import DeviceIdentity as DeviceIdentityModel
from kait_os_main.db_models.device_mesh import DevicePresence as DevicePresenceModel
from kait_os_main.schemas.device_mesh import DevicePresencePayload


class DevicePresenceService:
    """Local DB owner for device presence projections."""

    async def get_presence(self, db: AsyncSession, device_id: str) -> DevicePresenceModel | None:
        result = await db.execute(select(DevicePresenceModel).where(DevicePresenceModel.device_id == device_id))
        return result.scalar_one_or_none()

    async def update_presence(
        self,
        db: AsyncSession,
        payload: DevicePresencePayload,
        *,
        last_transport: str | None = None,
        metadata: dict | None = None,
    ) -> DevicePresenceModel:
        await self._assert_identity_exists(db, payload.device_id)
        existing = await self.get_presence(db, payload.device_id)
        if existing is None:
            existing = DevicePresenceModel(device_id=payload.device_id)
            db.add(existing)
        existing.online = payload.online
        existing.runtime_status = payload.runtime_status
        existing.battery = payload.battery
        existing.network = payload.network
        existing.observed_at = payload.observed_at
        existing.last_transport = last_transport
        existing.presence_metadata = dict(metadata or {})
        await db.flush()
        return existing

    @staticmethod
    async def _assert_identity_exists(db: AsyncSession, device_id: str) -> None:
        result = await db.execute(
            select(DeviceIdentityModel.device_id).where(DeviceIdentityModel.device_id == device_id).limit(1)
        )
        if result.scalar_one_or_none() is None:
            raise ValueError(f"device identity not found: {device_id}")
