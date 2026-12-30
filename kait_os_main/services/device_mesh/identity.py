"""Device identity persistence helpers.

Scope:
- register/read local device identity records
- keep immutable identity fields stable

Out of scope:
- pairing approval
- transport negotiation
- envelope routing
- raw remote DB access
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.device_mesh import DeviceIdentity as DeviceIdentityModel
from kait_os_main.schemas.device_mesh import DeviceIdentity


class DeviceIdentityService:
    """Local DB owner for device identity records."""

    async def get_identity(self, db: AsyncSession, device_id: str) -> DeviceIdentityModel | None:
        result = await db.execute(select(DeviceIdentityModel).where(DeviceIdentityModel.device_id == device_id))
        return result.scalar_one_or_none()

    async def register_identity(self, db: AsyncSession, identity: DeviceIdentity) -> DeviceIdentityModel:
        """Register one device identity in the local database.

        Existing identity rows are only allowed when immutable identity anchors match.
        The method intentionally flushes but does not commit; transaction ownership stays with the caller.
        """
        existing = await self.get_identity(db, identity.device_id)
        if existing is not None:
            self._assert_existing_identity_matches(existing, identity)
            existing.device_label = identity.device_label
            existing.capability_version = identity.capability_version
            existing.protocol_version = identity.protocol_version
            existing.last_seen_at = identity.last_seen_at
            existing.device_metadata = dict(identity.metadata)
            await db.flush()
            return existing

        model = DeviceIdentityModel(
            device_id=identity.device_id,
            device_label=identity.device_label,
            device_class=identity.device_class.value,
            platform=identity.platform.value,
            runtime_profile=identity.runtime_profile.value,
            owner_account_id=identity.owner_account_id,
            installation_id=identity.installation_id,
            public_key=identity.public_key,
            capability_version=identity.capability_version,
            protocol_version=identity.protocol_version,
            created_at=identity.created_at,
            last_seen_at=identity.last_seen_at,
            device_metadata=dict(identity.metadata),
        )
        db.add(model)
        await db.flush()
        return model

    @staticmethod
    def _assert_existing_identity_matches(existing: DeviceIdentityModel, identity: DeviceIdentity) -> None:
        if str(existing.owner_account_id) != str(identity.owner_account_id):
            raise ValueError("device identity owner_account_id cannot change")
        if existing.installation_id != identity.installation_id:
            raise ValueError("device identity installation_id cannot change")
        if existing.device_class != identity.device_class.value:
            raise ValueError("device identity device_class transition is not part of this skeleton contract")
        if existing.platform != identity.platform.value:
            raise ValueError("device identity platform transition is not part of this skeleton contract")
        if existing.runtime_profile != identity.runtime_profile.value:
            raise ValueError("device identity runtime_profile transition is not part of this skeleton contract")
        if existing.public_key != identity.public_key:
            raise ValueError("device identity public_key rotation is not part of this skeleton contract")
