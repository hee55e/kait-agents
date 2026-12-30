"""Device Mesh local durability models.

These tables store only local device runtime state and exchanged envelopes.
They do not authorize or model raw remote database access.
"""

from __future__ import annotations

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from .database import Base
from .types import JSONType, UUIDType


class DeviceIdentity(Base):
    """Stable identity for one local or paired device runtime node."""

    __tablename__ = "device_identities"

    device_id = Column(String(128), primary_key=True)
    device_label = Column(String(255), nullable=False)
    device_class = Column(String(40), nullable=False)
    platform = Column(String(40), nullable=False)
    runtime_profile = Column(String(40), nullable=False)

    owner_account_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    installation_id = Column(String(128), nullable=False)
    public_key = Column(Text, nullable=False)

    capability_version = Column(Integer, nullable=False, default=1)
    protocol_version = Column(Integer, nullable=False, default=1)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_seen_at = Column(DateTime(timezone=True), nullable=True)

    device_metadata = Column(JSONType(), nullable=False, default=dict)

    __table_args__ = (
        UniqueConstraint("installation_id", name="uq_device_identities_installation_id"),
        Index("idx_device_identities_owner_account", "owner_account_id"),
        Index("idx_device_identities_platform", "platform"),
    )


class DevicePairing(Base):
    """Trust relationship between two device identities.

    Pairing grants envelope exchange authority only; it never grants direct remote DB access.
    """

    __tablename__ = "device_pairings"

    pairing_id = Column(String(128), primary_key=True)

    initiator_device_id = Column(
        String(128), ForeignKey("device_identities.device_id", ondelete="CASCADE"), nullable=False
    )
    target_device_id = Column(String(128), ForeignKey("device_identities.device_id", ondelete="CASCADE"), nullable=False)
    owner_account_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)

    status = Column(String(40), nullable=False, default="pending")
    trust_level = Column(String(80), nullable=False, default="unverified")

    transport_binding = Column(JSONType(), nullable=False, default=dict)
    scope = Column(JSONType(), nullable=False, default=dict)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)

    pairing_metadata = Column(JSONType(), nullable=False, default=dict)

    __table_args__ = (
        UniqueConstraint("initiator_device_id", "target_device_id", name="uq_device_pairings_initiator_target"),
        Index("idx_device_pairings_target", "target_device_id"),
        Index("idx_device_pairings_status", "status"),
        Index("idx_device_pairings_owner", "owner_account_id"),
    )


class DeviceCapability(Base):
    """Capability advertisement owned by a target device runtime."""

    __tablename__ = "device_capabilities"

    capability_id = Column(Integer, primary_key=True, autoincrement=True)

    device_id = Column(String(128), ForeignKey("device_identities.device_id", ondelete="CASCADE"), nullable=False)
    name = Column(String(255), nullable=False)
    version = Column(Integer, nullable=False, default=1)

    availability = Column(String(60), nullable=False, default="available")
    privileged = Column(Boolean, nullable=False, default=False)
    requires_confirmation = Column(Boolean, nullable=False, default=False)

    constraints = Column(JSONType(), nullable=False, default=dict)
    capability_metadata = Column(JSONType(), nullable=False, default=dict)

    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("device_id", "name", name="uq_device_capabilities_device_name"),
        Index("idx_device_capabilities_device", "device_id"),
        Index("idx_device_capabilities_name", "name"),
    )


class DevicePresence(Base):
    """Latest presence projection for a paired device."""

    __tablename__ = "device_presence"

    device_id = Column(String(128), ForeignKey("device_identities.device_id", ondelete="CASCADE"), primary_key=True)

    online = Column(Boolean, nullable=False, default=False)
    runtime_status = Column(String(40), nullable=False, default="offline")

    battery = Column(JSONType(), nullable=True)
    network = Column(JSONType(), nullable=True)

    observed_at = Column(DateTime(timezone=True), nullable=False)
    last_transport = Column(String(40), nullable=True)

    presence_metadata = Column(JSONType(), nullable=False, default=dict)

    __table_args__ = (Index("idx_device_presence_online", "online"),)


