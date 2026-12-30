"""Device pairing persistence helpers.

Scope:
- create/read/confirm/revoke local pairing rows
- maintain local trust metadata

Out of scope:
- owner UI approval flow
- transport handshakes
- envelope routing
- raw remote DB access
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.device_mesh import DeviceIdentity as DeviceIdentityModel
from kait_os_main.db_models.device_mesh import DevicePairing as DevicePairingModel
from kait_os_main.schemas.device_mesh import DevicePairing, PairingStatus, TransportBinding, TrustLevel


class DevicePairingService:
    """Local DB owner for device pairing/trust rows."""

    async def get_pairing(self, db: AsyncSession, pairing_id: str) -> DevicePairingModel | None:
        result = await db.execute(select(DevicePairingModel).where(DevicePairingModel.pairing_id == pairing_id))
        return result.scalar_one_or_none()

    async def create_pairing(self, db: AsyncSession, pairing: DevicePairing) -> DevicePairingModel:
        """Create a pending/paired local pairing row.

        The method flushes but does not commit; transaction ownership stays with the caller.
        """
        await self._assert_identity_exists(db, pairing.initiator_device_id)
        await self._assert_identity_exists(db, pairing.target_device_id)

        existing = await self.get_pairing(db, pairing.pairing_id)
        if existing is not None:
            raise ValueError(f"device pairing already exists: {pairing.pairing_id}")

        model = DevicePairingModel(
            pairing_id=pairing.pairing_id,
            initiator_device_id=pairing.initiator_device_id,
            target_device_id=pairing.target_device_id,
            owner_account_id=pairing.owner_account_id,
            status=pairing.status.value,
            trust_level=pairing.trust_level.value,
            transport_binding=pairing.transport_binding.model_dump(mode="json"),
            scope=pairing.scope.model_dump(mode="json"),
            created_at=pairing.created_at,
            confirmed_at=pairing.confirmed_at,
            revoked_at=pairing.revoked_at,
            expires_at=pairing.expires_at,
            pairing_metadata=dict(pairing.metadata),
        )
        db.add(model)
        await db.flush()
        return model

    async def confirm_pairing(
        self,
        db: AsyncSession,
        *,
        pairing_id: str,
        trust_level: TrustLevel,
        transport_binding: TransportBinding,
        confirmed_at: datetime,
    ) -> DevicePairingModel:
        pairing = await self.get_pairing(db, pairing_id)
        if pairing is None:
            raise ValueError(f"device pairing not found: {pairing_id}")
        if pairing.status == PairingStatus.BLOCKED.value:
            raise ValueError("blocked device pairing cannot be confirmed")
        if pairing.status == PairingStatus.REVOKED.value:
            raise ValueError("revoked device pairing cannot be confirmed")

        pairing.status = PairingStatus.PAIRED.value
        pairing.trust_level = trust_level.value
        pairing.transport_binding = transport_binding.model_dump(mode="json")
        pairing.confirmed_at = confirmed_at
        pairing.revoked_at = None
        await db.flush()
        return pairing

    async def revoke_pairing(
        self,
        db: AsyncSession,
        *,
        pairing_id: str,
        revoked_at: datetime,
    ) -> DevicePairingModel:
        pairing = await self.get_pairing(db, pairing_id)
        if pairing is None:
            raise ValueError(f"device pairing not found: {pairing_id}")

        pairing.status = PairingStatus.REVOKED.value
        pairing.revoked_at = revoked_at
        await db.flush()
        return pairing

    async def list_pairings_for_device(self, db: AsyncSession, device_id: str) -> list[DevicePairingModel]:
        result = await db.execute(
            select(DevicePairingModel)
            .where(
                or_(
                    DevicePairingModel.initiator_device_id == device_id,
                    DevicePairingModel.target_device_id == device_id,
                )
            )
            .order_by(DevicePairingModel.created_at.desc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def _assert_identity_exists(db: AsyncSession, device_id: str) -> None:
        result = await db.execute(
            select(DeviceIdentityModel.device_id).where(DeviceIdentityModel.device_id == device_id).limit(1)
        )
        if result.scalar_one_or_none() is None:
            raise ValueError(f"device identity not found: {device_id}")
