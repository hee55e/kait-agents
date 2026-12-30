"""Device capability local persistence helpers.

This service stores capability advertisements only. It does not execute capabilities
and does not route envelopes.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.device_mesh import DeviceCapability as DeviceCapabilityModel
from kait_os_main.db_models.device_mesh import DeviceIdentity as DeviceIdentityModel
from kait_os_main.schemas.device_mesh import DeviceCapability


class DeviceCapabilityService:
    """Local DB owner for device capability advertisements."""

    async def get_capability(self, db: AsyncSession, *, device_id: str, name: str) -> DeviceCapabilityModel | None:
        result = await db.execute(
            select(DeviceCapabilityModel).where(
                DeviceCapabilityModel.device_id == device_id,
                DeviceCapabilityModel.name == name,
            )
        )
        return result.scalar_one_or_none()

    async def list_capabilities(self, db: AsyncSession, *, device_id: str) -> list[DeviceCapabilityModel]:
        result = await db.execute(
            select(DeviceCapabilityModel)
            .where(DeviceCapabilityModel.device_id == device_id)
            .order_by(DeviceCapabilityModel.name.asc())
        )
        return list(result.scalars().all())

    async def upsert_capabilities(
        self,
        db: AsyncSession,
        *,
        device_id: str,
        capabilities: list[DeviceCapability],
    ) -> list[DeviceCapabilityModel]:
        await self._assert_identity_exists(db, device_id)
        rows: list[DeviceCapabilityModel] = []
        for capability in capabilities:
            existing = await self.get_capability(db, device_id=device_id, name=capability.name)
            if existing is None:
                existing = DeviceCapabilityModel(device_id=device_id, name=capability.name)
                db.add(existing)
            existing.version = capability.version
            existing.availability = capability.availability.value
            existing.privileged = capability.privileged
            existing.requires_confirmation = capability.requires_confirmation
            existing.constraints = dict(capability.constraints)
            existing.capability_metadata = dict(capability.metadata)
            rows.append(existing)
        await db.flush()
        return rows

    @staticmethod
    async def _assert_identity_exists(db: AsyncSession, device_id: str) -> None:
        result = await db.execute(
            select(DeviceIdentityModel.device_id).where(DeviceIdentityModel.device_id == device_id).limit(1)
        )
        if result.scalar_one_or_none() is None:
            raise ValueError(f"device identity not found: {device_id}")