class DeviceOutbox(Base):
    """Durable outbound envelope queue."""

    __tablename__ = "device_outbox"

    envelope_id = Column(String(128), primary_key=True)

    idempotency_key = Column(String(255), nullable=False)
    kind = Column(String(80), nullable=False)

    from_device_id = Column(String(128), ForeignKey("device_identities.device_id", ondelete="CASCADE"), nullable=False)
    to_device_id = Column(String(128), nullable=True)

    capability = Column(String(255), nullable=True)
    priority = Column(String(40), nullable=False, default="normal")

    envelope = Column(JSONType(), nullable=False)

    status = Column(String(40), nullable=False, default="queued")
    retry_count = Column(Integer, nullable=False, default=0)
    max_retries = Column(Integer, nullable=False, default=5)

    next_retry_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    sent_at = Column(DateTime(timezone=True), nullable=True)
    acked_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)

    last_error_code = Column(String(120), nullable=True)
    last_error_message = Column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_device_outbox_idempotency_key"),
        Index("idx_device_outbox_status", "status"),
        Index("idx_device_outbox_target", "to_device_id"),
        Index("idx_device_outbox_next_retry", "next_retry_at"),
    )


class DeviceInbox(Base):
    """Durable inbound envelope queue."""

    __tablename__ = "device_inbox"

    envelope_id = Column(String(128), primary_key=True)

    idempotency_key = Column(String(255), nullable=False)
    kind = Column(String(80), nullable=False)

    from_device_id = Column(String(128), nullable=False)
    to_device_id = Column(String(128), nullable=True)

    capability = Column(String(255), nullable=True)
    envelope = Column(JSONType(), nullable=False)

    received_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    processed = Column(Boolean, nullable=False, default=False)
    processed_at = Column(DateTime(timezone=True), nullable=True)

    rejected = Column(Boolean, nullable=False, default=False)
    rejection_code = Column(String(120), nullable=True)
    rejection_message = Column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_device_inbox_idempotency_key"),
        Index("idx_device_inbox_processed", "processed"),
        Index("idx_device_inbox_source", "from_device_id"),
    )


class DeviceEventJournal(Base):
    """Append-only local device mesh event journal."""

    __tablename__ = "device_event_journal"

    seq = Column(Integer, primary_key=True, autoincrement=True)

    event_type = Column(String(120), nullable=False)
    envelope_id = Column(String(128), nullable=True)

    local_device_id = Column(String(128), ForeignKey("device_identities.device_id", ondelete="CASCADE"), nullable=False)
    remote_device_id = Column(String(128), nullable=True)

    payload = Column(JSONType(), nullable=False, default=dict)

    idempotency_key = Column(String(255), nullable=True)
    occurred_at = Column(DateTime(timezone=True), nullable=False)
    appended_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_device_event_journal_idempotency_key"),
        Index("idx_device_event_journal_event_type", "event_type"),
        Index("idx_device_event_journal_envelope", "envelope_id"),
        Index("idx_device_event_journal_remote", "remote_device_id"),
    )


class DeviceSyncCursor(Base):
    """Per-remote-device stream cursor for append-only sync."""

    __tablename__ = "device_sync_cursors"

    cursor_id = Column(Integer, primary_key=True, autoincrement=True)

    local_device_id = Column(String(128), ForeignKey("device_identities.device_id", ondelete="CASCADE"), nullable=False)
    remote_device_id = Column(String(128), nullable=False)

    stream_name = Column(String(120), nullable=False)
    last_remote_seq = Column(Integer, nullable=False, default=0)
    last_local_seq = Column(Integer, nullable=False, default=0)

    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
    cursor_metadata = Column(JSONType(), nullable=False, default=dict)

    __table_args__ = (
        UniqueConstraint("local_device_id", "remote_device_id", "stream_name", name="uq_device_sync_cursor_stream"),
    )


class DeviceAssetReference(Base):
    """Reference to an asset owned by a device runtime."""

    __tablename__ = "device_asset_references"

    asset_id = Column(String(128), primary_key=True)

    owner_device_id = Column(String(128), ForeignKey("device_identities.device_id", ondelete="CASCADE"), nullable=False)
    uri = Column(Text, nullable=False)

    mime_type = Column(String(255), nullable=True)
    size_bytes = Column(Integer, nullable=True)

    local_path = Column(Text, nullable=True)
    remote_ref = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=True)

    asset_metadata = Column(JSONType(), nullable=False, default=dict)

    __table_args__ = (Index("idx_device_asset_references_owner", "owner_device_id"),)
