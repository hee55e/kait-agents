"""Device Mesh API router.

API boundary only:
- device identity registration/read
- pairing create/confirm/revoke
- capability advertisement/read
- presence projection update/read
- outbox/inbox envelope persistence

Out of scope:
- transport execution
- background sender loops
- capability execution
- raw remote DB access
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.device_mesh import DeviceIdentity as DeviceIdentityModel
from kait_os_main.schemas.device_mesh import (
    CapabilityAdvertisement,
    DeviceEnvelopeQueueResponse,
    DeviceEnvelopeSubmitRequest,
    DeviceEnvelopeSubmitResponse,
    DeviceIdentityResponse,
    DevicePairConfirmBody,
    DevicePairCreateRequest,
    DevicePairing,
    DevicePairingResponse,
    DevicePresencePayload,
    DevicePresenceResponse,
    DeviceRegisterRequest,
    DeviceCapabilityResponse,
    PairingStatus,
    TrustLevel,
)
from kait_os_main.services.device_mesh import (
    DeviceCapabilityService,
    DeviceIdentityService,
    DeviceInboxService,
    DeviceOutboxService,
    DevicePairingService,
    DevicePresenceService,
)
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter()


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _user_id(current_user: Any) -> str:
    return str(getattr(current_user, "user_id"))


def _identity_response(row: DeviceIdentityModel) -> DeviceIdentityResponse:
    return DeviceIdentityResponse(
        device_id=row.device_id,
        device_label=row.device_label,
        device_class=row.device_class,
        platform=row.platform,
        runtime_profile=row.runtime_profile,
        owner_account_id=str(row.owner_account_id),
        installation_id=row.installation_id,
        capability_version=row.capability_version,
        protocol_version=row.protocol_version,
        created_at=row.created_at,
        last_seen_at=row.last_seen_at,
        metadata=dict(row.device_metadata or {}),
    )


def _pairing_response(row) -> DevicePairingResponse:
    return DevicePairingResponse(
        pairing_id=row.pairing_id,
        initiator_device_id=row.initiator_device_id,
        target_device_id=row.target_device_id,
        owner_account_id=str(row.owner_account_id),
        status=row.status,
        trust_level=row.trust_level,
        transport_binding=dict(row.transport_binding or {}),
        scope=dict(row.scope or {}),
        created_at=row.created_at,
        confirmed_at=row.confirmed_at,
        revoked_at=row.revoked_at,
        expires_at=row.expires_at,
        metadata=dict(row.pairing_metadata or {}),
    )


def _capability_response(row) -> DeviceCapabilityResponse:
    return DeviceCapabilityResponse(
        device_id=row.device_id,
        name=row.name,
        version=row.version,
        availability=row.availability,
        privileged=bool(row.privileged),
        requires_confirmation=bool(row.requires_confirmation),
        constraints=dict(row.constraints or {}),
        metadata=dict(row.capability_metadata or {}),
    )


def _presence_response(row) -> DevicePresenceResponse:
    return DevicePresenceResponse(
        device_id=row.device_id,
        online=bool(row.online),
        runtime_status=row.runtime_status,
        battery=row.battery,
        network=row.network,
        observed_at=row.observed_at,
        last_transport=row.last_transport,
        metadata=dict(row.presence_metadata or {}),
    )


def _envelope_response(row) -> DeviceEnvelopeQueueResponse:
    status_value = getattr(row, "status", None)
    if status_value is None:
        status_value = "rejected" if bool(getattr(row, "rejected", False)) else "processed" if bool(getattr(row, "processed", False)) else "queued"
    return DeviceEnvelopeQueueResponse(
        envelope_id=row.envelope_id,
        idempotency_key=row.idempotency_key,
        kind=row.kind,
        from_device_id=row.from_device_id,
        to_device_id=row.to_device_id,
        capability=row.capability,
        status=status_value,
        envelope=dict(row.envelope or {}),
    )


async def _require_owned_identity(
    db: AsyncSession,
    *,
    device_id: str,
    current_user: Any,
) -> DeviceIdentityModel:
    service = DeviceIdentityService()
    row = await service.get_identity(db, device_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device identity not found")
    if str(row.owner_account_id) != _user_id(current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Device identity owner mismatch")
    return row


@router.post("/devices/register", response_model=DeviceIdentityResponse)
async def register_device(
    request: DeviceRegisterRequest,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_active_user),
) -> DeviceIdentityResponse:
    if str(request.identity.owner_account_id) != _user_id(current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Device identity owner mismatch")
    try:
        row = await DeviceIdentityService().register_identity(db, request.identity)
        await db.commit()
        await db.refresh(row)
        return _identity_response(row)
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/devices/{device_id}", response_model=DeviceIdentityResponse)
async def get_device(
    device_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_active_user),
) -> DeviceIdentityResponse:
    return _identity_response(await _require_owned_identity(db, device_id=device_id, current_user=current_user))


@router.post("/pairings", response_model=DevicePairingResponse)
async def create_pairing(
    request: DevicePairCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_active_user),
) -> DevicePairingResponse:
    owner_account_id = _user_id(current_user)
    await _require_owned_identity(db, device_id=request.initiator_device_id, current_user=current_user)
    await _require_owned_identity(db, device_id=request.target_device_id, current_user=current_user)
    try:
        row = await DevicePairingService().create_pairing(
            db,
            DevicePairing(
                pairing_id=f"pair_{uuid4().hex}",
                initiator_device_id=request.initiator_device_id,
                target_device_id=request.target_device_id,
                owner_account_id=owner_account_id,
                status=PairingStatus.PENDING,
                trust_level=TrustLevel.UNVERIFIED,
                transport_binding=request.transport_binding,
                scope=request.requested_scope,
                created_at=_utc_now(),
                metadata=request.metadata,
            ),
        )
        await db.commit()
        await db.refresh(row)
        return _pairing_response(row)
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/pairings/{pairing_id}/confirm", response_model=DevicePairingResponse)
async def confirm_pairing(
    pairing_id: str,
    request: DevicePairConfirmBody,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_active_user),
) -> DevicePairingResponse:
    service = DevicePairingService()
    existing = await service.get_pairing(db, pairing_id)
    if existing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device pairing not found")
    if str(existing.owner_account_id) != _user_id(current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Device pairing owner mismatch")
    try:
        row = await service.confirm_pairing(
            db,
            pairing_id=pairing_id,
            trust_level=request.trust_level,
            transport_binding=request.transport_binding,
            confirmed_at=_utc_now(),
        )
        await db.commit()
        await db.refresh(row)
        return _pairing_response(row)
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/pairings/{pairing_id}/revoke", response_model=DevicePairingResponse)
async def revoke_pairing(
    pairing_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_active_user),
) -> DevicePairingResponse:
    service = DevicePairingService()
    existing = await service.get_pairing(db, pairing_id)
    if existing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device pairing not found")
    if str(existing.owner_account_id) != _user_id(current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Device pairing owner mismatch")
    row = await service.revoke_pairing(db, pairing_id=pairing_id, revoked_at=_utc_now())
    await db.commit()
    await db.refresh(row)
    return _pairing_response(row)


@router.post("/devices/{device_id}/capabilities", response_model=list[DeviceCapabilityResponse])
async def advertise_capabilities(
    device_id: str,
    request: CapabilityAdvertisement,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_active_user),
) -> list[DeviceCapabilityResponse]:
    if request.device_id != device_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Capability device_id path/body mismatch")
    await _require_owned_identity(db, device_id=device_id, current_user=current_user)
    rows = await DeviceCapabilityService().upsert_capabilities(db, device_id=device_id, capabilities=request.capabilities)
    await db.commit()
    return [_capability_response(row) for row in rows]


@router.get("/devices/{device_id}/capabilities", response_model=list[DeviceCapabilityResponse])
async def list_capabilities(
    device_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_active_user),
) -> list[DeviceCapabilityResponse]:
    await _require_owned_identity(db, device_id=device_id, current_user=current_user)
    rows = await DeviceCapabilityService().list_capabilities(db, device_id=device_id)
    return [_capability_response(row) for row in rows]


@router.post("/devices/{device_id}/presence", response_model=DevicePresenceResponse)
async def update_presence(
    device_id: str,
    request: DevicePresencePayload,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_active_user),
) -> DevicePresenceResponse:
    if request.device_id != device_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Presence device_id path/body mismatch")
    await _require_owned_identity(db, device_id=device_id, current_user=current_user)
    row = await DevicePresenceService().update_presence(db, request)
    await db.commit()
    await db.refresh(row)
    return _presence_response(row)


@router.post("/envelopes/outbox", response_model=DeviceEnvelopeSubmitResponse)
async def enqueue_outbox(
    request: DeviceEnvelopeSubmitRequest,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_active_user),
) -> DeviceEnvelopeSubmitResponse:
    await _require_owned_identity(db, device_id=request.envelope.from_device_id, current_user=current_user)
    row = await DeviceOutboxService().enqueue(db, request.envelope)
    await db.commit()
    return DeviceEnvelopeSubmitResponse(accepted=True, envelope_id=row.envelope_id, status="queued")


@router.get("/envelopes/outbox/queued", response_model=list[DeviceEnvelopeQueueResponse])
async def list_queued_outbox(
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_active_user),
) -> list[DeviceEnvelopeQueueResponse]:
    rows = await DeviceOutboxService().list_queued(db)
    user_id = _user_id(current_user)
    filtered = []
    for row in rows:
        identity = await DeviceIdentityService().get_identity(db, row.from_device_id)
        if identity is not None and str(identity.owner_account_id) == user_id:
            filtered.append(row)
    return [_envelope_response(row) for row in filtered]


@router.post("/envelopes/inbox", response_model=DeviceEnvelopeSubmitResponse)
async def record_inbox(
    request: DeviceEnvelopeSubmitRequest,
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_active_user),
) -> DeviceEnvelopeSubmitResponse:
    if request.envelope.to_device_id:
        await _require_owned_identity(db, device_id=request.envelope.to_device_id, current_user=current_user)
    row = await DeviceInboxService().record_inbound(db, request.envelope)
    await db.commit()
    return DeviceEnvelopeSubmitResponse(accepted=True, envelope_id=row.envelope_id, status="queued")


@router.get("/envelopes/inbox/unprocessed", response_model=list[DeviceEnvelopeQueueResponse])
async def list_unprocessed_inbox(
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_active_user),
) -> list[DeviceEnvelopeQueueResponse]:
    rows = await DeviceInboxService().list_unprocessed(db)
    user_id = _user_id(current_user)
    filtered = []
    for row in rows:
        if not row.to_device_id:
            continue
        identity = await DeviceIdentityService().get_identity(db, row.to_device_id)
        if identity is not None and str(identity.owner_account_id) == user_id:
            filtered.append(row)
    return [_envelope_response(row) for row in filtered]
